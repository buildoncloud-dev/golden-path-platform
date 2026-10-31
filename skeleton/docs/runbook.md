---
service: ${{ values.name }}
owner: ${{ values.owner }}
severity: ${{ values.tier }}
last_reviewed: ${{ values.today }}
slo: slo/slo.yaml
alerts:
  - ${{ values.name }}FastBurn
  - ${{ values.name }}SlowBurn
  - ${{ values.name }}LatencyBurn
dashboards:
  - https://grafana.example.com/d/golden-path/service?var-service=${{ values.name }}
---

# Runbook: ${{ values.name }}

## Summary

${{ values.name }} (${{ values.description }}) runs as a Deployment in the
`${{ values.namespace }}` namespace and is delivered by ArgoCD from
`services/${{ values.name }}/chart`. It is tier `${{ values.tier }}`, owned by
`${{ values.owner }}`, and its objective is ${{ values.slo_availability }}%
availability with p95 under ${{ values.slo_latency_p95_ms }}ms.

## Symptoms

- `${{ values.name }}FastBurn` fires: error budget is burning faster than 14.4x.
- p95 latency above ${{ values.slo_latency_p95_ms }}ms for more than ten minutes.
- ArgoCD reports the Application as `Degraded` or `OutOfSync`.
- The readiness probe fails and pods flap out of the Service endpoints.

## Diagnosis

1. Confirm the blast radius before touching anything: is it one pod, one
   namespace, or every caller?

   ```bash
   kubectl -n ${{ values.namespace }} get deploy,pods -l app.kubernetes.io/name=${{ values.name }} -o wide
   argocd app get ${{ values.name }}
   ```

2. Read the last 200 log lines and look for the error class, not the message:

   ```bash
   kubectl -n ${{ values.namespace }} logs deploy/${{ values.name }} --tail=200
   ```

3. Check the request mix and error ratio from the service's own metrics:

   ```bash
   kubectl -n ${{ values.namespace }} port-forward svc/${{ values.name }} 8080:${{ values.port }}
   curl -s localhost:8080/metrics | grep golden_path_http
   ```

4. Compare the running image tag with what ArgoCD wants. A silent rollback or a
   pinned digest mismatch explains most "it worked an hour ago" pages.

## Steps

1. Acknowledge the page and post the incident link in the owning team's channel
   with the tier (`${{ values.tier }}`) and the failing objective.
2. If the burn started within the last 30 minutes, correlate with the most
   recent ArgoCD sync and image tag change before changing anything.
3. If a single pod is unhealthy while the rest serve traffic, delete that pod and
   watch the replacement become Ready.
4. If every replica is failing, roll back (next section) instead of debugging in
   production; capture a heap dump or a debug log bundle first if the failure is
   reproducible.
5. Record the timeline in the incident doc within 24h and open a follow-up ticket
   for the root cause.

## Rollback

Preferred: roll back through ArgoCD so Git stays the source of truth.

```bash
argocd app history ${{ values.name }}
argocd app rollback ${{ values.name }} <REVISION>
argocd app wait ${{ values.name }} --health --timeout 300
```

If ArgoCD is unavailable, reverse the Deployment directly and then reconcile Git:

```bash
kubectl -n ${{ values.namespace }} rollout undo deployment/${{ values.name }}
kubectl -n ${{ values.namespace }} rollout status deployment/${{ values.name }} --timeout=180s
```

Rollback is complete when `/healthz` returns 200 on every replica, the error
ratio is back under the SLO, and `argocd app get` reports `Synced`/`Healthy`.

## Escalation

1. Owning team on-call: `${{ values.owner }}` (15 minutes to acknowledge).
2. Platform on-call: `group:platform`, when the cause is the cluster, ArgoCD, or
   the shared ingress rather than the service.
3. Incident commander for tier `p1`: page the on-call manager and open an
   incident channel; do not wait for the 30 minute SLO review.
