# golden-path-platform

A self-service golden path a developer **or an AI coding agent** can use to ship
a service safely: one template produces the service skeleton, container image,
Helm chart, pipeline, ArgoCD Application, OpenTelemetry wiring, SLO and incident
runbook — and refuses to hand it over until the platform scorecard says it is
operable.

Everything runs locally: kind, Docker, ArgoCD in-cluster. No cloud account, no
paid service, no Backstage installation required (the template is real Backstage
YAML; a `scaffold` CLI implements the same contract).

```bash
make demo        # scaffold -> kind -> ArgoCD -> /healthz -> scorecard
make check       # runbook lint + scorecard, the gate CI runs
```

---

## Architecture

```mermaid
flowchart LR
  A["Developer or AI agent"] -->|"scaffold new / Backstage UI"| B["template.yaml<br/>Backstage scaffolder v1beta3"]
  B -->|"fetch:template"| C["skeleton/<br/>app · chart · Dockerfile · CI · ArgoCD · OTel · SLO · runbook"]
  C --> D{"scorecard gate<br/>required: owner · SLO · runbook"}
  D -->|"fail: render rejected"| A
  D -->|"pass"| E["services/demo-api<br/>+ delivery artifacts"]
  E -->|"chart copied into gitops repo"| F[("bare git repo<br/>served over dumb HTTP in-cluster")]
  F --> G["ArgoCD<br/>application-controller"]
  G -->|"sync + self-heal"| H["kind cluster<br/>namespace golden-path"]
  H --> I["Pod<br/>/healthz · /readyz · /metrics"]
  C -.-> J["slo/slo.yaml + docs/runbook.md"]
  J --> K["runbook_lint in CI<br/>sections + rollback commands"]
  H -.->|"OTLP if SDK present, JSON spans otherwise"| L["stdout logs / collector"]
```

Why this shape:

- **The template is the product.** `template.yaml` and `skeleton/` are the only
  sources of truth; the CLI reads the template at runtime, so the Backstage path
  and the CLI path cannot drift.
- **The gate is inside the path, not beside it.** `scaffold new` runs the
  scorecard on what it just rendered. A skeleton that produces an unoperable
  service cannot be shipped.
- **ArgoCD is the only deployer.** The demo never runs `kubectl apply` on the
  workload; it applies the generated `Application` and lets GitOps do the rest.

## Repository layout

| Path | What it is |
|---|---|
| `template.yaml` | Backstage scaffolder template: parameters, defaults, steps |
| `skeleton/` | Files the template renders (17 per service) |
| `tools/scaffold.py` | Template runner: parameters → rendered service → scorecard gate |
| `tools/scorecard.py` | 8 checks per service, pass/fail table, JSON/Markdown output |
| `tools/runbook_lint.py` | Runbook contract: frontmatter, sections, steps, rollback |
| `tools/miniyaml.py` | Dependency-free YAML reader so the tools run on bare Python |
| `services/` | Services already on the path (`checkout-api`, `payments-api`, `inventory-api`) |
| `platform/kind/` | kind cluster shape (repo mounted for the in-cluster git server) |
| `platform/argocd/` | In-cluster static git HTTP server + ArgoCD repo registration |
| `scripts/demo.py` | The end-to-end demo orchestrator |
| `catalog/all.yaml` | Backstage Location: template + the three services |
| `AGENTS.md`, `llms.txt` | Agent-readable entry points |

## What the template generates

`python tools/scaffold.py describe` prints the live parameter list (name, owner,
system, tier, port, replicas, image, resources, SLO targets, namespace, gitops
repo). Rendered output:

