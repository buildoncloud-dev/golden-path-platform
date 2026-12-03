# A golden path that refuses to ship

I built this after watching the same thing happen three times: a service lands on a Friday with a Deployment and a pipeline, and nothing else. No owner in the catalog, no SLO, no runbook. The checklist that was supposed to prevent that lives in a wiki page nobody opens during an incident. Coding agents now produce services in an hour, so that gap widens faster.

I wanted a path where the artifacts are generated rather than remembered, and where the gate sits inside generation, so a service that cannot be operated never gets handed over. I also wanted it runnable by an agent with no browser: everything is a CLI over files, plus a local kind cluster for proof.

## What it is

A Backstage scaffolder template (`scaffolder.backstage.io/v1beta3`) with parameters for name, owner, tier, port, resources and SLO targets. Rendering it produces 17 files: the service, Dockerfile, Helm chart, GitHub Actions pipeline, ArgoCD Application, OpenTelemetry wiring, SLO, runbook and catalog entry. A CLI (`tools/scaffold.py`) reads that same template at runtime, so testing the path does not require running Backstage. An eight-check scorecard and a runbook linter do the judging. Three services are checked in as references, one of them deliberately half-migrated.

## Decisions and trade-offs

**The template is the source of truth.** `scaffold.py` parses `template.yaml` on every run: defaults, the `fetch:template` value map, the step list. If the skeleton asks for a value the template does not provide, rendering fails and names the key. The trade-off is that I reimplemented part of the scaffolder: `${{ parameters.x }}` in step inputs, `${{ values.x }}` in files, no Nunjucks filters, no conditional steps. When a template uses something outside that subset, the CLI refuses rather than rendering approximately. For a team already running Backstage the CLI is redundant; for tests and agents it is the only way in.

**The gate is inside scaffolding.** `scaffold new` renders, scores what it rendered, and exits 2 if a required check fails. That catches skeleton drift at creation: delete probes from `values.yaml` and every new service fails immediately, not six months later. It does not stop later drift; that is the CI job, calling the same module.

**Required versus recommended.** Only owner, SLO and runbook block. Probes, limits, OTEL env, pipeline and ArgoCD Application are reported but do not fail the build. I am not entirely happy with that split: `inventory-api` passes CI with no liveness probe and no memory limit. Blocking every legacy service on day one would have produced either a mass exemption or a red pipeline everyone learns to ignore. The service workflow runs with `--strict`, so new services get the full set; the platform report stays advisory.

**Runbooks are checked as data.** Frontmatter (service, owner, severity, review date, alerts), six fixed sections, at least three numbered steps, and at least one runnable command in Rollback. Review dates older than 400 days fail. This proves structure, not judgement: a runbook can pass and still be wrong. It does catch the common failure, which is a rollback section with no command in it.

**No Python dependencies in the tooling.** `miniyaml.py` exists because PyYAML is not guaranteed on a laptop or in a slim CI image. It handles the subset this repo writes and raises on anchors, aliases and multi-document files instead of guessing. That is about 1,900 lines of Python across 57 tracked files.

**ArgoCD is the only deployer.** The demo applies the generated Application and nothing else. The image is built and loaded into the node, and the gitops repo is served from inside the cluster, because host-port tricks are unreliable behind Docker Desktop and a hosted git provider was out of scope. The cost: it proves GitOps mechanics, not registry mechanics — no pull secrets, no signing.

## The failure

ArgoCD has to read a git repository. I started with the obvious thing: the `alpine/git` image running `git daemon`. The pod crash-looped with `git: 'daemon' is not a git command. See 'git --help'.` Alpine splits `git-daemon` into a separate package. `rollout status` sat there until the timeout.

Second attempt, to avoid the daemon: serve the bare repo with `python -m http.server` and run `git update-server-info` so `info/refs` exists. Git's dumb HTTP protocol asks nothing of the server but static files. From inside `argocd-repo-server`, `git ls-remote` returned the right SHA and a full clone worked. ArgoCD still failed with `failed to generate manifest ... unexpected EOF` after 259 ms.

The cause is discovery versus checkout: ArgoCD resolves `main` to a commit, then fetches that commit by SHA. Dumb HTTP serves only advertised refs, cannot produce an object graph for an unadvertised SHA, and the fetch ends early as EOF.

The fix: a small image from `alpine:3.20` with `apk add --no-cache git-daemon`, loaded into kind like the app image, on port 9418. The smart protocol handles fetch-by-SHA, and sync went to `Synced Healthy` in 10.8 seconds. The failed attempt is documented in the manifest comment so nobody repeats it.

A smaller one from the same session: on Windows, `shutil.rmtree(path, ignore_errors=True)` quietly did nothing because git marks object files read-only, so the second run died on `destination path already exists`. The fix walks the tree, clears the read-only bit, deletes, then asserts the path is gone. The lesson is that `ignore_errors=True` hides exactly the failures worth seeing.

## Results

Measured on one Windows 11 laptop with Docker Desktop, from a fresh clone, following only the README:

| Run | Wall clock | ArgoCD sync |
|---|---|---|
| First fresh clone | 119.2 s | 10.8 s |
| Second clone, run A | 103.7 s | 10.8 s |
| Same clone, run B | 102.8 s | 10.7 s |

Stage timings from the instrumented run: scaffold 0.1 s for 17 files including the scorecard gate; kind cluster 33.7 s; ArgoCD 42.7 s; git server plus repo 13.9 s; image build and load 13.2 s.

The scorecard covers 4 services × 8 checks. Result: 5 gaps, all on `inventory-api`, zero required failures. `runbook_lint` passes 4 of 4. `/healthz` returns `200 {"status":"ok","service":"demo-api","version":"0.1.0"}`, `/readyz` returns 200, and `/metrics` exposes the counter the SLO query reads.

The fresh-clone test was worth doing for its own sake: five defects, mostly documentation. The README listed `kind` without an install command; `@echo "..."` in the Makefile printed literal quotes under `cmd.exe`; a `->` in the help text was read as output redirection and swallowed two lines; three timings were wrong; and the failure path printed "cluster kept" when no cluster existed. All fixed, and a second run in the same clone now passes.

## What I would change in production

Put a real registry in the loop with immutable tags, cosign signatures and an admission policy that only runs signed images. Replace the in-cluster git server with a real provider and ApplicationSets per environment. Compile `slo/slo.yaml` into Prometheus rules and validate them in CI instead of leaving it declarative. Move the recommended checks into admission control so drift is blocked at deploy time, and keep the scorecard as the maturity report. Add Argo Rollouts with analysis on burn rate. Open a PR when a runbook's review date ages out. Put secrets behind External Secrets, and expose `scaffold` and `scorecard` over MCP so agents get the same gate as people, with an audit trail.

None of that is in the POC. What is in the POC is the part I care about: the path produces the artifacts, checks them, and says no.
