---
service: payments-api
owner: group:payments
severity: p1
last_reviewed: 2026-09-28
slo: slo/slo.yaml
alerts:
  - PaymentsFastBurn
  - PaymentsSlowBurn
dashboards:
  - https://grafana.example.com/d/golden-path/service?var-service=payments-api
---

# Runbook: payments-api

## Summary

payments-api authorizes cards through the external PSP and is the settlement
boundary for the storefront: it holds the only credentials allowed to call the
provider. It runs 3 replicas in `golden-path`, owned by `group:payments`, with a
99.99% objective and a 400ms p95. It never retries a charge blindly - duplicate
authorizations cost real money.

## Symptoms

- `PaymentsFastBurn` pages: 5xx ratio above 14.4x budget burn over 1h.
- PSP timeout rate climbing while checkout error rate rises in lockstep.
- Authorization latency p95 above 400ms with a healthy pod count.
- Duplicate charge reports from finance: check idempotency-key handling first.

## Diagnosis

1. Separate our errors from the provider's. Provider 5xx and timeouts are
   reported by the `psp_request_duration` panel, not by our own 500s.

   ```bash
   kubectl -n golden-path logs deploy/payments-api --tail=200 | grep -i psp
   kubectl -n golden-path get pods -l app.kubernetes.io/name=payments-api
   ```

2. Confirm the running image and whether a sync happened in the last hour:

   ```bash
   argocd app get payments-api
   kubectl -n golden-path get deploy payments-api -o jsonpath='{.spec.template.spec.containers[0].image}'
   ```

3. Check the PSP status page and our timeout configuration
   (`PSP_TIMEOUT_MS=1200`). A provider incident usually shows as timeouts, not
   as 4xx.
4. If only one replica fails, inspect its node and restart count before blaming
   the provider.

## Steps

1. Acknowledge within 5 minutes; payments is tier p1 and revenue-blocking.
2. Freeze deploys: suspend ArgoCD auto-sync for the Application.
3. If the PSP is down, switch the checkout path to the "authorize later" queue
   flag (owned by `group:payments`) rather than retrying charges.
4. If our error rate is the cause and correlates with a recent sync, roll back.
5. Verify no duplicate authorizations were created during the incident by
   querying the idempotency key ledger for the affected window.
6. Hand finance a list of affected order ids within 24h if duplicates exist.

## Rollback

Roll back the Application through ArgoCD:

```bash
argocd app history payments-api
argocd app rollback payments-api <REVISION>
argocd app wait payments-api --health --timeout 300
```

Emergency path when ArgoCD itself is degraded:

```bash
kubectl -n golden-path rollout undo deployment/payments-api
kubectl -n golden-path rollout status deployment/payments-api --timeout=180s
```

Rollback is safe with respect to money only if the previous revision is
idempotency-compatible; check the release notes before rolling back across a
schema change.

## Escalation

1. `group:payments` on-call, 5 minutes.
2. PSP account manager, if the provider confirms an incident longer than 30
   minutes.
3. Finance controller for duplicate-charge reconciliation, same business day.
4. Engineering manager and incident commander at 30 minutes without mitigation.
