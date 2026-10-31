"""scorecard - is this service actually safe to ship?

Every check is derived from files in the service directory, so the answer is
reproducible in CI and in a pre-commit hook:

  SLO       slo/slo.yaml declares an indicator, an objective and burn-rate alerts
  RUNBOOK   docs/runbook.md passes runbook_lint (frontmatter + sections + rollback)
  OWNER     catalog-info.yaml has a real spec.owner
  PROBES    chart values define liveness and readiness endpoints
  LIMITS    chart values define cpu/memory requests *and* limits
  OTEL      chart values wire OTEL_SERVICE_NAME + an OTLP exporter endpoint
  CI        a GitHub Actions workflow exists
  ARGOCD    deploy/argocd/application.yaml points ArgoCD at the chart

SLO, RUNBOOK and OWNER are "required": the scorecard exits non-zero when one
fails. The rest are "recommended" and only fail with --strict, which keeps the
gate honest for newly scaffolded services while still surfacing drift in older
ones.

Usage:
    python tools/scorecard.py
    python tools/scorecard.py services/checkout-api --format md
    python tools/scorecard.py --strict --format json
"""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import dataclass
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from miniyaml import load_file, YamlError  # noqa: E402
import runbook_lint  # noqa: E402

# `group:platform` is deliberately *not* a placeholder: services start owned by
# the platform team and are fanned out to their product team after handover.
PLACEHOLDER_OWNERS = {"", "unknown", "todo", "tbd", "group:default/guests"}


@dataclass(frozen=True)
class Check:
    id: str
    column: str
    severity: str  # required | recommended
    hint: str


def _check_slo(service: Path) -> tuple[bool, str]:
    path = service / "slo" / "slo.yaml"
    if not path.is_file():
        return False, "slo/slo.yaml is missing"
    doc = _yaml(path)
    if not isinstance(doc, dict):
        return False, "slo/slo.yaml is not a mapping"
    missing = [key for key in ("window", "indicator", "objectives", "burn_rate_alerts") if not doc.get(key)]
    if missing:
        return False, "slo/slo.yaml is missing " + ", ".join(missing)
    indicator = doc["indicator"]
    if not isinstance(indicator, dict) or not indicator.get("good") or not indicator.get("total"):
        return False, "slo/slo.yaml needs indicator.good and indicator.total"
    objectives = doc["objectives"]
    availability = objectives.get("availability") if isinstance(objectives, dict) else None
    if not isinstance(availability, dict) or availability.get("target") is None:
        return False, "slo/slo.yaml needs objectives.availability.target"
    alerts = doc["burn_rate_alerts"]
    if not isinstance(alerts, list) or not alerts:
        return False, "slo/slo.yaml needs at least one burn_rate_alerts entry"
    return True, f"availability {availability['target']}% over {doc['window']}, {len(alerts)} alerts"


def _check_runbook(service: Path) -> tuple[bool, str]:
    path = service / "docs" / "runbook.md"
    if not path.is_file():
        return False, "docs/runbook.md is missing"
    problems = runbook_lint.lint_document(path.read_text(encoding="utf-8"), service.name)
    if problems:
        return False, f"{len(problems)} runbook problem(s): {problems[0]}"
    return True, "frontmatter, steps and rollback verified"


def _check_owner(service: Path) -> tuple[bool, str]:
    path = service / "catalog-info.yaml"
    if not path.is_file():
        return False, "catalog-info.yaml is missing"
    doc = _yaml(path)
    spec = doc.get("spec") if isinstance(doc, dict) else None
    owner = str((spec or {}).get("owner") or "").strip()
    if owner.lower() in PLACEHOLDER_OWNERS:
        return False, f"spec.owner is {owner or 'empty'!r}; set a real owning team"
    return True, owner


def _values(service: Path) -> tuple[dict, str]:
    path = service / "chart" / "values.yaml"
    if not path.is_file():
        return {}, "chart/values.yaml is missing"
    doc = _yaml(path)
    return (doc, "") if isinstance(doc, dict) else ({}, "chart/values.yaml is not a mapping")


