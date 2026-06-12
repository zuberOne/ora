#!/usr/bin/env bash
# Mint a standalone kubeconfig for the read-only `ora` ServiceAccount from the
# long-lived token Secret (deploy/rbac/ora-token.yaml). Run with admin
# credentials against the target cluster:
#
#   ./deploy/rbac/mint-kubeconfig.sh > ora-kubeconfig
#
# Copy `ora-kubeconfig` to the VM running the Ora container and mount it
# read-only at /home/ora/.kube/config (see docker-compose.yml), then set
# ORA_KUBECTL_CONTEXT=ora in .env.
#
# The API server address is taken from the current admin kubeconfig; override
# with ORA_API_SERVER=https://... when that address isn't reachable from the
# Ora VM (e.g. an internal load-balancer IP).
#
# The output contains a long-lived bearer token — never commit it.
set -euo pipefail

NS=ora-system
SECRET=ora-token

SERVER="${ORA_API_SERVER:-$(kubectl config view --minify -o jsonpath='{.clusters[0].cluster.server}')}"
TOKEN="$(kubectl -n "$NS" get secret "$SECRET" -o jsonpath='{.data.token}' | base64 -d)"
CA="$(kubectl -n "$NS" get secret "$SECRET" -o jsonpath='{.data.ca\.crt}')"

if [ -z "$TOKEN" ]; then
  echo "error: token not populated yet — kubectl apply -f deploy/rbac/ora-token.yaml and retry" >&2
  exit 1
fi

cat <<EOF
apiVersion: v1
kind: Config
clusters:
- name: ora
  cluster:
    server: ${SERVER}
    certificate-authority-data: ${CA}
users:
- name: ora
  user:
    token: ${TOKEN}
contexts:
- name: ora
  context:
    cluster: ora
    user: ora
current-context: ora
EOF
