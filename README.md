# Ora

Autonomous on-call triage agent. Receives Alertmanager webhooks, investigates alerts using Claude, and produces structured triage reports.

Built to automate the first 5 minutes of on-call investigation — confirm the alert is real, check for recent changes, correlate logs, and produce a structured report before a human even picks up their phone.

---

## How it works

```
Alertmanager  →  POST /webhook  →  agent loop  →  submit_report  →  /reports UI
```

1. Alertmanager fires an alert matching `severity=page` and delivers it to Ora's webhook
2. The agent reads the relevant runbook (if one exists), then queries Prometheus to confirm the alert, checks recent deploys/commits, and fetches pod logs
3. After at most 8 tool calls, the agent calls `submit_report` with a structured triage report
4. The report is persisted as JSON and rendered in the dark-theme web UI at `http://localhost:8023/reports`

---

## Stack

- **FastAPI** — webhook server, report UI
- **Anthropic SDK** — Claude claude-opus-4-8 with adaptive thinking and prompt caching
- **pydantic-settings** — config with `ORA_` env prefix and `.env` support
- **Tool registry pattern** — `TOOL_HANDLERS` dict populated by importing tool modules; the agent loop is decoupled from individual tool implementations
- **Kubernetes** — kubectl access for pod inspection, logs, events
- **Prometheus / VictoriaMetrics** — PromQL for metric confirmation
- **Loki** — LogQL for log correlation
- **ArgoCD** — deploy history via ArgoCD API
- **Runbooks** — markdown files in `runbooks/` searched by the `read_runbook` tool

---

## Repo layout

```
ora/
  agent.py        # Claude agent loop + save_report + cost tracking
  config.py       # pydantic-settings, ORA_ prefix
  server.py       # FastAPI: /healthz, /webhook, /reports
  alertmanager.py # Alertmanager v4 webhook payload schema
  slack.py        # Slack notification (stub)
  tools/
    registry.py   # TOOLS list (10 tools) + TOOL_HANDLERS dict
    kubernetes.py # kubectl_get, kubectl_describe, kubectl_logs
    metrics.py    # query_prometheus
    logs.py       # query_loki
    git.py        # recent_commits, recent_deploys
    runbooks.py   # read_runbook
    infra.py      # read_repo_file (k8s infra repo)
demo_deploy/
  argocd-apps/
    monitoring.yaml   # kube-prometheus-stack ArgoCD Application
    ora-demo.yaml     # Root app-of-apps for demo scenarios
  scenarios/
    apps/             # Child ArgoCD Applications (one per scenario)
    manifests/
      broken-worker/  # ErrImagePull scenario + PrometheusRule
      crashloop/      # CrashLoopBackOff scenario + PrometheusRule
      cascade/        # DB-down → app-crash cascade + PrometheusRules
scripts/
  test_run.py     # Run Ora locally against a fake or real alert payload
  break.py        # Trigger scenarios by scaling deployments to 0
  fix.py          # Restore scenarios to healthy state
  cleanup.py      # Delete scenario workloads from cluster
runbooks/         # Markdown runbooks (k8s/, infra/, apps/ subdirs)
reports/          # Generated JSON triage reports (gitignored)
```

---

## Tools

| Tool | What it does |
|---|---|
| `query_prometheus` | PromQL query to confirm alert conditions |
| `query_loki` | LogQL search for error logs |
| `kubectl_get` | List k8s resources (pods, deployments, nodes) |
| `kubectl_describe` | Full describe + events for one resource |
| `kubectl_logs` | Last N lines from a pod |
| `recent_commits` | Git commits to a repo within a time window |
| `recent_deploys` | ArgoCD sync events for an app |
| `read_runbook` | Fetch a runbook from `runbooks/` by name |
| `read_repo_file` | Read a file from the k8s infra repo |
| `submit_report` | Submit the final triage report (ends the investigation) |

---

## Quick start