def _check_probes(service: Path) -> tuple[bool, str]:
    values, problem = _values(service)
    if problem:
        return False, problem
    probes = values.get("probes") or {}
    missing = []
    for kind in ("liveness", "readiness"):
        entry = probes.get(kind) if isinstance(probes, dict) else None
        if not isinstance(entry, dict) or not str(entry.get("path") or "").startswith("/"):
            missing.append(kind)
    if missing:
        return False, "no " + "/".join(missing) + " probe endpoint in chart/values.yaml"
    return True, "/".join(str(probes[k]["path"]) for k in ("liveness", "readiness"))


def _check_limits(service: Path) -> tuple[bool, str]:
    values, problem = _values(service)
    if problem:
        return False, problem
    resources = values.get("resources") or {}
    if not isinstance(resources, dict):
        return False, "resources must be a mapping"
    problems = []
    for block in ("requests", "limits"):
        section = resources.get(block) or {}
        if not isinstance(section, dict):
            problems.append(f"{block} is not a mapping")
            continue
        for key in ("cpu", "memory"):
            if not section.get(key):
                problems.append(f"{block}.{key} is not set")
    if problems:
        return False, "; ".join(problems)
    limits = resources["limits"]
    return True, f"limits {limits['cpu']} / {limits['memory']}"


def _check_otel(service: Path) -> tuple[bool, str]:
    values, problem = _values(service)
    if problem:
        return False, problem
    names = set()
    for item in values.get("env") or []:
        if isinstance(item, dict) and item.get("name"):
            names.add(str(item["name"]))
    missing = {"OTEL_SERVICE_NAME", "OTEL_EXPORTER_OTLP_ENDPOINT"} - names
    if missing:
        return False, "chart values are missing " + ", ".join(sorted(missing))
    return True, "OTLP endpoint + service name wired"


def _check_ci(service: Path) -> tuple[bool, str]:
    workflows = list((service / ".github" / "workflows").glob("*.y*ml"))
    if not workflows:
        return False, "no .github/workflows pipeline"
    names = ", ".join(sorted(path.name for path in workflows))
    return True, names


def _check_argocd(service: Path) -> tuple[bool, str]:
    path = service / "deploy" / "argocd" / "application.yaml"
    if not path.is_file():
        return False, "deploy/argocd/application.yaml is missing"
    doc = _yaml(path)
    spec = doc.get("spec") if isinstance(doc, dict) else None
    source = (spec or {}).get("source") or {}
    destination = (spec or {}).get("destination") or {}
    if not source.get("path") or not destination.get("namespace"):
        return False, "Application needs spec.source.path and spec.destination.namespace"
    return True, f"{source.get('path')} -> {destination.get('namespace')}"


CHECKS: tuple[Check, ...] = (
    Check("slo", "SLO", "required", "add slo/slo.yaml (indicator, objectives, burn_rate_alerts)"),
    Check("runbook", "RUNBOOK", "required", "add docs/runbook.md with frontmatter, steps and rollback"),
    Check("owner", "OWNER", "required", "set spec.owner in catalog-info.yaml to the owning team"),
    Check("probes", "PROBES", "recommended", "add probes.liveness/readiness paths to chart/values.yaml"),
    Check("limits", "LIMITS", "recommended", "set resources.requests and resources.limits"),
    Check("otel", "OTEL", "recommended", "add OTEL_SERVICE_NAME and OTEL_EXPORTER_OTLP_ENDPOINT to env"),
    Check("ci", "CI", "recommended", "add .github/workflows/ci.yaml"),
    Check("argocd", "ARGOCD", "recommended", "add deploy/argocd/application.yaml"),
)

_CHECK_FUNCS = {
    "slo": _check_slo,
    "runbook": _check_runbook,
    "owner": _check_owner,
    "probes": _check_probes,
    "limits": _check_limits,
    "otel": _check_otel,
    "ci": _check_ci,
    "argocd": _check_argocd,
}


def _yaml(path: Path) -> dict:
    try:
        doc = load_file(path)
    except YamlError:
        return {}
    return doc if isinstance(doc, dict) else {}


def evaluate_service(service: Path | str) -> dict:
    service = Path(service)
    results = {}
    for check in CHECKS:
        ok, detail = _CHECK_FUNCS[check.id](service)
        results[check.id] = {"status": "PASS" if ok else "FAIL", "detail": detail}
    return {"service": service.name, "path": str(service), "checks": results}