| Artifact | Contract it satisfies |
|---|---|
| `src/main.py`, `src/otel.py` | `/healthz`, `/readyz`, `/metrics`, W3C trace propagation |
| `Dockerfile`, `.dockerignore` | non-root uid 65532, read-only root filesystem compatible |
| `chart/` | Deployment + Service, probes, requests/limits, `OTEL_*` env, pod annotations |
| `.github/workflows/ci.yaml` | build + lint, plus the platform's reusable scorecard workflow |
| `deploy/argocd/application.yaml` | automated sync, prune, self-heal, `CreateNamespace` |
| `slo/slo.yaml` | indicator, objective, 28d window, burn-rate alerts, budget policy |
| `docs/runbook.md` | frontmatter, symptoms, diagnosis, steps, rollback, escalation |
| `catalog-info.yaml` | Backstage Component with ArgoCD + Kubernetes annotations |
| `AGENTS.md`, `README.md` | local run instructions and agent invariants |
| `.golden-path/receipt.json` | template version + hash + resolved values + file list |

## Run it

### Prerequisites

| Tool | Why | Windows 11 | WSL / Linux |
|---|---|---|---|
| Docker | builds images, hosts the kind node | Docker Desktop with the WSL2 backend, **running** (`docker info` must succeed) | Docker Engine, `docker info` must succeed |
| `kind` >= 0.20 | the local cluster | `winget install -e --id Kubernetes.kind`, or download `kind-windows-amd64.exe`, rename it `kind.exe` and put it on `PATH` | `curl -Lo kind https://kind.sigs.k8s.io/dl/v0.24.0/kind-linux-amd64 && chmod +x kind && sudo mv kind /usr/local/bin/` |
| `kubectl` | applies the generated Application | `winget install -e --id Kubernetes.kubectl` | `sudo apt install kubectl` or the official tarball |
| `git` | builds the gitops repo | `winget install -e --id Git.Git` | `sudo apt install git` |
| GNU `make` | `make demo` | `choco install make`, or run the demo from WSL | `sudo apt install make` |
| Python 3.11+ | the scaffold, scorecard and linter | `winget install -e --id Python.Python.3.12` | `sudo apt install python3` |

Also needed: ~4 GB free disk and outbound HTTPS on the first run (ArgoCD
manifests, `python:3.12-slim`, `alpine:3.20`). On Windows the drive holding the
repository must be shared with Docker Desktop (Settings -> Resources -> File
sharing), because the cluster mounts `.demo/` to serve the gitops repo.

No `make`? `python scripts/demo.py` is exactly what `make demo` runs; 
`python scripts/demo.py --help` lists `--keep` and `--skip-cluster`.

`helm` is only needed for `helm lint`, not for the demo.

### Commands
```bash
make demo            # full path, deletes the kind cluster at the end
KEEP=1 make demo     # leaves the cluster up for inspection
make demo-local      # scaffold + scorecard + lint only (no docker, ~1s)
make check           # the CI gate
make scaffold SERVICE=billing-api
make describe        # template parameters, for humans and agents
```

`make demo` runs eight stages:

| # | Stage | What is proven |
|---|---|---|
| 1 | preflight | docker/kind/kubectl/git present, daemon reachable |
| 2 | scaffold | template renders, scorecard gate passes on the new service |
| 3 | cluster | kind cluster with `.demo/` mounted into the node |
| 4 | argocd | ArgoCD installed, repo-server + controller ready |
| 5 | gitops | bare repo built from the rendered chart, served in-cluster, registered |
| 6 | image | image built and loaded into the node (no registry) |
| 7 | deploy | ArgoCD reports `Synced Healthy`, Deployment rolls out |
| 8 | verify | `/healthz` 200, `/readyz` 200, `/metrics` exposes counters, scorecard printed |

Shape of the output (numbers depend on the machine; this is one Windows 11
laptop with warm Docker images):

```text
[2/8] scaffold a new service from template.yaml
      rendered 17 files -> services/demo-api
      SERVICE      SLO   RUNBOOK  OWNER  PROBES  LIMITS  OTEL  CI  ARGOCD
      demo-api     PASS  PASS     PASS   PASS    PASS    PASS  PASS PASS
[7/8] ArgoCD sync
      argocd: Synced Healthy
[8/8] runtime check + scorecard
      GET /healthz  200 {"status":"ok","service":"demo-api","version":"0.1.0"}
PROOF
  total wall clock   119.2s
```

