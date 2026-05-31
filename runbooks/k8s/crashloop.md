# Pod CrashLoopBackOff

## Symptoms
- Pods repeatedly restarting, `STATUS: CrashLoopBackOff`
- `kube_pod_container_status_restarts_total` increasing
- Alert: `CrashLoopBackOff`, `PodCrashLooping`, or deployment showing 0 ready replicas

## Diagnosis

**Step 1** — Get logs from the last crash (before restart):
```bash
kubectl logs <pod> -n <namespace> --previous
# --previous fetches logs from the terminated container instance
```

**Step 2** — Check exit code:
```bash
kubectl describe pod <pod> -n <namespace>
# Look for: Last State: Terminated, Reason: Error, Exit Code: N
```

Exit code guide:
- `1` — application error on startup (missing config, failed assertion, panic)
- `137` — OOM kill (memory limit exceeded); check `kubectl top pod`
- `139` — segfault
- `143` — SIGTERM (graceful shutdown requested but pod re-scheduled)

**Step 3 — Exit code 1 (application startup failure):**

Common causes:
- Missing environment variable: look for `KeyError`, `undefined variable`, `required env var not set`
- Missing config file: look for `no such file`, `config file not found`, `ENOENT`
- Failed database connection on startup: look for `connection refused`, `FATAL: password authentication failed`
- Missing Kubernetes secret or ConfigMap: check volume mounts

```bash
kubectl describe pod <pod> -n <namespace>
# Check: Volumes section, EnvFrom, Environment
kubectl get configmap,secret -n <namespace>
```

**Step 4 — Exit code 137 (OOMKill):**
```bash
kubectl top pod -n <namespace>
kubectl describe pod <pod> -n <namespace>
# Look for: OOMKilled in Last State
```
Resolution: increase memory limit in Deployment spec or investigate memory leak

## Recovery

For missing config/secret:
```bash
# Recreate missing ConfigMap from git
kubectl apply -f <path-to-configmap.yaml>
```

For bad image / broken code:
```bash
kubectl rollout undo deployment/<name> -n <namespace>
kubectl rollout status deployment/<name> -n <namespace>
```

## Related runbooks
- `k8s/missing-configmap` — specific to missing ConfigMap volume mounts
- `k8s/deployment-down` — if all replicas are unavailable
