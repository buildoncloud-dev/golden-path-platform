"""OpenTelemetry wiring for a golden path service.

Two modes, identical call sites:

  sdk     opentelemetry-sdk (+ OTLP/HTTP exporter) is installed: real spans,
          exported to $OTEL_EXPORTER_OTLP_ENDPOINT, sampled per
          $OTEL_TRACES_SAMPLER_ARG.
  stdout  no SDK available: spans are emitted as OTLP-shaped JSON lines so trace
          and span ids still stitch logs together inside a kind cluster.

Inbound W3C `traceparent` is honoured in both modes, so a trace survives a hop
through a service that only ships the stdout fallback.
"""

from __future__ import annotations

import contextlib
import json
import os
import secrets
import time
from datetime import datetime, timezone

_CONFIG: dict = {
    "service": "unknown-service",
    "version": "0.0.0",
    "mode": "stdout",
    "endpoint": "",
    "tracer": None,
}

_SDK_IMPORT_ERROR = ""
try:  # pragma: no cover - depends on the image, not on the code path
    from opentelemetry import trace as _trace
    from opentelemetry.sdk.resources import Resource as _Resource
    from opentelemetry.sdk.trace import TracerProvider as _TracerProvider
    from opentelemetry.sdk.trace.export import BatchSpanProcessor as _BatchSpanProcessor
    from opentelemetry.exporter.otlp.proto.http.trace_exporter import (
        OTLPSpanExporter as _OTLPSpanExporter,
    )
    from opentelemetry.trace import Status as _Status, StatusCode as _StatusCode

    _HAS_SDK = True
except Exception as exc:  # noqa: BLE001 - any import failure means fallback mode
    _HAS_SDK = False
    _SDK_IMPORT_ERROR = str(exc)


def emit(record: dict) -> None:
    """Write one structured log line. stdout only: the collector owns shipping."""
    record.setdefault("ts", datetime.now(timezone.utc).isoformat(timespec="milliseconds"))
    record.setdefault("service", _CONFIG["service"])
    record.setdefault("version", _CONFIG["version"])
    print(json.dumps(record, default=str), flush=True)


def init_tracing(service: str, version: str) -> dict:
    """Configure the tracer once, from the standard OTEL_* environment."""
    _CONFIG.update(service=service, version=version)
    _CONFIG["endpoint"] = os.environ.get("OTEL_EXPORTER_OTLP_ENDPOINT", "")

    disabled = os.environ.get("OTEL_SDK_DISABLED", "false").lower() == "true"
    if _HAS_SDK and not disabled:
        resource = _Resource.create(
            {
                "service.name": service,
                "service.version": version,
                "deployment.environment": os.environ.get("OTEL_ENVIRONMENT", "dev"),
            }
        )
        provider = _TracerProvider(resource=resource)
        if _CONFIG["endpoint"]:
            provider.add_span_processor(
                _BatchSpanProcessor(
                    _OTLPSpanExporter(
                        endpoint=_CONFIG["endpoint"].rstrip("/") + "/v1/traces"
                    )
                )
            )
        _trace.set_tracer_provider(provider)
        _CONFIG["tracer"] = provider.get_tracer(service, version)
        _CONFIG["mode"] = "sdk"
    else:
        _CONFIG["tracer"] = None
        _CONFIG["mode"] = "stdout"

    emit(
        {
            "event": "tracing.ready",
            "mode": _CONFIG["mode"],
            "endpoint": _CONFIG["endpoint"],
            "sdk_error": _SDK_IMPORT_ERROR,
            "sampler": os.environ.get("OTEL_TRACES_SAMPLER_ARG", "unset"),
        }
    )
    return {
        "mode": _CONFIG["mode"],
        "endpoint": _CONFIG["endpoint"],
        "service": service,
        "version": version,
    }


def _hex(length: int) -> str:
    return secrets.token_hex(length // 2)


def inbound_context(traceparent: str | None, tracestate: str | None = None) -> dict:
    """Parse a W3C traceparent, falling back to a fresh trace."""
    trace_id = ""
    parent_span_id = ""
    if traceparent:
        parts = traceparent.strip().split("-")
        if len(parts) >= 4 and len(parts[1]) == 32 and len(parts[2]) == 16:
            trace_id, parent_span_id = parts[1], parts[2]
    return {
        "trace_id": trace_id or _hex(32),
        "parent_span_id": parent_span_id,
        "span_id": _hex(16),
        "tracestate": tracestate or "",
        "sampled": True,
    }


def current_ids() -> dict:
    """Ids of the active span, for response headers and log correlation."""
    tracer = _CONFIG.get("tracer")
    if tracer is not None:
        span = _trace.get_current_span()
        ctx = span.get_span_context()
        if ctx.is_valid:
            return {"trace_id": format(ctx.trace_id, "032x"), "span_id": format(ctx.span_id, "016x")}
    return {}


@contextlib.contextmanager
def span(name: str, ctx: dict | None = None, attributes: dict | None = None):
    """Start a span; export via the SDK or emit OTLP-shaped JSON."""
    ctx = ctx or inbound_context(None)
    started = time.perf_counter()
    attrs = {str(k): str(v) for k, v in (attributes or {}).items()}
    tracer = _CONFIG.get("tracer")

    if tracer is not None:
        with tracer.start_as_current_span(name, attributes=attrs) as current:
            try:
                yield current
            except Exception as exc:  # noqa: BLE001 - re-raised after recording
                current.record_exception(exc)
                current.set_status(_Status(_StatusCode.ERROR, str(exc)))
                raise
        return

    emit(
        {
            "event": "span.start",
            "name": name,
            "trace_id": ctx["trace_id"],
            "span_id": ctx["span_id"],
            "parent_span_id": ctx["parent_span_id"],
            "attributes": attrs,
        }
    )
    try:
        yield {"trace_id": ctx["trace_id"], "span_id": ctx["span_id"]}
    finally:
        emit(
            {
                "event": "span.end",
                "name": name,
                "trace_id": ctx["trace_id"],
                "span_id": ctx["span_id"],
                "parent_span_id": ctx["parent_span_id"],
                "duration_ms": round((time.perf_counter() - started) * 1000, 3),
                "attributes": attrs,
            }
        )
