# ${{ values.name }}

${{ values.description }}

Generated from the platform template `golden-path-service` v1.3.0. Owned by
`${{ values.owner }}`, tier `${{ values.tier }}`.

| Concern | Where |
|---|---|
| Runtime | `src/main.py` (stdlib HTTP, `/healthz`, `/readyz`, `/metrics`) |
| Tracing | `src/otel.py` (OTLP when the SDK is installed, JSON spans otherwise) |
| Packaging | `Dockerfile`, `chart/` |
| Delivery | `deploy/argocd/application.yaml` + `.github/workflows/ci.yaml` |
| Reliability | `slo/slo.yaml`, `docs/runbook.md` |

## Local run

```bash
python src/main.py
curl -s localhost:${{ values.port }}/healthz
curl -s localhost:${{ values.port }}/metrics | head
```

## Before you merge

```bash
helm lint chart
helm template ${{ values.name }} chart | kubectl apply --dry-run=client -f -
```

The platform scorecard (run in CI by the reusable workflow) requires the SLO,
the runbook, and an owner; probes, limits, OTEL env and the ArgoCD Application
are checked too. Do not delete `slo/slo.yaml` or `docs/runbook.md` to make a
pipeline green - fix the service instead.
