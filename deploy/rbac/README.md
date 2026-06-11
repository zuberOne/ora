# Ora RBAC — Cluster Security Wall

The cluster is the hard security wall for Ora.  Python flags and the
`ORA_REMEDIABLE_NAMESPACES` allowlist are a convenience layer that gives clean
pre-flight errors; RBAC is what actually enforces the boundary.  If a
RoleBinding does not exist, the API server rejects the call regardless of what
the Python config says.

## Two postures

| File | Posture | When to use |
|---|---|---|
| `ora-readonly.yaml` | Week-1 shadow | Ora observes and alerts; zero mutation |
| `ora-remediator.yaml` | Week-2 gated | Ora may remediate in explicitly listed namespaces |

`ora-remediator.yaml` is **additive** — apply `ora-readonly.yaml` first.

### What `ora-readonly.yaml` creates

- `Namespace` **ora-system** — home for all Ora infrastructure objects.
- `ServiceAccount` **ora** in `ora-system`.
- `ClusterRole` **ora-readonly** — get/list/watch on pods, pods/log, events,
  namespaces, nodes, services, endpoints, configmaps, PVCs, PVs,
  resourcequotas, limitranges, deployments, replicasets, statefulsets,
  daemonsets, jobs, cronjobs, ingresses, networkpolicies.  **Secrets are
  excluded entirely.**
- `ClusterRoleBinding` binding `ora-readonly` → `ora` SA.

### What `ora-remediator.yaml` adds

- `ClusterRole` **ora-sandbox-manager** — create/get/list/watch/delete on
  namespaces, resourcequotas, limitranges.  Delete on namespaces is intentional
  for sandbox GC; the GC code enforces the `ora.dev/sandbox=true` label check
  because RBAC cannot express label selectors.
- `ClusterRoleBinding` for `ora-sandbox-manager` → `ora` SA. Includes
  create/get on RoleBindings plus `bind` scoped (by `resourceNames`) to exactly
  the `ora-sandbox-writer` ClusterRole — the K8s anti-escalation mechanism that
  lets Ora grant itself write access *only* via that one role.
- `ClusterRole` **ora-sandbox-writer** — get/list/watch/create/patch/update on
  deployments, deployments/scale, replicasets, pods, configmaps, services.
  **No delete on workloads. Not bound cluster-wide.** `create_sandbox` creates
  a RoleBinding to it inside each new `{plan}-sandbox` namespace, so the write
  verbs exist only where a sandbox exists and are garbage-collected with the
  namespace.

Ora never writes to remediable/production namespaces directly — the promote
path emits a GitOps PR artifact. `ORA_REMEDIABLE_NAMESPACES` gates which
alerts may enter the sandbox flow (clean pre-flight errors); RBAC is the wall
for every actual write.

## Applying on minikube

```bash
# Week-1: shadow posture only
kubectl apply -f deploy/rbac/ora-readonly.yaml

# Week-2: add remediation on top
kubectl apply -f deploy/rbac/ora-remediator.yaml
```

To add a new remediable namespace (e.g. `staging`), just add it to
`ORA_REMEDIABLE_NAMESPACES` — no extra RBAC is needed: sandbox write access is
granted per sandbox namespace automatically by `create_sandbox`, and Ora never
writes to the remediable namespace itself (fixes ship as GitOps PR artifacts).

## Minting a kubeconfig for the `ora` SA (long-lived token)

The Ora container runs outside the cluster, so it needs a static kubeconfig.
Create a long-lived token using the `kubernetes.io/service-account-token`
annotation method (works on Kubernetes ≥ 1.24):

```bash
# 1. Create the token Secret
kubectl apply -f - <<EOF
apiVersion: v1
kind: Secret
metadata:
  name: ora-token
  namespace: ora-system
  annotations:
    kubernetes.io/service-account.name: ora
type: kubernetes.io/service-account-token
EOF

# 2. Wait for the token to be populated (usually instant)
kubectl -n ora-system get secret ora-token -o jsonpath='{.data.token}' | base64 -d | head -c 20 && echo "..."

# 3. Extract cluster info and build the kubeconfig
CLUSTER_NAME=$(kubectl config current-context)
SERVER=$(kubectl config view --minify -o jsonpath='{.clusters[0].cluster.server}')
CA=$(kubectl -n ora-system get secret ora-token -o jsonpath='{.data.ca\.crt}')
TOKEN=$(kubectl -n ora-system get secret ora-token -o jsonpath='{.data.token}' | base64 -d)

cat > ora-kubeconfig.yaml <<KUBECONFIG
apiVersion: v1
kind: Config
clusters:
- cluster:
    certificate-authority-data: ${CA}
    server: ${SERVER}
  name: ${CLUSTER_NAME}
contexts:
- context:
    cluster: ${CLUSTER_NAME}
    user: ora
  name: ora
current-context: ora
users:
- name: ora
  user:
    token: ${TOKEN}
KUBECONFIG

# 4. Mount ora-kubeconfig.yaml into the Ora container at /home/ora/.kube/config
#    (read-only) — the default path used by kubectl inside the container.
```

Keep `ora-kubeconfig.yaml` out of version control — it contains a long-lived
bearer token.

## Verifying permissions with `kubectl auth can-i`

Use `--as=system:serviceaccount:ora-system:ora` to impersonate the SA.

```bash
# Should be "yes" — readonly posture
kubectl auth can-i get pods --as=system:serviceaccount:ora-system:ora
# yes

# Should be "no" — readonly posture cannot delete namespaces
kubectl auth can-i delete namespace --as=system:serviceaccount:ora-system:ora
# no  (becomes "yes" after ora-remediator.yaml is applied — see note above)

# Should be "yes" after ora-remediator.yaml is applied
kubectl auth can-i create namespace --as=system:serviceaccount:ora-system:ora
# yes

# Should always be "no" — secrets are never granted
kubectl auth can-i get secrets --as=system:serviceaccount:ora-system:ora
# no

# Sandbox-scoped check — "no" in arbitrary namespaces; "yes" only inside a
# live sandbox namespace (create_sandbox binds ora-sandbox-writer there)
kubectl auth can-i patch deployments -n some-app-ns --as=system:serviceaccount:ora-system:ora
# no
kubectl auth can-i patch deployments -n <plan>-sandbox --as=system:serviceaccount:ora-system:ora
# yes (while the sandbox exists)

# Namespace-scoped check — no inside kube-system (no RoleBinding there)
kubectl auth can-i patch deployments -n kube-system --as=system:serviceaccount:ora-system:ora
# no
```
