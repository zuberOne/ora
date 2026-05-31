# Changelog

All notable changes to Ora are documented here.

---

## [unreleased]

### Remediation Phase 1
- Added `ora/remediation.py`: `RemediationPlan` dataclass and a planner agent loop that derives a ranked list of candidate actions from investigation context
- Added `/remediations` UI page listing pending plans with approve/reject controls
- Added `POST /remediations/{id}/approve` and `POST /remediations/{id}/reject` endpoints
- Remediation execution is gated behind `ORA_REMEDIATION_ENABLED` (default `false`); Ora remains read-only unless explicitly enabled

### Crossplane read-only tools
- Added `list_xrds`: lists Crossplane Composite Resource Definitions in the cluster
- Added `get_claim`: fetches a specific Crossplane claim resource and its status conditions

### Monitoring app-of-apps
- Introduced `demo_deploy/argocd-apps/monitoring.yaml`: single ArgoCD Application that deploys `kube-prometheus-stack` (Prometheus + Alertmanager + Grafana) and `loki-stack` (Loki + Promtail) via ArgoCD-managed Helm releases
- All monitoring infrastructure is now declarative and version-controlled

### Loki NodePort
- Added `demo_deploy/kubernetes/loki-nodeport.yaml`: exposes Loki at port `30300` on the minikube node for local `query_loki` calls without port-forwarding

---

## [0.2.0] — 2026-05-31

### New tools
- `query_loki`: queries Loki via its HTTP API (`/loki/api/v1/query_range`); supports label selectors and time ranges
- `recent_commits`: fetches commit history from the GitHub REST API for a given repo and branch
- `recent_deploys`: fetches deployment history from the ArgoCD application history API

### Configuration
- `ORA_KUBECTL_CONTEXT`: replaces the previous hardcoded `minikube` context name; defaults to the active kubeconfig context

### Deduplication
- Alert fingerprint cache prevents the agent from re-investigating the same alert within a configurable window
- `ORA_DEDUP_WINDOW_MINUTES` controls the window length (default: `60`)

### Human feedback
- Added `POST /reports/{id}/feedback` endpoint accepting a `verdict` field (`useful` / `not_useful` / `wrong`)
- Verdict is displayed as a badge in the report list UI

### Observability
- Per-tool wall-clock timing recorded in `meta.tool_trace` on every report
- Report UI renders tool trace as a collapsible table showing tool name, duration, and call order

### SSV validator tools
- `get_validator_performance`: queries validator effectiveness metrics from the SSV network API
- `get_ssv_cluster_status`: returns cluster operator set and balance for a given cluster ID
- `check_operator_health`: checks liveness and version for one or more SSV operators

---

## [0.1.0] — initial release

### Core agent
- FastAPI webhook server receiving Alertmanager v4 `POST /webhook` payloads
- Claude Opus 4 agent loop with adaptive extended thinking; maximum 8 tool calls per investigation
- Prompt caching applied to the system prompt and tool definitions to reduce latency and cost on repeated calls
- Cost tracking: input, output, and cache tokens recorded per run; USD cost computed and stored on each report

### Tools (10 total)
`query_prometheus`, `query_loki`, `kubectl_get`, `kubectl_describe`, `kubectl_logs`, `recent_commits`, `recent_deploys`, `read_runbook`, `read_repo_file`, `submit_report`

### UI and notifications
- Dark-theme web UI at `/reports` listing all investigation reports with expandable tool call traces
- Slack notification posted when an investigation completes, linking to the report

### Demo environment
- ArgoCD app-of-apps pattern: a single root Application in `demo_deploy/argocd-apps/` that manages all child Applications
- Three demo scenarios deployed as broken workloads: `BrokenWorkerDown` (pod never becomes ready), `CrashWorkerCrashLooping` (container in CrashLoopBackOff), and a cascade failure scenario that triggers dependent alerts
- `scripts/test_run.py` for local testing without a live Alertmanager; supports `--crashloop`, `--oomkilled`, and `--pending` flags to simulate specific alert payloads
