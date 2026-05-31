#!/usr/bin/env bash
# Break the demo-app scenario by deleting its ConfigMap.
# demo-app pods will crashloop within seconds; DemoAppDown alert fires in ~30s.
set -euo pipefail

NS=ora-test
CM=demo-app-config

echo "Deleting ConfigMap $CM from namespace $NS..."
kubectl --context minikube delete configmap "$CM" -n "$NS"

echo ""
echo "Done. demo-app pods will start crash-looping now."
echo "Watch:  kubectl get pods -n $NS -w"
echo "Alert fires in ~30s → Alertmanager → Ora webhook → http://localhost:8023/reports"
echo ""
echo "To fix:  ./scripts/demo_fix.sh"
