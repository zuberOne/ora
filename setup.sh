#!/usr/bin/env bash
# Ora full-stack setup — runs after `minikube start`
# Usage:
#   ./setup.sh                   # basic setup
#   GH_PAT=ghp_... ./setup.sh    # also add private GitHub repo to ArgoCD
set -euo pipefail

RED='\033[0;31m'; GREEN='\033[0;32m'; YELLOW='\033[1;33m'; CYAN='\033[0;36m'; NC='\033[0m'
info()    { echo -e "${CYAN}▶ $*${NC}"; }
ok()      { echo -e "${GREEN}✓ $*${NC}"; }
warn()    { echo -e "${YELLOW}⚠ $*${NC}"; }
die()     { echo -e "${RED}✗ $*${NC}"; exit 1; }

ARGOCD_NS=argocd
ARGOCD_PORT=44380                   # local port for ArgoCD port-forward
ARGOCD_INSTALL_URL=https://raw.githubusercontent.com/argoproj/argo-cd/stable/manifests/install.yaml
MINIKUBE_IP=$(minikube ip 2>/dev/null || echo "192.168.49.2")
PF_PID=""

cleanup() { [[ -n "$PF_PID" ]] && kill "$PF_PID" 2>/dev/null || true; }
trap cleanup EXIT

set_env_if_missing() {
  local key="$1" val="$2"
  if grep -q "^${key}=" .env 2>/dev/null; then
    warn "$key already set in .env — skipping"
  else
    echo "${key}=${val}" >> .env
    ok "set $key"
  fi
}

# ── 0. Preflight ───────────────────────────────────────────────────────────────
info "Checking prerequisites"
for cmd in minikube kubectl argocd python3; do
  command -v "$cmd" &>/dev/null || die "required command not found: $cmd"
done
minikube status | grep -q "Running" || die "minikube is not running — run: minikube start --cpus 4 --memory 8192"
ok "minikube running at $MINIKUBE_IP"

# ── 1. ArgoCD ──────────────────────────────────────────────────────────────────
info "Installing ArgoCD"
kubectl get namespace "$ARGOCD_NS" &>/dev/null || kubectl create namespace "$ARGOCD_NS"
kubectl apply -n "$ARGOCD_NS" -f "$ARGOCD_INSTALL_URL" --server-side 2>&1 | tail -3
info "Waiting for ArgoCD server to be ready (up to 10 min)"
kubectl rollout status deployment/argocd-server -n "$ARGOCD_NS" --timeout=600s
ok "ArgoCD ready"

# ── 2. ArgoCD login ────────────────────────────────────────────────────────────
info "Port-forwarding ArgoCD on localhost:${ARGOCD_PORT}"
kubectl port-forward svc/argocd-server -n "$ARGOCD_NS" "${ARGOCD_PORT}:443" &>/dev/null &
PF_PID=$!
sleep 4   # give port-forward a moment to establish

ARGOCD_PASS=$(kubectl -n "$ARGOCD_NS" get secret argocd-initial-admin-secret \
  -o jsonpath="{.data.password}" 2>/dev/null | base64 -d || echo "")

if [[ -z "$ARGOCD_PASS" ]]; then
  warn "argocd-initial-admin-secret not found — password may have been changed"
  read -rsp "Enter ArgoCD admin password: " ARGOCD_PASS; echo
fi

argocd login "localhost:${ARGOCD_PORT}" \
  --username admin --password "$ARGOCD_PASS" --insecure --grpc-web
ok "logged in to ArgoCD"

# ── 3. ArgoCD API token for Ora ────────────────────────────────────────────────
info "Generating ArgoCD API token"
# Enable apiKey capability on admin account (idempotent)
kubectl patch configmap argocd-cm -n "$ARGOCD_NS" \
  --patch '{"data":{"accounts.admin":"apiKey,login"}}' &>/dev/null || true
sleep 3   # wait for config reload

ARGOCD_TOKEN=$(argocd account generate-token --account admin 2>/dev/null || echo "")
if [[ -z "$ARGOCD_TOKEN" ]]; then
  warn "Could not auto-generate ArgoCD token — you can add it manually:"
  warn "  argocd account generate-token --account admin"
else
  ok "ArgoCD token generated"
