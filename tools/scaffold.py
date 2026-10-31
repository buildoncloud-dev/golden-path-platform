"""scaffold - runs the Backstage software template without a Backstage instance.

The template in template.yaml is the source of truth: parameters, defaults and
the `fetch:template` value mapping are read from it at runtime. This CLI
implements the subset of the scaffolder that the golden path needs:

    fetch:template            render ./skeleton with ${{ values.* }}
    golden-path:scorecard     gate the output on the platform scorecard
    catalog:register          recorded as a follow-up (no Backstage here)
    publish:github            skipped unless credentials are wired up

Usage:
    python tools/scaffold.py describe
    python tools/scaffold.py new --name demo-api --set owner=group:payments
    python tools/scaffold.py new --name demo-api --out . --dry-run

Exit codes: 0 ok, 1 usage/validation error, 2 the scorecard gate failed.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import shutil
import sys
from datetime import date
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from miniyaml import load_file  # noqa: E402
import scorecard  # noqa: E402

TOOL_VERSION = "0.4.0"
NAME_RE = re.compile(r"^[a-z][a-z0-9-]{2,30}$")
PARAM_EXPR = re.compile(r"\$\{\{\s*parameters\.([A-Za-z0-9_]+)\s*\}\}")
VALUE_EXPR = re.compile(r"\$\{\{\s*values\.([A-Za-z0-9_]+)\s*\}\}")


class ScaffoldError(Exception):
    pass


# --------------------------------------------------------------------------- #
# template loading
# --------------------------------------------------------------------------- #
def load_template(path: Path) -> dict:
    if not path.is_file():
        raise ScaffoldError(f"template not found: {path}")
    doc = load_file(path)
    if not isinstance(doc, dict):
        raise ScaffoldError(f"{path}: template must be a mapping")
    if doc.get("kind") != "Template":
        raise ScaffoldError(f"{path}: expected kind: Template, got {doc.get('kind')!r}")
    spec = doc.get("spec")
    if not isinstance(spec, dict) or not spec.get("parameters"):
        raise ScaffoldError(f"{path}: spec.parameters is missing")
    return doc


def parameters(doc: dict) -> dict[str, dict]:
    """Flatten spec.parameters[].properties into {name: {type, default, ...}}."""
    out: dict[str, dict] = {}
    for group in doc["spec"]["parameters"]:
        if not isinstance(group, dict):
            continue
        for name, schema in (group.get("properties") or {}).items():
            meta = dict(schema or {})
            meta["required"] = name in (group.get("required") or [])
            meta["group"] = group.get("title", "")
            out[name] = meta
    return out


def fetch_step(doc: dict) -> dict:
    for step in doc["spec"].get("steps") or []:
        if step.get("action") == "fetch:template":
            return step
    raise ScaffoldError("template has no fetch:template step")


# --------------------------------------------------------------------------- #
# value resolution
# --------------------------------------------------------------------------- #
def slug(value: str) -> str:
    cleaned = re.sub(r"[^a-z0-9-]+", "-", str(value).split(":")[-1].lower()).strip("-")
    return cleaned or "platform"


def build_values(doc: dict, overrides: dict[str, str], name: str) -> dict:
    """Defaults from the template, then CLI overrides, then the template's
    fetch:template mapping, then values the platform computes itself."""
    declared = parameters(doc)
    if "name" in declared:
        name = overrides.pop("name", name)

    unknown = sorted(set(overrides) - set(declared))
    if unknown:
        raise ScaffoldError(
            "unknown parameter(s): "
            + ", ".join(unknown)
            + "\nvalid parameters: "
            + ", ".join(sorted(declared))
        )

    params: dict[str, object] = {key: meta.get("default") for key, meta in declared.items()}
    params.update({key: value for key, value in overrides.items()})

    if not NAME_RE.match(name):
        raise ScaffoldError(
            f"invalid service name {name!r}: must match {NAME_RE.pattern}"
        )
    params["name"] = name

    for key in ("owner", "description"):
        if not params.get(key):
            raise ScaffoldError(f"parameter {key!r} is required and cannot be empty")

    values = {'name': name}
    mapping = fetch_step(doc).get("input", {}).get("values") or {}
    if not mapping:
        raise ScaffoldError("fetch:template step has no input.values mapping")
    for key, expr in mapping.items():
        values[key] = _resolve_param_expr(str(expr), params)

    values.setdefault("owner", params.get("owner"))
    values["owner_slug"] = slug(str(values.get("owner") or params.get("owner")))
    values["today"] = date.today().isoformat()
    values["scaffold_version"] = TOOL_VERSION

    for key, value in values.items():
        if isinstance(value, str) and ("\n" in value or '"' in value):
            raise ScaffoldError(
                f"value {key!r} contains a newline or double quote, which would break "
                "the rendered YAML/Python; pass a simpler value"
            )
    return values


def _resolve_param_expr(expr: str, params: dict) -> object:
    match = PARAM_EXPR.fullmatch(expr.strip())
    if not match:
        raise ScaffoldError(
            f"unsupported expression {expr!r} in fetch:template values; "
            "only ${{ parameters.<name> }} is implemented"
        )
    key = match.group(1)
    if key not in params:
        raise ScaffoldError(f"fetch:template references unknown parameter {key!r}")
    return params[key]


# --------------------------------------------------------------------------- #
# rendering
# --------------------------------------------------------------------------- #
def render(template_path: Path, values: dict, out_dir: Path, force: bool = False,
           dry_run: bool = False) -> list[str]:
    doc = load_template(template_path)
    url = str(fetch_step(doc).get("input", {}).get("url") or "").lstrip("./")
    if not url:
        raise ScaffoldError("fetch:template step has no input.url")
    skeleton = (template_path.parent / url).resolve()
    if not skeleton.is_dir():
        raise ScaffoldError(f"skeleton directory not found: {skeleton}")

    if out_dir.exists() and any(out_dir.iterdir()) and not force and not dry_run:
        raise ScaffoldError(f"{out_dir} already exists and is not empty (use --force)")

    missing: set[str] = set()
    written: list[str] = []

    for source in sorted(skeleton.rglob("*")):
        if source.is_dir() or "__pycache__" in source.parts:
            continue
        rel = source.relative_to(skeleton).as_posix()
        raw = source.read_bytes()
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            payload, rendered = raw, None
        else:
            rendered = _substitute(text, values, missing)
            payload = rendered.encode("utf-8")

        written.append(rel)
        if dry_run:
            continue
        target = out_dir / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(payload)
        if rendered is not None and rel.endswith((".yaml", ".yml")) and "{{" not in text:
            _validate_yaml(target, rendered)

    if missing:
        raise ScaffoldError(
            "skeleton references values the template does not provide: "
            + ", ".join(sorted(missing))
        )
    return written


def _substitute(text: str, values: dict, missing: set[str]) -> str:
    def repl(match: re.Match) -> str:
        key = match.group(1)
        if key not in values:
            missing.add(key)
            return match.group(0)
        value = values[key]
        return "" if value is None else str(value)

    return VALUE_EXPR.sub(repl, text)


def _validate_yaml(path: Path, text: str) -> None:
    from miniyaml import load

    try:
        load(text, source=str(path))
    except Exception as exc:  # noqa: BLE001 - surface the parser's message
        raise ScaffoldError(f"rendered {path} is not valid YAML: {exc}") from exc


# --------------------------------------------------------------------------- #
# commands
# --------------------------------------------------------------------------- #
def cmd_describe(args: argparse.Namespace) -> int:
    doc = load_template(Path(args.template))
    meta = doc.get("metadata", {})
    print(f"{meta.get('name')} v{meta.get('annotations', {}).get('golden-path.io/template-version', '?')}")
    print(f"{meta.get('title')}: {meta.get('description', '').strip()}")
    print()
    rows = []
    for name, meta_ in parameters(doc).items():
        rows.append([
            name,
            str(meta_.get("type", "")),
            "-" if meta_.get("default") is None else str(meta_.get("default")),
            "yes" if meta_.get("required") else "",
            (meta_.get("description") or meta_.get("title") or "").strip(),
        ])
    _table(rows, ["PARAMETER", "TYPE", "DEFAULT", "REQ", "DESCRIPTION"])
    print()
    print("steps:")
    for step in doc["spec"]["steps"]:
        print(f"  - {step.get('id')}: {step.get('action')} ({step.get('name')})")
    print()
    print("computed values: " + str(meta.get("annotations", {}).get("golden-path.io/computed-values", "")))
    return 0


def cmd_new(args: argparse.Namespace) -> int:
    template_path = Path(args.template)
    doc = load_template(template_path)
    overrides = dict(args.owner_override and {"owner": args.owner_override} or {})
    overrides.update(_parse_sets(args.set))
    values = build_values(doc, overrides, args.name)

    out_root = Path(args.out)
    out_dir = out_root / values["name"] if args.nest else out_root
    files = render(template_path, values, out_dir, force=args.force, dry_run=args.dry_run)

    if args.dry_run:
        print(f"would create {len(files)} files in {out_dir}:")
        for name in files:
            print(f"  {name}")
        return 0

    receipt = {
        "service": values["name"],
        "template": doc["metadata"]["name"],
        "template_version": doc["metadata"].get("annotations", {}).get("golden-path.io/template-version"),
        "template_sha256": hashlib.sha256(template_path.read_bytes()).hexdigest(),
        "generated_at": values["today"],
        "generated_by": f"scaffold {TOOL_VERSION}",
        "values": {k: v for k, v in values.items() if k != "scaffold_version"},
        "files": files,
    }
    receipt_path = out_dir / ".golden-path" / "receipt.json"
    receipt_path.parent.mkdir(parents=True, exist_ok=True)
    receipt_path.write_text(json.dumps(receipt, indent=2) + "\n", encoding="utf-8")

    print(f"rendered {len(files)} files -> {out_dir}")
    print(f"receipt: {receipt_path}")

    if args.json:
        print(json.dumps({"service": values["name"], "path": str(out_dir), "files": files,
                          "values": receipt["values"]}, indent=2))
        return 0

    if args.no_gate:
        print("scorecard gate skipped (--no-gate)")
        return 0

    result = scorecard.evaluate_service(out_dir)
    print()
    print(scorecard.render_table([result]))
    failures = scorecard.failures(result, strict=False)
    if failures:
        print()
        print("scorecard gate FAILED - the generated service is not shippable:")
        for failure in failures:
            print(f"  - {failure}")
        print("fix the skeleton (template.yaml / skeleton/) rather than the output.")
        return 2
    print()
    print("scorecard gate passed: the new service meets the golden path.")
    return 0


def _parse_sets(pairs: list[str] | None) -> dict[str, str]:
    out: dict[str, str] = {}
    for pair in pairs or []:
        if "=" not in pair:
            raise ScaffoldError(f"--set expects key=value, got {pair!r}")
        key, value = pair.split("=", 1)
        out[key.strip()] = value
    return out


def _table(rows: list[list[str]], headers: list[str]) -> None:
    widths = [len(h) for h in headers]
    for row in rows:
        for i, cell in enumerate(row):
            widths[i] = max(widths[i], len(str(cell)))
    line = "  ".join(h.ljust(widths[i]) for i, h in enumerate(headers)).rstrip()
    print(line)
    print("  ".join("-" * widths[i] for i in range(len(headers))).rstrip())
    for row in rows:
        print("  ".join(str(cell).ljust(widths[i]) for i, cell in enumerate(row)).rstrip())


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="scaffold", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--template", default=str(HERE.parent / "template.yaml"))
    sub = parser.add_subparsers(dest="command", required=True)

    describe = sub.add_parser("describe", help="print the template's parameters and steps")
    describe.set_defaults(func=cmd_describe)

    new = sub.add_parser("new", help="render the template into a new service")
    new.add_argument("--name", required=True, help="service name (DNS-safe)")
    new.add_argument("--out", default="services", help="output directory (default: services)")
    new.add_argument("--set", action="append", metavar="KEY=VALUE",
                     help="override a template parameter (repeatable)")
    new.add_argument("--owner", dest="owner_override", help="shorthand for --set owner=...")
    new.add_argument("--force", action="store_true", help="overwrite an existing directory")
    new.add_argument("--no-nest", dest="nest", action="store_false",
                     help="write into --out directly instead of --out/<name>")
    new.add_argument("--no-gate", action="store_true", help="skip the scorecard gate")
    new.add_argument("--dry-run", action="store_true")
    new.add_argument("--json", action="store_true", help="machine-readable summary")
    new.set_defaults(func=cmd_new)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return args.func(args)
    except ScaffoldError as exc:
        print(f"scaffold: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