def discover(root: Path | str) -> list[Path]:
    root = Path(root)
    if not root.exists():
        return []
    return sorted(p.parent for p in root.glob("*/catalog-info.yaml"))


def failures(result: dict | list[dict], strict: bool = False) -> list[str]:
    """Blocking failures. Accepts one service result or a list of them."""
    results = [result] if isinstance(result, dict) else list(result)
    out = []
    for item in results:
        for check in CHECKS:
            if strict or check.severity == "required":
                if item["checks"][check.id]["status"] == "FAIL":
                    out.append(f"{item['service']}: {check.column} - {item['checks'][check.id]['detail']}")
    return out


def counts(results: list[dict]) -> tuple[int, int]:
    failed = sum(
        1 for result in results for check in CHECKS if result["checks"][check.id]["status"] == "FAIL"
    )
    return len(results), failed


def render_table(results: list[dict]) -> str:
    name_width = max([len("SERVICE")] + [len(r["service"]) for r in results])
    headers = ["SERVICE"] + [check.column for check in CHECKS]
    lines = ["  ".join([headers[0].ljust(name_width)] + [h.ljust(6) for h in headers[1:]]).rstrip()]
    lines.append("  ".join(["-" * name_width] + ["-" * 6 for _ in headers[1:]]).rstrip())
    for result in results:
        cells = [result["service"].ljust(name_width)]
        cells += [result["checks"][check.id]["status"].ljust(6) for check in CHECKS]
        lines.append("  ".join(cells).rstrip())

    failing = [
        (result["service"], check)
        for result in results
        for check in CHECKS
        if result["checks"][check.id]["status"] == "FAIL"
    ]
    services, failed = counts(results)
    lines.append("")
    if failing:
        lines.append("gaps:")
        for service, check in failing:
            detail = results[[r["service"] for r in results].index(service)]["checks"][check.id]["detail"]
            lines.append(
                f"  {service}: {check.column} ({check.severity}) - {detail}"
            )
            lines.append(f"    fix: {check.hint}")
        lines.append("")
    required = sum(1 for _, check in failing if check.severity == "required")
    lines.append(
        f"{services} service(s) scored, {failed} gap(s), {required} required failure(s)."
    )
    return "\n".join(lines)


def render_markdown(results: list[dict]) -> str:
    headers = ["Service"] + [f"{check.column}" for check in CHECKS]
    lines = ["| " + " | ".join(headers) + " |", "|" + "---|" * len(headers)]
    for result in results:
        cells = [f"`{result['service']}`"]
        for check in CHECKS:
            ok = result["checks"][check.id]["status"] == "PASS"
            cells.append("PASS" if ok else ("**FAIL**" if check.severity == "required" else "fail"))
        lines.append("| " + " | ".join(cells) + " |")
    services, failed = counts(results)
    lines.append("")
    lines.append(f"{services} service(s) scored, {failed} gap(s).")
    return "\n".join(lines)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="scorecard", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("paths", nargs="*", help="service directories (default: services/*)")
    parser.add_argument("--format", choices=["table", "md", "json"], default="table")
    parser.add_argument("--strict", action="store_true",
                        help="fail on recommended checks too")
    parser.add_argument("--exit-zero", action="store_true",
                        help="always exit 0 (report-only mode)")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)

    if args.paths:
        targets = [Path(p) for p in args.paths]
        missing = [p for p in targets if not p.is_dir()]
        if missing:
            print(f"scorecard: not a directory: {missing[0]}", file=sys.stderr)
            return 1
    else:
        targets = discover(HERE.parent / "services")
        if not targets:
            print("scorecard: no services found under services/", file=sys.stderr)
            return 1

    results = [evaluate_service(target) for target in targets]

    if args.format == "json":
        print(json.dumps({"results": results, "strict": args.strict}, indent=2))
    elif args.format == "md":
        print(render_markdown(results))
    else:
        print(render_table(results))

    if args.exit_zero:
        return 0
    return 1 if failures(results, strict=args.strict) else 0


if __name__ == "__main__":
    raise SystemExit(main())
