# Deployment Down — 0 Ready Replicas

## Symptoms
- `kube_deployment_status_replicas_ready == 0` for more than 30 seconds
- Alert: `BrokenWorkerDown` or similar `DeploymentDown` / `DeploymentUnavailable`
- Pods stuck in `Pending`, `ImagePullBackOff`, `ErrImagePull`, or `ContainerCreating`

## Diagnosis

**Step 1** — Check deployment status:
```bash
kubectl describe deployment <name> -n <namespace>
# Look for: AvailableReplicas, UnavailableReplicas, Conditions
```

**Step 2** — Check pod states:
```bash
kubectl get pods -n <namespace> -l app=<name>
```

**Step 3a — ImagePullBackOff / ErrImagePull:**
```bash
kubectl describe pod <pod> -n <namespace>
# Events will show: Failed to pull image "registry/image:tag"
```
Causes:
- Image tag does not exist (bad CI/CD push, wrong tag)
- Private registry missing pull secret
- Registry hostname does not resolve (typo in image URL)

Resolution:
1. Fix the image reference in the Deployment spec or Helm values
2. Roll back: `kubectl rollout undo deployment/<name> -n <namespace>`
3. If private registry: `kubectl create secret docker-registry regcred ...` and add to spec

**Step 3b — Pending (no nodes with sufficient resources):**
```bash
kubectl describe pod <pod> -n <namespace>
# Events: 0/N nodes are available: insufficient memory/cpu
```
Resolution: scale node pool, reduce resource requests, or evict lower-priority pods

**Step 3c — ContainerCreating (volume issue):**
```bash
kubectl describe pod <pod> -n <namespace>
# Events: MountVolume.SetUp failed, ConfigMap/Secret not found
```
Resolution: check that all referenced ConfigMaps, Secrets, and PVCs exist

## Step 4 — Verify recovery
```bash
kubectl rollout status deployment/<name> -n <namespace>
```

## Related runbooks
- `k8s/missing-configmap` — if cause is a missing ConfigMap
- `k8s/crashloop` — if pods start but immediately exit
