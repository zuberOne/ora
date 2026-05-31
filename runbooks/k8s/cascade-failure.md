# Cascade Failure — Database Down → Application Crash

## Symptoms
- Multiple alerts firing simultaneously: database tier + application tier
- Database pods have 0 ready replicas
- Application pods crash-looping with connection errors
- Alert grouping: `namespace=ora-test` with multiple alertnames

## Key principle
**Fix the root cause first — always start with the database tier, not the application.**
Fixing the application while the database is down is wasted effort.

## Diagnosis

**Step 1** — Identify the dependency chain:
```bash
kubectl get pods -n <namespace>
# Look for: which pods are failing? what tier are they in?
```

**Step 2** — Check database pod state:
```bash
kubectl describe pod <db-pod> -n <namespace>
kubectl logs <db-pod> -n <namespace> --previous
```

Common database failure causes:
- OOMKill: PostgreSQL exceeded memory limit → increase limit or reduce `shared_buffers`
- PVC full: check `kubectl get pvc -n <namespace>` and disk usage
- Bad config: recent ConfigMap or secret change
- Image pull failure: same as deployment-down

**Step 3** — Check application logs for connection errors:
```bash
kubectl logs <app-pod> -n <namespace> --previous
# Look for: "connection refused", "FATAL: password authentication failed",
#           "dial tcp: connect: connection refused", "context deadline exceeded"
```

**Step 4** — Confirm the blast radius:
```bash
kubectl get events -n <namespace> --sort-by='.lastTimestamp' | tail -20
```

## Recovery sequence

1. **Fix the database first:**
   ```bash
   # If OOMKill — patch the memory limit
   kubectl patch deployment <db-name> -n <namespace> \
     -p '{"spec":{"template":{"spec":{"containers":[{"name":"<container>","resources":{"limits":{"memory":"512Mi"}}}]}}}}'
   
   # If deleted — restore from git
   kubectl apply -f <path-to-db-manifests>
   
   # Wait for DB to be ready
   kubectl rollout status deployment/<db-name> -n <namespace>
   ```

2. **Restart application pods** (they won't recover on their own once DB is back):
   ```bash
   kubectl rollout restart deployment/<app-name> -n <namespace>
   ```

3. **Verify full recovery:**
   ```bash
   kubectl get pods -n <namespace>
   # All pods should be Running, restartCount should stop increasing
   ```

## Related runbooks
- `k8s/deployment-down` — if DB is in ImagePullBackOff or Pending
- `k8s/crashloop` — for detailed exit code analysis on the application tier
