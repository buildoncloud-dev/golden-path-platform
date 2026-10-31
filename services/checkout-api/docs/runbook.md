---
service: checkout-api
owner: group:payments
severity: p1
last_reviewed: 2026-10-12
slo: slo/slo.yaml
alerts:
  - CheckoutFastBurn
  - CheckoutSlowBurn
  - CheckoutLatencyBurn
dashboards:
  - https://grafana.example.com/d/golden-path/service?var-service=checkout-api
---

# Runbook: checkout-api

## Summary

checkout-api validates the cart and places orders for the storefront. It runs as
a 4-replica Deployment in `golden-path`, is delivered by ArgoCD from
`services/checkout-api/chart`, and owns the 99.95% availability / p95 250ms
objective. It is the only service allowed to call `payments-api` synchronously
on the request path, so its failures surface to the customer immediately.

## Symptoms

- `CheckoutFastBurn` pages: the 1h error ratio is above 14.4x budget burn.
- p95 latency above 250ms for more than ten minutes during peak traffic.
- Conversion drops while `payments-api` latency looks normal - suspect checkout.
- Pods restarting with `OOMKilled` at the 512Mi limit under large carts.

## Diagnosis

1. Establish scope: is the failure concentrated in one pod (bad node), one zone,
   or all replicas (bad deploy)?

   ```bash
   kubectl -n golden-path get deploy,pods -l app.kubernetes.io/name=checkout-api -o wide
   argocd app get checkout-api
   ```

2. Split the errors by upstream status code. A 5xx from `payments-api` looks
   identical in the aggregate ratio but is a different team's incident.

   ```bash
   kubectl -n golden-path logs deploy/checkout-api --tail=300 | grep '"status":5'
   ```

3. Check whether the current image tag matches the last known-good release; a
   15% trace sample plus a fresh tag is the usual signature of a bad rollout.

   ```bash
   kubectl -n golden-path get deploy checkout-api -o jsonpath='{.spec.template.spec.containers[0].image}'
   argocd app history checkout-api
   ```

4. If latency, not errors, is burning: compare cart size distribution against the
   p95 dashboard before assuming a code regression.

## Steps

1. Acknowledge within 5 minutes and open an incident channel; checkout is tier p1.
2. Freeze ArgoCD auto-sync for the Application so a rolling sync cannot add
   variables while you are measuring.
3. If one pod is bad, delete it and confirm the replacement becomes Ready; if all
   replicas are bad, roll back instead of debugging in place.
4. If `payments-api` is the source of 5xx, page `group:payments` and keep checkout
   serving cached cart validation rather than failing the whole checkout.
5. Capture the trace ids of failing requests from the logs before the pods rotate.
6. Write the timeline into the incident doc within 24h.

## Rollback

Roll back through ArgoCD so Git remains the source of truth:

```bash
argocd app history checkout-api
argocd app rollback checkout-api <REVISION>
argocd app wait checkout-api --health --timeout 300
```

If ArgoCD is unavailable, reverse the Deployment and reconcile afterwards:

```bash
kubectl -n golden-path rollout undo deployment/checkout-api
kubectl -n golden-path rollout status deployment/checkout-api --timeout=180s
```

Done when all four replicas serve `/healthz` 200 and the error ratio is back
under the objective for two consecutive 5 minute windows.

## Escalation

1. `group:payments` on-call, 5 minutes for tier p1.
2. Platform on-call (`group:platform`) if ArgoCD, ingress, or the cluster is the
   cause.
3. Incident commander and engineering manager at 30 minutes without mitigation;
   checkout outages are revenue-impacting and get an exec update at 45 minutes.
