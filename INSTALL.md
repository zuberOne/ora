# Ora — Local Setup Guide

## Prerequisites

- [minikube](https://minikube.sigs.k8s.io/) v1.32+
- `kubectl`
- [ArgoCD CLI](https://argo-cd.readthedocs.io/en/stable/cli_installation/) (`argocd`)
- Python 3.11+
- Anthropic API key with access to Claude Opus 4

---

## 1. Start minikube

```bash
minikube start --cpus 4 --memory 8192 --driver docker
```

---

## 2. Install ArgoCD

```bash
kubectl create namespace argocd
kubectl apply -n argocd -f https://raw.githubusercontent.com/argoproj/argo-cd/stable/manifests/install.yaml
kubectl wait --for=condition=available deployment/argocd-server -n argocd --timeout=120s

# Get the initial admin password
kubectl -n argocd get secret argocd-initial-admin-secret -o jsonpath="{.data.password}" | base64 -d

# Port-forward the ArgoCD UI
kubectl port-forward svc/argocd-server -n argocd 8080:443 &

# Log in
argocd login localhost:8080 --username admin --password <password> --insecure
```

---

## 3. Add the repo to ArgoCD (private repo only)

Skip this step if the repository is public.

```bash
argocd repo add https://github.com/zuberOne/ora.git \
  --username zuberOne --password <GITHUB_PAT>
```

---

## 4. Deploy the stack

ArgoCD manages all workloads from here. Apply the Applications and watch them sync.

```bash
# Monitoring stack: Prometheus, Alertmanager, Loki, Promtail
kubectl apply -f demo_deploy/argocd-apps/monitoring.yaml

# NodePort services for local access
kubectl apply -f demo_deploy/kubernetes/prometheus-nodeport.yaml
kubectl apply -f demo_deploy/kubernetes/loki-nodeport.yaml

# Demo scenarios: broken workloads that trigger alerts
kubectl apply -f demo_deploy/argocd-apps/ora-demo.yaml

# Watch sync progress
kubectl get applications -n argocd -w
```

**Access URLs (after sync):**

| Service | URL |
|---|---|
| Prometheus | `http://$(minikube ip):30090` |
| Loki | `http://$(minikube ip):30300` |

---

## 5. Configure and run Ora

```bash
cp .env.example .env
# Edit .env — set ORA_ANTHROPIC_API_KEY at minimum

python -m venv .venv && source .venv/bin/activate
pip install -e .
python -m ora.server
```

The agent webhook listens on `http://localhost:8000`. The report UI is at `http://localhost:8000/reports`.

---

## 6. Trigger a demo investigation

```bash
# Simulate a CrashLoopBackOff alert without waiting for Alertmanager
python scripts/test_run.py --crashloop
```

Open `http://localhost:8000/reports` to see the investigation report.

---

## Notes

- `repeat_interval: 1h` in the monitoring configuration means Alertmanager will not re-fire the same alert within an hour. Use `test_run.py` for reliable demo runs instead of waiting for live alerts.
- Set `ORA_KUBECTL_CONTEXT` in `.env` if your kubeconfig context is not named `minikube`.
- Remediation actions are disabled by default (`ORA_REMEDIATION_ENABLED=false`). Ora operates read-only unless explicitly enabled.
