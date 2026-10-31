"""runbook_lint - fails CI when a runbook is not operable at 3am.

A runbook is a machine-checkable contract, not prose. Rules enforced:

  frontmatter   service, owner, severity (p1|p2|p3), last_reviewed (ISO date),
                slo, alerts (non-empty list)
  sections      ## Summary, ## Symptoms, ## Diagnosis, ## Steps, ## Rollback,
                ## Escalation
  steps         at least 3 numbered steps
  rollback      at least one runnable command (kubectl/argocd/helm/git/...)
  freshness     last_reviewed within --max-age-days (default 400)

Usage:
    python tools/runbook_lint.py
    python tools/runbook_lint.py services/checkout-api/docs/runbook.md --json
    python tools/runbook_lint.py --max-age-days 180

Exit codes: 0 all runbooks valid, 1 at least one problem.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import date
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from miniyaml import load, YamlError  # noqa: E402

REQUIRED_FRONTMATTER = ["service", "owner", "severity", "last_reviewed", "slo", "alerts"]
REQUIRED_SECTIONS = ["Summary", "Symptoms", "Diagnosis", "Steps", "Rollback", "Escalation"]
COMMAND_RE = re.compile(r"^\s*(?:\$ )?(kubectl|argocd|helm|git|terraform|aws|gcloud|az|curl)\b", re.M)
NUMBERED_RE = re.compile(r"^\s*\d+\.\s+\S", re.M)
H2_RE = re.compile(r"^##\s+(.+?)\s*$", re.M)
SEVERITIES = {"p1", "p2", "p3"}


def parse_frontmatter(text: str) -> tuple[dict, str, list[str]]:
    """Return (frontmatter, body, problems)."""
    problems: list[str] = []
    if not text.startswith("---"):
        return {}, text, ["missing YAML frontmatter (file must start with '---')"]
    parts = text.split("\n")
    try:
        end = parts.index("---", 1)
    except ValueError:
        return {}, text, ["frontmatter is not closed with '---'"]
    raw = "\n".join(parts[1:end])
    try:
        meta = load(raw, source="frontmatter")
    except YamlError as exc:
        return {}, text, [f"frontmatter is not valid YAML: {exc}"]
    if not isinstance(meta, dict):
        return {}, text, ["frontmatter must be a mapping"]
    return meta, "\n".join(parts[end + 1:]), problems


def sections(body: str) -> dict[str, str]:
    matches = list(H2_RE.finditer(body))
    out: dict[str, str] = {}
    for index, match in enumerate(matches):
        start = match.end()
        end = matches[index + 1].start() if index + 1 < len(matches) else len(body)
        out[match.group(1).strip()] = body[start:end]
    return out


def lint_document(text: str, expected_service: str | None = None,
                  max_age_days: int = 400, today: date | None = None) -> list[str]:
    today = today or date.today()
    meta, body, problems = parse_frontmatter(text)
    if problems:
        return problems

    for key in REQUIRED_FRONTMATTER:
        if key not in meta or meta[key] in (None, "", []):
            problems.append(f"frontmatter is missing '{key}'")

    service = meta.get("service")
    if service and expected_service and str(service) != expected_service:
        problems.append(
            f"frontmatter service '{service}' does not match directory '{expected_service}'"
        )

    severity = meta.get("severity")
    if severity and str(severity).lower() not in SEVERITIES:
        problems.append(f"severity '{severity}' must be one of p1, p2, p3")

    reviewed = meta.get("last_reviewed")
    if reviewed:
        try:
            reviewed_date = date.fromisoformat(str(reviewed))
        except ValueError:
            problems.append(f"last_reviewed '{reviewed}' is not an ISO date (YYYY-MM-DD)")
        else:
            age = (today - reviewed_date).days
            if age < 0:
                problems.append(f"last_reviewed '{reviewed}' is in the future")
            elif age > max_age_days:
                problems.append(
                    f"last_reviewed '{reviewed}' is {age} days old (limit {max_age_days})"
                )

    alerts = meta.get("alerts")
    if alerts is not None and not isinstance(alerts, list):
        problems.append("frontmatter 'alerts' must be a list of alert names")

    found = sections(body)
    for name in REQUIRED_SECTIONS:
        if name not in found:
            problems.append(f"missing section '## {name}'")

    steps = found.get("Steps", "")
    if steps and len(NUMBERED_RE.findall(steps)) < 3:
        problems.append("'## Steps' needs at least 3 numbered steps (1. 2. 3.)")

    rollback = found.get("Rollback", "")
    if rollback and not COMMAND_RE.search(rollback):
        problems.append(
            "'## Rollback' needs at least one runnable command "
            "(kubectl, argocd, helm, git revert, ...)"
        )

    for name in ("Summary", "Symptoms", "Diagnosis", "Escalation"):
        if name in found and len(found[name].strip()) < 20:
            problems.append(f"'## {name}' is too thin to be useful (< 20 characters)")

    return problems


def discover(paths: list[str]) -> list[Path]:
    found: list[Path] = []
    if paths:
        for raw in paths:
            path = Path(raw)
            if path.is_dir():
                found.extend(sorted(path.glob("*/docs/runbook.md")))
                found.extend(sorted(path.glob("**/runbook.md")))
            elif path.is_file():
                found.append(path)
            else:
                print(f"runbook_lint: no such path: {path}", file=sys.stderr)
    else:
        root = HERE.parent / "services"
        if root.is_dir():
            found.extend(sorted(root.glob("*/docs/runbook.md")))
    seen: set[Path] = set()
    unique = []
    for path in found:
        resolved = path.resolve()
        if resolved not in seen:
            seen.add(resolved)
            unique.append(path)
    return unique


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="runbook_lint", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("paths", nargs="*", help="runbook files or directories")
    parser.add_argument("--max-age-days", type=int, default=400)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)

    runbooks = discover(args.paths)
    if not runbooks:
        print("runbook_lint: no runbooks found", file=sys.stderr)
        return 1

    report = []
    failed = 0
    for path in runbooks:
        expected = None
        if path.parent.name == "docs" and path.parent.parent.name not in (".", ""):
            expected = path.parent.parent.name
        problems = lint_document(path.read_text(encoding="utf-8"), expected, args.max_age_days)
        status = "FAIL" if problems else "PASS"
        if problems:
            failed += 1
        report.append({"runbook": str(path), "status": status, "problems": problems})

    if args.json:
        print(json.dumps({"runbooks": report, "failed": failed}, indent=2))
        return 1 if failed else 0

    width = max(len(entry["runbook"]) for entry in report)
    print(f"{'RUNBOOK'.ljust(width)}  STATUS  PROBLEMS")
    print(f"{'-' * width}  ------  --------")
    for entry in report:
        print(f"{entry['runbook'].ljust(width)}  {entry['status']:<6}  {len(entry['problems'])}")
        for problem in entry["problems"]:
            print(f"{' ' * width}          - {problem}")

    print()
    if failed:
        print(f"runbook_lint: {failed}/{len(report)} runbook(s) are not operable.")
        print("required sections: " + ", ".join(REQUIRED_SECTIONS))
        return 1
    print(f"runbook_lint: all {len(report)} runbook(s) valid.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
