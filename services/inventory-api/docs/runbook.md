---
service: inventory-api
owner: group:supply-chain
severity: p2
last_reviewed: 2026-08-19
slo: slo/slo.yaml
alerts:
  - InventoryFastBurn
dashboards:
  - https://grafana.example.com/d/golden-path/service?var-service=inventory-api
---

# Runbook: inventory-api

## Summary

inventory-api serves warehouse stock levels and holds reservations for carts. One
replica in `golden-path`, owned by `group:supply-chain`, 99.5% availability and a
600ms p95. It predates the current template: probes, resource limits and OTEL
env are still missing (PLAT-441), so treat a hung pod as a manual-restart case
rather than relying on kubelet health checks.

## Symptoms

- `InventoryFastBurn` opens a ticket: error ratio 14.4x over a 2h window.
- Stock levels return stale data or `0` for SKUs that are in stock.
- Reservation holds leak: carts keep stock reserved after expiry.
- Pod is `Running` but stops serving - with no liveness probe, nothing restarts it.

## Diagnosis

1. Check that the single pod is actually serving; without probes the Deployment
   will happily report 1/1 Ready while the process is wedged.

   ```bash
   kubectl -n golden-path get pods -l app.kubernetes.io/name=inventory-api
   kubectl -n golden-path port-forward svc/inventory-api 8080:8080
   curl -s -o /dev/null -w '%{http_code}\n' localhost:8080/healthz
   ```

2. Look for reservation-hold churn in the logs (holds created vs released):

   ```bash
   kubectl -n golden-path logs deploy/inventory-api --tail=300 | grep -i reservation
   ```

3. Compare stock levels for one SKU against the warehouse system of record; a
   mismatch means the sync job, not the API, is failing.
4. Check whether the pod was rescheduled (node pressure) since there are no
   resource limits to protect it.

## Steps

1. Acknowledge the ticket; inventory is tier p2, no page.
2. Confirm whether the failure is serving traffic or syncing stock; they have
   different owners inside the team.
3. If the process is wedged, delete the pod - there is no liveness probe to do it
   for you - and confirm `/healthz` responds on the replacement.
4. If reservations are leaking, run the expiry reconciliation job before
   restarting anything; a restart alone does not release held stock.
5. Reconcile affected SKUs with the warehouse system and tell support which
   products may show wrong availability.

## Rollback

Roll back through ArgoCD:

```bash
argocd app history inventory-api
argocd app rollback inventory-api <REVISION>
argocd app wait inventory-api --health --timeout 300
```

Direct fallback while ArgoCD is unavailable:

```bash
kubectl -n golden-path rollout undo deployment/inventory-api
kubectl -n golden-path rollout status deployment/inventory-api --timeout=180s
```

After a rollback, re-run the reservation expiry job: the previous revision may
have created holds with the newer TTL.

## Escalation

1. `group:supply-chain` on-call during business hours; next business day for
   overnight tickets unless checkout is blocked.
2. `group:payments` if reservations are blocking checkout conversions.
3. Platform on-call for cluster-level causes; mention PLAT-441, the missing
   probes and limits make this service harder to operate than the rest.