fi

# ── 4. Repo credentials for ArgoCD — only needed for a PRIVATE fork ───────────
# The upstream repo is public, so ArgoCD syncs it with no credentials. Provide a
# token (GH_PAT > GH_TOKEN > GITHUB_TOKEN > ORA_GITHUB_TOKEN in .env) only if you
# forked into a private repo. Override the URL/user with ORA_REPO_URL / ORA_REPO_USER.
_GH_TOKEN="${GH_PAT:-${GH_TOKEN:-${GITHUB_TOKEN:-}}}"
if [[ -z "$_GH_TOKEN" ]] && [[ -f .env ]]; then
  _GH_TOKEN=$(grep '^ORA_GITHUB_TOKEN=' .env | cut -d= -f2-)
fi

if [[ -n "$_GH_TOKEN" ]]; then
  info "Adding GitHub repo credentials to ArgoCD (private-fork mode)"
  argocd repo add "${ORA_REPO_URL:-https://github.com/zuberOne/ora.git}" \
    --username "${ORA_REPO_USER:-zuberOne}" --password "$_GH_TOKEN" --grpc-web 2>/dev/null \
    || warn "repo add failed (may already exist)"
  ok "GitHub repo added"
else
  ok "Public repo — no ArgoCD credential needed"
fi

# ── 5. Deploy monitoring stack ────────────────────────────────────────────────
info "Applying monitoring app-of-apps (Prometheus + Alertmanager + Loki + Promtail)"
kubectl apply -f demo_deploy/argocd-apps/monitoring.yaml

info "Waiting for monitoring namespace (ArgoCD creates it on first sync)"
for _ in $(seq 1 30); do
  kubectl get namespace monitoring &>/dev/null && break
  echo -n "."; sleep 10
done
kubectl get namespace monitoring &>/dev/null || die "monitoring namespace never appeared — check ArgoCD sync"
echo " ✓"

kubectl apply -f demo_deploy/kubernetes/prometheus-nodeport.yaml
kubectl apply -f demo_deploy/kubernetes/loki-nodeport.yaml

# ── 6. Demo scenarios — NOT auto-deployed (deploy them yourself) ──────────────
# The broken-workload scenarios are intentionally left out so you control which
# alerts fire and when. Deploy them by hand — see INSTALL.md → "Deploy demo
# scenarios". All at once: kubectl apply -f demo_deploy/argocd-apps/ora-demo.yaml
info "Demo scenarios — deploy them yourself (see INSTALL.md)"

# ── 6b. Crossplane + sandbox XRD (only needed for the remediation demo) ───────
# The ArgoCD apps manage Crossplane declaratively, but we also apply the function
# and provider directly so they are healthy before the XRD/Composition are installed.
# Ordering matters: function + provider must be Healthy before ProviderConfig/XRD/Composition.
info "Installing Crossplane function + provider (optional — for remediation demo)"
kubectl apply -f demo_deploy/argocd-apps/crossplane.yaml           || warn "crossplane ArgoCD app apply failed"
info "Waiting for Crossplane CRDs (up to 5 min)"
_crossplane_ready=false
for _ in $(seq 1 30); do
  kubectl get crd compositeresourcedefinitions.apiextensions.crossplane.io &>/dev/null && { _crossplane_ready=true; break; }
  echo -n "."; sleep 10
done
if [[ "$_crossplane_ready" == "true" ]]; then
  echo " ✓"
  info "Installing function-patch-and-transform and provider-kubernetes"
  kubectl apply -f demo_deploy/crossplane/function-patch-and-transform.yaml || warn "function apply failed"
  kubectl apply -f demo_deploy/crossplane/provider-kubernetes.yaml          || warn "provider apply failed"
  info "Waiting for function + provider to become healthy (up to 3 min)"
  kubectl wait --for=condition=Healthy function/function-patch-and-transform --timeout=180s 2>/dev/null \
    || warn "function-patch-and-transform not healthy — sandbox may fail"
  kubectl wait --for=condition=Healthy provider/provider-kubernetes --timeout=180s 2>/dev/null \
    || warn "provider-kubernetes not healthy — sandbox may fail"
  info "Applying ProviderConfig, XRD, and Composition"
  kubectl apply -f demo_deploy/crossplane/providerconfig-kubernetes.yaml    || warn "ProviderConfig apply failed"
  kubectl apply -f demo_deploy/crossplane/xrd-sandbox.yaml                  || warn "XRD apply failed"
  kubectl apply -f demo_deploy/crossplane/composition-sandbox.yaml          || warn "Composition apply failed"
  kubectl apply -f demo_deploy/argocd-apps/crossplane-providers.yaml        || warn "crossplane-providers ArgoCD app apply failed"
  ok "Crossplane sandbox XRD installed"