**Requirements**: Python 3.11+, minikube (for local dev), kubectl

```bash
git clone https://github.com/zuberOne/ora.git
cd ora
python -m venv .venv && source .venv/bin/activate
pip install -e .

cp .env.example .env
# Edit .env — at minimum set ORA_ANTHROPIC_API_KEY

python -m ora.server
```

Server runs at `http://localhost:8023`. Reports UI at `http://localhost:8023/reports`.

**Test without a live cluster:**
```bash
python scripts/test_run.py --fake
```

**Test with minikube (real alerts):**
```bash
python scripts/test_run.py --crashloop   # inject a crashloop alert payload
python scripts/test_run.py --cascade     # inject a cascade failure payload
```

---

## Environment variables

| Variable | Default | Description |
|---|---|---|
| `ORA_ANTHROPIC_API_KEY` | *(required)* | Anthropic API key |
| `ORA_PROMETHEUS_URL` | `http://victoriametrics:8428` | Prometheus/VictoriaMetrics base URL |
| `ORA_LOKI_URL` | `http://loki:3100` | Loki base URL |
| `ORA_RUNBOOKS_DIR` | `runbooks/` (repo root) | Path to runbooks directory |
| `ORA_INFRA_REPO_DIR` | *(empty)* | Path to k8s infra repo for `read_repo_file` |
| `ORA_REPORTS_DIR` | `reports/` (repo root) | Where to persist JSON reports |
| `ORA_MAX_TOOL_ITERATIONS` | `8` | Max tool calls per investigation |
| `ORA_MODEL` | `claude-opus-4-8` | Claude model to use |
| `ORA_SLACK_WEBHOOK_URL` | *(empty)* | Slack incoming webhook (optional) |

---

## Demo setup (minikube + ArgoCD)

The `demo_deploy/` directory contains an ArgoCD app-of-apps that manages three broken workload scenarios declaratively. Once applied, ArgoCD keeps the broken workloads synced — which means alerts keep firing and Ora keeps investigating.

**Apply the root app:**
```bash
# Add repo credentials to ArgoCD first (private repo)
argocd repo add https://github.com/zuberOne/ora.git \
  --username zuberOne --password <GITHUB_PAT>

kubectl apply -f demo_deploy/argocd-apps/ora-demo.yaml
```

ArgoCD will sync three child Applications into the `ora-test` namespace:
- `ora-demo-broken-worker` — pod with invalid image, fires `BrokenWorkerDown`
- `ora-demo-crashloop` — busybox exits 1 on startup, fires `CrashWorkerCrashLooping`
- `ora-demo-cascade` — fake-postgres fails → fake-app loses connection, fires two alerts

**Full pipeline:**
```
ArgoCD syncs broken workloads
  → Prometheus fires PrometheusRule alerts
    → Alertmanager delivers to http://host.minikube.internal:8023/webhook
      → Ora investigates
        → Report appears at http://localhost:8023/reports
```

---

## Adding a tool

1. Create a handler function in `ora/tools/your_module.py`
2. Register it: `from ora.tools.registry import TOOL_HANDLERS; TOOL_HANDLERS["your_tool"] = your_handler`
3. Add the tool schema to `TOOLS` in `ora/tools/registry.py`
4. Import your module in `ora/tools/__init__.py`

The agent loop in `agent.py` requires no changes.

---

## Production notes

- Log access is intentionally restricted by Kubernetes RBAC — the Ora ServiceAccount only has `get`/`list`/`watch` on pods and logs in allowed namespaces
- Reports contain verbatim log excerpts (3-10 lines max) — Ora's system prompt instructs the agent to copy only the lines that explain the failure, not dump full logs
- The `reports/` directory is gitignored; in production, mount a persistent volume or ship reports to object storage
- `repeat_interval` in Alertmanager config controls how often Ora re-investigates the same firing alert — set to `1h`+ in production to avoid duplicate reports