First run pulls the ArgoCD manifests and two base images, so budget ~4 minutes;
later runs on the same machine took ~2 minutes end to end.

## The scorecard

Eight checks, derived only from files in the service directory:

| Column | Severity | Passes when |
|---|---|---|
| `SLO` | required | `slo/slo.yaml` has window, indicator good/total, availability target, ≥1 burn-rate alert |
| `RUNBOOK` | required | `docs/runbook.md` passes `runbook_lint` |
| `OWNER` | required | `catalog-info.yaml` has a non-placeholder `spec.owner` |
| `PROBES` | recommended | chart values define liveness + readiness paths |
| `LIMITS` | recommended | chart values define cpu/memory requests **and** limits |
| `OTEL` | recommended | chart values wire `OTEL_SERVICE_NAME` + `OTEL_EXPORTER_OTLP_ENDPOINT` |
| `CI` | recommended | a GitHub Actions workflow exists |
| `ARGOCD` | recommended | `deploy/argocd/application.yaml` targets the chart |

Exit codes: `0` clean, `1` a required check failed (or any check with `--strict`).
`--format json` and `--format md` exist for agents and job summaries.

`inventory-api` is intentionally still on the old shape: it fails `PROBES`,
`LIMITS`, `OTEL` and `CI`, so the table shows real drift instead of an all-green
report card. Its required checks pass, which is why CI stays green while the gap
is visible.

## Runbooks are contracts

```yaml
---
service: checkout-api          # must match the directory name
owner: group:payments
severity: p1                   # p1 | p2 | p3
last_reviewed: 2026-10-12      # ISO date, max age 400 days by default
slo: slo/slo.yaml
alerts: [CheckoutFastBurn]
---
```

Required sections: `Summary`, `Symptoms`, `Diagnosis`, `Steps`, `Rollback`,
`Escalation`; at least three numbered steps; at least one runnable rollback
command (`kubectl`, `argocd`, `helm`, `git revert`, ...). The validator fails CI
when any of that drifts — the point is that a runbook nobody can execute at 3am
is not a runbook.

```bash
python tools/runbook_lint.py --json         # machine-readable, for agents
python tools/runbook_lint.py --max-age-days 180
```

## Agent-readable surface

- `AGENTS.md` — repo map, invariants, how to change the template or a check.
- `llms.txt` — llmstxt.org index of the files that matter, with one-line purposes.
- `scaffold describe` — parameters, defaults and steps without reading YAML.
- `scaffold new --json` — machine-readable result: values, file list, path.
- `scorecard --format json` — per-check status + remediation hint.
- `.golden-path/receipt.json` — template version/hash and resolved values, so an
  agent can tell how a service was produced.

No LLM is required at runtime; the env vars `LLM_BASE_URL`, `LLM_API_KEY`,
`LLM_MODEL` are honoured by nothing here on purpose. Agents consume structured
output instead of a chat completion, which keeps the path deterministic and
auditable.

## Design decisions

- **Stdlib-only tools.** `miniyaml` exists because PyYAML is not guaranteed on a
  laptop or in a slim CI image; the parser supports the subset this repo writes
  and raises on anything else instead of misreading it.
- **Stdlib-only service skeleton.** The image builds with no package index, so
  the demo works offline and the cold start is measurable.
- **`/healthz` never checks dependencies, `/readyz` may.** Liveness that fails on
  a dependency turns a partial outage into a restart loop.
- **The demo serves git from inside the cluster.** Host-port tricks are fragile
  behind Docker Desktop; a mounted bare repo plus a static HTTP server speaking
  Git's dumb protocol is deterministic and needs no credentials.
