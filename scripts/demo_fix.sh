#!/usr/bin/env bash
# Restore the demo-app ConfigMap and recover the scenario.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
REPO_ROOT="$(dirname "$SCRIPT_DIR")"
CM_FILE="$REPO_ROOT/demo_deploy/scenarios/manifests/configmap-demo/configmap.yaml"

echo "Restoring ConfigMap from $CM_FILE..."
kubectl --context minikube apply -f "$CM_FILE"

echo ""
echo "ConfigMap restored. Pods will recover within ~30s."
echo "Watch:  kubectl get pods -n ora-test -w"
