# AGENTS.md

Instructions for an AI coding agent (or a new human) working **on this
repository**. For agents working **inside a generated service**, read that
service's own `AGENTS.md` instead.

## What this repo is

The platform half of a golden path: a Backstage-format template plus the tooling
that renders, gates and reports services. It runs on a laptop with `docker`,
`kind`, `kubectl`, `git`, `make` and bare `python` — no PyYAML, no Backstage, no
cloud.

Read in this order: `README.md` (why) → `template.yaml` (the contract) →
`tools/scaffold.py` (how it is executed) → `tools/scorecard.py` (what "safe to
ship" means).

## Map

| Need | File |
|---|---|
| Add/rename a template parameter | `template.yaml` (`spec.parameters`), then the `fetch:template` values map, then the skeleton that consumes it |
| Change what every service gets | `skeleton/` |
| Change how rendering works | `tools/scaffold.py` |
| Change the definition of "good" | `tools/scorecard.py` (`CHECKS`, `_CHECK_FUNCS`) |
| Change the runbook contract | `tools/runbook_lint.py` |
| Change the demo | `scripts/demo.py`, `platform/` |
| Existing services | `services/<name>/` |

## Commands

```bash
make demo            # full: scaffold -> kind -> ArgoCD -> HTTP check -> scorecard
make demo-local      # artifacts only, no docker (~10s), what CI runs
make check           # runbook lint + scorecard (the gate)
make describe        # template parameters
python tools/scaffold.py new --name x --dry-run
python tools/scorecard.py services/checkout-api --format json
python tools/runbook_lint.py --json
```

## Invariants

1. `template.yaml` is the only source of parameters. `scaffold.py` must not
   invent defaults; if a value is needed, add it to the template.
2. Every value the skeleton uses must be in the `fetch:template` values map.
   Rendering fails on unknown `${{ values.* }}` keys — do not silence that check.
3. A freshly scaffolded service must pass the scorecard with `--strict`. If it
   does not, the skeleton is wrong, not the check.
4. `services/*` is generated output. Fix the template, then regenerate; do not
   hand-patch a service to make CI green.
5. Required checks stay small. Anything a new service cannot satisfy on day one
   belongs in "recommended".
6. No runtime dependency on an LLM, a network, or a package index in `tools/`
   or `scripts/`. Stdlib only.

## Recipe: add a service parameter

1. Add it under the right group in `template.yaml` `spec.parameters`, with a
   default (and `required` only if there is no sensible default).
2. Add `name: ${{ parameters.name }}` to the `fetch:template` `values` map.
3. Use `${{ values.name }}` in `skeleton/`.
4. Bump `metadata.annotations.golden-path.io/template-version` and the copies in
   `skeleton/catalog-info.yaml`, `skeleton/deploy/argocd/application.yaml`,
   `skeleton/README.md`.
5. `python tools/scaffold.py new --name smoke-check --out /tmp/out --no-gate`
   then `python tools/scorecard.py /tmp/out/smoke-check --strict`.

## Recipe: add a scorecard check

1. Write `_check_<id>(service_dir) -> (bool, detail)` in `tools/scorecard.py`.
2. Add a `Check(...)` entry to `CHECKS` **and** to `_CHECK_FUNCS`. Column order in
   the table follows `CHECKS`; the requirement order (SLO, RUNBOOK, OWNER, PROBES,
   LIMITS) is intentional, keep it.
3. Choose severity honestly: `required` blocks scaffolding and CI.
4. Update the table in `README.md` and, if the check needs a file, add it to
   `skeleton/`.
5. Prove both directions: a passing service (`services/checkout-api`) and a
   failing one (`services/inventory-api`).

## Runbook contract

Runbooks are `docs/runbook.md` in each service. Required frontmatter: `service`,
`owner`, `severity` (p1/p2/p3), `last_reviewed`, `slo`, `alerts`. Required
sections: `Summary`, `Symptoms`, `Diagnosis`, `Steps`, `Rollback`, `Escalation`.
`Steps` needs ≥3 numbered items; `Rollback` needs ≥1 runnable command. The
validator is the arbiter — do not argue with it in a review, change it in
`tools/runbook_lint.py` if the rule is wrong.

## Debugging `make demo`

| Symptom | First thing to check |
|---|---|
| `docker daemon is not reachable` | start Docker Desktop / colima |
| kind create fails on mount | the repo path must be shareable with Docker; `.demo/` is created for you |
| ArgoCD never leaves `Unknown` | `kubectl -n gitops logs deploy/git-http` and the repo Secret in `argocd` |
| `ImagePullBackOff` | `kind load docker-image` ran before the Application was applied? |
| `Synced` but not `Healthy` | `kubectl -n golden-path describe pod -l app.kubernetes.io/name=demo-api` |
| scorecard gate fails on a fresh service | the skeleton drifted from the checks — fix `skeleton/` |
| demo deletes the cluster after a failure | it should not; pass `--keep`, and fix `cleanup()` if it does |

## Environment

| Variable | Used by | Meaning |
|---|---|---|
| `DEMO_SERVICE` | `scripts/demo.py` | service name (default `demo-api`) |
| `ARGOCD_VERSION` | `scripts/demo.py` | ArgoCD manifest tag (default `v2.12.4`) |
| `OTEL_EXPORTER_OTLP_ENDPOINT` | service runtime | where spans go; empty means stdout fallback |
| `OTEL_TRACES_SAMPLER_ARG` | service runtime | sample ratio |
| `LLM_BASE_URL`, `LLM_API_KEY`, `LLM_MODEL` | nothing | no LLM is used at runtime; structured JSON output replaces it |

## Do not

- Add a `requirements.txt` to `tools/`; the point is zero-install tooling.
- Commit `.demo/`, `services/demo-*/`, or a kubeconfig.
- Make a check pass by deleting `slo/slo.yaml`, `docs/runbook.md` or a probe.
- Weaken `--strict` in `service-golden-path.yaml`: that is the only thing keeping
  services honest after generation.
