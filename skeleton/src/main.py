#!/usr/bin/env python3
"""${{ values.name }} - minimal golden path runtime.

Endpoints, which are the contract the platform checks:

    GET /healthz    liveness  - process is up, never touches a dependency
    GET /readyz     readiness - 503 until warm, then 200
    GET /metrics    Prometheus text format
    GET /           identity + trace ids, handy for smoke tests

stdlib only, so the image builds without a package index. Adopt FastAPI when the
service outgrows this, but keep the four endpoints and the W3C trace headers.
"""

from __future__ import annotations

import os
import signal
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from otel import emit, inbound_context, init_tracing, span

SERVICE = "${{ values.name }}"
VERSION = os.environ.get("SERVICE_VERSION", "${{ values.image_tag }}")
PORT = int(os.environ.get("PORT", "${{ values.port }}"))
READY_AFTER_SECONDS = float(os.environ.get("READY_AFTER_SECONDS", "2"))
STARTED_AT = time.monotonic()

init_tracing(SERVICE, VERSION)

_lock = threading.Lock()
_state = {"requests": 0, "errors": 0, "duration_sum": 0.0, "by_route": {}}


def _record(route: str, status: int, duration: float) -> None:
    with _lock:
        _state["requests"] += 1
        _state["duration_sum"] += duration
        if status >= 500:
            _state["errors"] += 1
        key = (route, status)
        _state["by_route"][key] = _state["by_route"].get(key, 0) + 1


def _prometheus() -> str:
    with _lock:
        requests = _state["requests"]
        errors = _state["errors"]
        duration_sum = _state["duration_sum"]
        by_route = dict(_state["by_route"])

    lines = [
        "# HELP golden_path_http_requests_total HTTP requests served.",
        "# TYPE golden_path_http_requests_total counter",
    ]
    for (route, status), count in sorted(by_route.items()):
        lines.append(
            "golden_path_http_requests_total"
            f'{{service="{SERVICE}",route="{route}",status="{status}"}} {count}'
        )
    lines += [
        "# HELP golden_path_http_errors_total 5xx responses.",
        "# TYPE golden_path_http_errors_total counter",
        f"golden_path_http_errors_total {errors}",
        "# HELP golden_path_http_request_duration_seconds_sum Time spent serving.",
        "# TYPE golden_path_http_request_duration_seconds_sum counter",
        f"golden_path_http_request_duration_seconds_sum {duration_sum:.6f}",
        "# HELP golden_path_up 1 while the process is running.",
        "# TYPE golden_path_up gauge",
        "golden_path_up 1",
        "# HELP golden_path_requests_total All requests (mirrors the labelled counter).",
        "# TYPE golden_path_requests_total counter",
        f"golden_path_requests_total {requests}",
    ]
    return "\n".join(lines) + "\n"


class Handler(BaseHTTPRequestHandler):
    server_version = f"{SERVICE}/{VERSION}"
    protocol_version = "HTTP/1.1"

    def do_GET(self) -> None:  # noqa: N802 - http.server's API
        route = self.path.split("?", 1)[0].rstrip("/") or "/"
        ctx = inbound_context(self.headers.get("traceparent"), self.headers.get("tracestate"))
        started = time.perf_counter()

        with span(f"GET {route}", ctx, {"http.route": route, "http.method": "GET"}):
            status, body, content_type = self._route(route, ctx)

        payload = body.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("X-Trace-Id", ctx["trace_id"])
        self.end_headers()
        self.wfile.write(payload)

        duration = time.perf_counter() - started
        _record(route, status, duration)
        emit(
            {
                "event": "http.request",
                "route": route,
                "status": status,
                "duration_ms": round(duration * 1000, 3),
                "trace_id": ctx["trace_id"],
                "span_id": ctx["span_id"],
            }
        )

    def _route(self, route: str, ctx: dict) -> tuple[int, str, str]:
        if route == "/healthz":
            return 200, _json({"status": "ok", "service": SERVICE, "version": VERSION}), "application/json"
        if route == "/readyz":
            uptime = time.monotonic() - STARTED_AT
            if uptime < READY_AFTER_SECONDS:
                return 503, _json({"status": "starting", "uptime_s": round(uptime, 3)}), "application/json"
            return 200, _json({"status": "ready", "uptime_s": round(uptime, 3)}), "application/json"
        if route == "/metrics":
            return 200, _prometheus(), "text/plain; version=0.0.4"
        if route == "/":
            return (
                200,
                _json(
                    {
                        "service": SERVICE,
                        "version": VERSION,
                        "trace_id": ctx["trace_id"],
                        "span_id": ctx["span_id"],
                        "owner": "${{ values.owner }}",
                        "slo": "availability ${{ values.slo_availability }}% / p95 ${{ values.slo_latency_p95_ms }}ms",
                    }
                ),
                "application/json",
            )
        return 404, _json({"error": "not found", "route": route}), "application/json"

    def log_message(self, fmt: str, *args) -> None:  # noqa: A003
        """Silence http.server's default stderr logging; we emit JSON instead."""


def _json(payload: dict) -> str:
    import json

    return json.dumps(payload, separators=(",", ":"))


def main() -> int:
    server = ThreadingHTTPServer(("0.0.0.0", PORT), Handler)
    server.daemon_threads = True

    def _stop(signum, _frame):
        emit({"event": "shutdown.requested", "signal": signal.Signals(signum).name})
        threading.Thread(target=server.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)

    emit({"event": "listening", "port": PORT, "pid": os.getpid()})
    try:
        server.serve_forever(poll_interval=0.2)
    finally:
        server.server_close()
        emit({"event": "stopped", "uptime_s": round(time.monotonic() - STARTED_AT, 3)})
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
