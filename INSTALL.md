# Ora — Local Setup Guide

## Prerequisites

- [minikube](https://minikube.sigs.k8s.io/) v1.32+
- `kubectl`
- [ArgoCD CLI](https://argo-cd.readthedocs.io/en/stable/cli_installation/) (`argocd`)
- Python 3.11+
- Anthropic API key with access to Claude Opus 4

---

## Quick setup (recommended)

```bash
minikube start --cpus 4 --memory 8192 --driver docker
git clone https://github.com/zuberOne/ora.git && cd ora
./setup.sh
```

The repo is **public**, so ArgoCD syncs it with no credentials — you don't need a
GitHub account or token to run the demo. Only pass `GH_PAT=ghp_... ./setup.sh` if
you forked into a *private* repo (and repointed the `repoURL`s / set
`ORA_REPO_URL`, `ORA_REPO_USER`).

`setup.sh` installs ArgoCD, the monitoring stack (Prometheus + Alertmanager +
Loki + Promtail), and Crossplane; generates an ArgoCD API token; and writes
`ORA_PROMETHEUS_URL`, `ORA_LOKI_URL`, and `ORA_ARGOCD_TOKEN` into `.env`
automatically. It does **not** deploy the broken-workload scenarios — you do that
yourself so you control which alerts fire and when (see
[Deploy demo scenarios](#deploy-demo-scenarios)).

After it finishes, add your Anthropic API key:

```bash
echo "ORA_ANTHROPIC_API_KEY=sk-ant-..." >> .env
source .venv/bin/activate
python -m ora.server
```

Test it:

```bash
python scripts/test_run.py --crashloop
open http://localhost:8023/reports
```

**Access URLs:**

| Service | URL |
|---|---|
| Ora reports UI | `http://localhost:8023/reports` |
| Prometheus | `http://$(minikube ip):30090` |
| Loki | `http://$(minikube ip):30300` |
| ArgoCD UI | `https://localhost:44380` |

---

## Deploy demo scenarios

`setup.sh` provisions the platform but does **not** deploy the broken workloads,
so you control which alerts fire and when. Deploy them yourself:

```bash
# All scenarios at once (ArgoCD app-of-apps):
kubectl apply -f demo_deploy/argocd-apps/ora-demo.yaml

# …or one at a time:
kubectl apply -f demo_deploy/scenarios/apps/crashloop.yaml      # CrashLoopBackOff
kubectl apply -f demo_deploy/scenarios/apps/broken-worker.yaml  # ImagePullBackOff
kubectl apply -f demo_deploy/scenarios/apps/cascade.yaml        # DB-down cascade (two alerts)
kubectl apply -f demo_deploy/scenarios/apps/configmap-demo.yaml # starts healthy

# …or apply raw manifests directly, without ArgoCD:
kubectl apply -f demo_deploy/scenarios/manifests/crashloop/
```

Scenarios sync into the `ora-test` namespace. `configmap-demo` starts healthy —
break it on demand:

```bash
kubectl delete configmap demo-app-config -n ora-test   # → demo-app crashloops, alert fires
```

Tear them down:

```bash
kubectl delete -f demo_deploy/argocd-apps/ora-demo.yaml
```

---

## Manual setup (step by step)

### 1. Start minikube

```bash
minikube start --cpus 4 --memory 8192 --driver docker
```

### 2. Install ArgoCD

```bash
kubectl create namespace argocd
kubectl apply -n argocd -f https://raw.githubusercontent.com/argoproj/argo-cd/stable/manifests/install.yaml
kubectl rollout status deployment/argocd-server -n argocd --timeout=180s

# Get initial admin password
kubectl -n argocd get secret argocd-initial-admin-secret \
  -o jsonpath="{.data.password}" | base64 -d

# Port-forward (use 44380 — Ora runs on 8023)
kubectl port-forward svc/argocd-server -n argocd 44380:443 &

# Log in
argocd login localhost:44380 --username admin --password <password> --insecure
```

### 3. Generate ArgoCD API token (for recent_deploys tool)

```bash
# Enable apiKey on the admin account
kubectl patch configmap argocd-cm -n argocd \
  --patch '{"data":{"accounts.admin":"apiKey,login"}}'
sleep 5
argocd account generate-token --account admin
# paste result into .env as ORA_ARGOCD_TOKEN
```

### 4. Add repo credentials (private repo only)

```bash
argocd repo add https://github.com/zuberOne/ora.git \
  --username zuberOne --password <GITHUB_PAT>
```

### 4b. Install Crossplane (required for the remediation demo)

`setup.sh` does this automatically, but if you're setting up manually:

```bash
# Install Crossplane via Helm
helm repo add crossplane-stable https://charts.crossplane.io/stable
helm install crossplane crossplane-stable/crossplane \
  --namespace crossplane-system --create-namespace \
  --wait

# Install the function and provider
kubectl apply -f demo_deploy/crossplane/function-patch-and-transform.yaml
kubectl apply -f demo_deploy/crossplane/provider-kubernetes.yaml

# Wait for both to become healthy (~2 min)
kubectl wait --for=condition=Healthy function/function-patch-and-transform --timeout=180s
kubectl wait --for=condition=Healthy provider/provider-kubernetes --timeout=180s

# Apply the ProviderConfig, XRD, and Composition
kubectl apply -f demo_deploy/crossplane/providerconfig-kubernetes.yaml
kubectl apply -f demo_deploy/crossplane/xrd-sandbox.yaml
kubectl apply -f demo_deploy/crossplane/composition-sandbox.yaml
```

> **Note:** the function and provider must be healthy *before* the ProviderConfig,
> XRD, and Composition are applied — otherwise sandbox claims will fail to reconcile
> with `cannot find an active FunctionRevision`.

### 5. Deploy the stack

```bash
# Monitoring: Prometheus + Alertmanager + Loki + Promtail
kubectl apply -f demo_deploy/argocd-apps/monitoring.yaml

# NodePort services for local access
kubectl apply -f demo_deploy/kubernetes/prometheus-nodeport.yaml
kubectl apply -f demo_deploy/kubernetes/loki-nodeport.yaml

# Demo scenarios (optional — deploy when you want alerts to fire; see "Deploy demo scenarios")
kubectl apply -f demo_deploy/argocd-apps/ora-demo.yaml

# Watch sync progress
kubectl get applications -n argocd -w
```

### 6. Configure and run Ora

```bash
cp .env.example .env
# Edit .env — set ORA_ANTHROPIC_API_KEY at minimum
python -m venv .venv && source .venv/bin/activate
pip install -e .
python -m ora.server
```

---

## Notes

- `repeat_interval: 1h` means Alertmanager won't re-fire the same alert within
  an hour. Use `test_run.py` for reliable demo runs.
- `ORA_KUBECTL_CONTEXT` defaults to `minikube` — change if your context name differs.
- Remediation is disabled by default (`ORA_REMEDIATION_ENABLED=false`); Ora is
  read-only unless explicitly enabled.
