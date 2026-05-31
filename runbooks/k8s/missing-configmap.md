# Missing ConfigMap — Pod CrashLoop

## Symptoms
- Pod crash-looping with exit code 1
- Application logs: `FATAL: config file not found: /config/settings.yaml`
- kubectl describe pod shows volume mount error or pod restarting repeatedly
- Deployment has 0 ready replicas

## Diagnosis

**Step 1** — Check pod logs for the exact failure message:
```bash
kubectl logs <pod> -n <namespace> --previous
```

**Step 2** — Check if the ConfigMap exists:
```bash
kubectl get configmap -n <namespace>
```

**Step 3** — Check pod events for volume-related errors:
```bash
kubectl describe pod <pod> -n <namespace>
# Look for: "MountVolume.SetUp failed" or "configmap not found"
```

**Step 4** — Check recent changes:
```bash
kubectl get events -n <namespace> --sort-by='.lastTimestamp'
```

## Resolution

**If ConfigMap was accidentally deleted — restore from Git:**
```bash
kubectl apply -f demo_deploy/scenarios/manifests/configmap-demo/configmap.yaml
```

**If content is unknown — check git history:**
```bash
git log --oneline -- demo_deploy/scenarios/manifests/configmap-demo/configmap.yaml
git show <commit>:demo_deploy/scenarios/manifests/configmap-demo/configmap.yaml
```

**Verify recovery:**
```bash
kubectl rollout status deployment/demo-app -n ora-test
```

## Prevention
- Manage ConfigMaps via GitOps (ArgoCD/Flux) — never delete manually in production
- Use `kubectl delete` with caution; prefer patching over deleting
- For sensitive config, use Sealed Secrets or External Secrets Operator