else
  warn "Crossplane not ready — skipping (apply demo_deploy/crossplane/ manually later; see INSTALL.md §4b)"
fi

# ── 7. Apply RBAC for Ora ─────────────────────────────────────────────────────
if [[ -f demo_deploy/kubernetes/rbac.yaml ]]; then
  info "Applying Ora RBAC"
  kubectl apply -f demo_deploy/kubernetes/rbac.yaml || warn "RBAC apply failed — Ora runs on host so this is non-fatal for local dev"
fi

# ── 8. Wait for apps to sync ──────────────────────────────────────────────────
info "Waiting for ArgoCD apps to sync (up to 5 min)"
for app in monitoring-stack; do
  echo -n "  waiting for $app"
  for _ in $(seq 1 30); do
    status=$(argocd app get "$app" --grpc-web 2>/dev/null | grep "Sync Status:" | awk '{print $3}' || echo "Unknown")
    if [[ "$status" == "Synced" ]]; then echo " ✓"; break; fi
    echo -n "."; sleep 10
  done
done
ok "apps synced"

# ── 9. .env setup ─────────────────────────────────────────────────────────────
info "Configuring .env"
[[ -f .env ]] || cp .env.example .env

set_env_if_missing "ORA_PROMETHEUS_URL" "http://${MINIKUBE_IP}:30090"
set_env_if_missing "ORA_LOKI_URL"       "http://${MINIKUBE_IP}:30300"
set_env_if_missing "ORA_ARGOCD_URL"     "https://localhost:${ARGOCD_PORT}"
[[ -n "$ARGOCD_TOKEN" ]] && set_env_if_missing "ORA_ARGOCD_TOKEN" "$ARGOCD_TOKEN"
set_env_if_missing "ORA_KUBECTL_CONTEXT" "minikube"

# ── 10. Python venv ───────────────────────────────────────────────────────────
info "Setting up Python virtualenv"
if [[ ! -d .venv ]]; then
  python3 -m venv .venv
  .venv/bin/python -m pip install -e . -q
  ok "virtualenv created and dependencies installed"
else
  ok "virtualenv already exists"
fi

# ── Summary ───────────────────────────────────────────────────────────────────
echo
echo -e "${GREEN}━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━${NC}"
echo -e "${GREEN}  Ora stack ready${NC}"
echo -e "${GREEN}━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━${NC}"
echo
echo "  Prometheus   http://${MINIKUBE_IP}:30090"
echo "  Loki         http://${MINIKUBE_IP}:30300"
echo "  ArgoCD UI    https://localhost:${ARGOCD_PORT}  (admin / see .env or argocd-initial-admin-secret)"
echo
echo -e "${YELLOW}Still required in .env:${NC}"
echo "  ORA_ANTHROPIC_API_KEY  — get from console.anthropic.com"
echo
echo -e "${YELLOW}Optional in .env:${NC}"
echo "  ORA_GITHUB_TOKEN       — fine-grained PAT, Contents: read-only"
echo "  ORA_SLACK_WEBHOOK_URL  — for Slack notifications"
echo
echo "Start Ora:"
echo "  source .venv/bin/activate"
echo "  python -m ora.server"
echo
echo -e "${YELLOW}Deploy demo scenarios yourself (not auto-deployed):${NC}"
echo "  kubectl apply -f demo_deploy/argocd-apps/ora-demo.yaml          # all scenarios"
echo "  kubectl apply -f demo_deploy/scenarios/apps/crashloop.yaml      # just one"
echo "  # see INSTALL.md → 'Deploy demo scenarios'"
echo
echo "Run a test:"
echo "  python scripts/test_run.py --crashloop"
echo "  open http://localhost:8023/reports"