- **Recommended vs required.** New services start green on required checks and
  CI stays honest while legacy services show their gaps.

## What I would do in production

1. **Run real Backstage** with this template (`fetch:template` + `publish:github`
   + `catalog:register`), and keep the CLI as the CI/agent path. The template file
   is already the compatible format.
2. **Replace the local git HTTP server** with a real Git provider and a GitOps layout
   (app-of-apps or ApplicationSets per environment). ArgoCD gets SSO, RBAC,
   projects per team, and HA.
3. **Registry + supply chain**: push to GHCR/ECR with immutable tags, sign with
   cosign, attach SBOM/provenance, and admit only signed images (Kyverno/OPA).
   The current `kind load` step exists purely to keep the demo offline.
4. **Policies as code**: convert the scorecard's recommended checks into cluster
   admission policies (probes, limits, non-root) so drift is blocked at deploy
   time, not just reported. Keep the scorecard as the maturity report.
5. **SLOs as code, compiled**: generate Prometheus recording + alerting rules
   from `slo/slo.yaml` and validate them in CI; today the file is declarative
   only. Add budget-burn dashboards and release freeze automation.
6. **Progressive delivery**: Argo Rollouts with analysis on the SLO metrics,
   instead of a plain RollingUpdate; automatic rollback on burn-rate breach.
7. **Runbook freshness automation**: nightly job opens a PR when
   `last_reviewed` ages out, and links runbooks from alert annotations so the
   pager payload contains the steps.
8. **Secrets**: External Secrets/Sealed Secrets, no plain env values; per-env
   overlays via Kustomize or Helm value files instead of one values.yaml.
9. **Multi-tenancy and cost**: one namespace (or vCluster) per team, ResourceQuota
   and LimitRange defaults, cost labels from `golden-path.io/owner`.
10. **Agent gateway**: expose `scaffold` and `scorecard` through an MCP server so
    coding agents can request services with the same guardrails and audit trail.

## Resume bullets

Metrics are printed by the demo; the bracket shows where each number comes from.

- Built a self-service golden path that takes a service from an empty directory
  to **Synced/Healthy in Kubernetes in under 6 minutes** on a laptop, replacing a
  multi-day manual checklist. `[make demo: "argocd sync …s" + "total wall clock"]`
- Standardised **5 platform requirements** (owner, SLO, runbook, probes, limits)
  across 4 services with an **8-check scorecard** enforced at scaffold time and
  in CI; **100% of required checks green**, with 3 legacy gaps surfaced instead
  of hidden. `[make scorecard: rows × columns, "0 required failure(s)"]`
- Made runbooks machine-checkable: **4 structured runbooks** validated for
  frontmatter, 6 required sections, ≥3 steps and a runnable rollback, with CI
  failing on any drift. `[make runbooks: "all N runbook(s) valid"]`
- Cut onboarding to one command: **17 artifacts per service** (chart, Dockerfile,
  pipeline, ArgoCD Application, OTel wiring, SLO, runbook) plus agent-readable
  `AGENTS.md`/`llms.txt` and a JSON receipt, so humans and coding agents follow
  the same path. `[make demo: "rendered 17 files"]`

## Limitations

- Not a Backstage deployment: the template is real, the UI is not. Steps after
  `fetch:template` are executed by the CLI (scorecard, catalog registration is
  recorded, GitHub publish is skipped).
- The demo pulls `python:3.12-slim`, `alpine/git:latest` and the pinned ArgoCD
  manifests once; it is offline only after those are cached.
- ArgoCD is pinned to `v2.12.4` (`ARGOCD_VERSION` overrides it); the in-cluster
  git server has no auth and is reachable only inside the cluster.
- `inventory-api` is deliberately incomplete to keep the scorecard honest.
- The service skeleton is a stdlib HTTP server: enough to prove the path, not a
  framework. Swap in FastAPI/Go when the first real service needs it, keeping the
  endpoint and env contract.
