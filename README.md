# Ora

Autonomous on-call agent. It receives Alertmanager webhooks, investigates the
alert with Claude using read-only tools, and produces a structured triage
report. With remediation enabled, it can also draft a fix, **prove it in a
disposable TTL'd sandbox namespace**, and open a **GitOps pull-request artifact**
for a human to merge.

Built to automate the first five minutes of on-call — confirm the alert is
real, check for recent changes, correlate logs, and hand the engineer a
structured report (and optionally a verified fix) before they've finished
reading the page.

> **Status**: shadow-mode (read-only triage) production rollout in progress;
> the gated remediation pipeline is validated end-to-end on minikube.
> See [`examples/`](examples/) for real output from a full
> alert → sandbox-verified fix → GitOps PR run.

---

## How it works

```mermaid
flowchart TD
    AM[Alertmanager webhook] --> CL["classifier (Haiku)<br/>severity + route"]
    CL --> TR["triage agent (Sonnet)<br/>bounded read-only tool loop"]
    TR -- low confidence --> ESC["escalation (Opus)"]
    TR --> REP["triage report<br/>/reports UI + Slack"]
    ESC --> REP

    REP -- "remediation enabled,<br/>high confidence" --> PL["planner (Sonnet)<br/>drafts minimal fix"]
    PL --> GATE{{"HUMAN APPROVAL<br/>+ namespace allowlist<br/>+ shadow-mode hard stop"}}
    GATE --> SB["TTL'd sandbox namespace<br/>(quota-capped, RBAC-isolated)"]
    SB --> RED["seed failing workload<br/>assert BROKEN (red gate)"]
    RED --> FIX[apply fix]
    FIX --> GREEN["verifier (Haiku)<br/>assert HEALTHY (green gate)"]
    GREEN --> DEC["decision (Sonnet)<br/>promote / rollback / escalate"]
    DEC -- promote --> PR["GitOps PR artifact<br/>diff + evidence + rationale"]

    style GATE fill:#fff3cd,stroke:#856404
    style PR fill:#d4edda,stroke:#155724
```

Every byte sent to the Anthropic API first passes a **redaction boundary**:
log bodies are allowlisted per workload (default: only postgres/rabbitmq) and
a secret scrubber runs on all tool output, alert payloads, and prompts.

### Triage — always on, read-only

1. Alertmanager fires an alert and delivers it to Ora's webhook.
2. The agent reads the relevant runbook, confirms the alert with Prometheus,
   checks recent deploys/commits, and pulls pod logs and events — a **bounded
   loop of at most 8 tool calls**.
3. It calls `submit_report` with a structured report: probable cause, evidence
   (each claim cited to its source tool), suggested actions, and the key log
   lines that explain the failure.
4. The report is persisted as JSON and rendered at `http://localhost:8023/reports`.

### Remediation — opt-in (`ORA_REMEDIATION_ENABLED=true`)

1. A planner drafts a **minimal** fix (e.g. restore a missing ConfigMap) as a
   `RemediationPlan`, surfaced in the `/remediations` UI for **human approval**.
2. On approval, Ora provisions an isolated sandbox namespace directly (native
   `Namespace` + `ResourceQuota` + `LimitRange`, labeled `ora.dev/sandbox=true`
   with a TTL annotation — Ora's own GC reaps expired ones), seeds the failing
   workload, and **asserts it is actually broken first** — the *red* gate, so a
   no-op fix can't pass.
3. It applies the fix; a **Haiku verifier** confirms the sandbox is healthy (the
   *green* gate); a **Sonnet decision agent** (forced tool-use) returns
   `promote` / `rollback` / `escalate`.
4. On `promote`, instead of touching production, Ora opens a **local GitOps PR
   artifact**: the fix YAML plus a PR-body markdown (unified diff + sandbox
   evidence + decision rationale) under `reports/gitops/`. A human reviews and
   merges; ArgoCD then syncs it.

A namespace **allowlist** (`ORA_REMEDIABLE_NAMESPACES`) bounds the blast radius —
anything outside it is refused before a sandbox is even created.

> **Why GitOps, not `kubectl apply`?** The agent's authority is bounded by what a
> human will merge, the change is reversible by `git revert`, and the PR body is
> the audit trail. The sandbox proves the fix red→green before it touches the repo.

---

## Production-safety architecture

Ora is designed to be trustable with production credentials. Five mechanisms,
each independent of the others:

1. **Phased rollout posture.** `ORA_SHADOW_MODE=true` (default) is a hard stop
   enforced *inside* the pipeline — triage and notify only, every cluster write
   refused regardless of approvals or flags. Production graduates shadow →
   gated only deliberately.

2. **Redaction egress boundary** ([`ora/redaction.py`](ora/redaction.py)).
   Log bodies leave the cluster only for allowlisted workloads
   (`ORA_LOG_ALLOWLIST`, token-delimited matching); everything else is reduced
   to line/level counts. A secret scrubber (tokens, connection strings, JWTs,
   PEM keys, cloud creds) runs unconditionally on **every** API egress — all
   five model loops, alert payloads, and reports written to disk.

3. **RBAC as the hard wall** ([`deploy/rbac/`](deploy/rbac/README.md)). Python
   flags are convenience; the cluster enforces the boundary. The `ora`
   ServiceAccount is read-only (secrets excluded entirely). Write verbs exist
   only inside live sandbox namespaces via a per-sandbox RoleBinding that
   `create_sandbox` provisions and GC deletes — with Kubernetes' `bind`
   anti-escalation scoped by `resourceNames` so Ora can grant itself exactly
   that one role and nothing more. Ora can *never* write to a production
   namespace, even if every application-level gate failed.

4. **Defense-in-depth execution gates.** In order, before any cluster write:
   shadow-mode hard stop → `remediation_enabled` → **explicit human approval
   per plan** → namespace allowlist. Each returns a distinct terminal action
   for auditability.

5. **External vantage.** Ora ships as a Docker image (non-root) that runs
   *outside* the cluster — when the cluster dies, Ora survives to notice: an
   edge-triggered watchdog emits a synthetic `ClusterAPIUnreachable` alert.
   The API surface is bearer-token-authed (`ORA_API_TOKEN`) with a loud
   startup warning when unset.

---

## Stack

- **FastAPI** — webhook receiver + reports/remediations web UI (port `8023`)
- **Anthropic SDK** — Claude with adaptive thinking and prompt caching.
  Cost-tuned multi-model topology (all config-driven): **Haiku** classifier
  gates noise before expensive stages → **Sonnet** triage → **Opus** only on
  low-confidence escalation → **Sonnet** planner/decision → **Haiku** verifier.
  A typical full remediation run costs ~$0.30
  ([see real cost breakdown](examples/remediation-plan.json))
- **pydantic-settings** — config via `ORA_` env prefix / `.env`
- **Kubernetes** — `kubectl` for pod/event/log inspection
- **Prometheus** — PromQL for alert confirmation
- **Loki** — LogQL for log correlation
- **ArgoCD** — app-of-apps GitOps; deploy history via the ArgoCD API
- **Sandboxes** — disposable, quota-capped, TTL'd namespaces Ora provisions
  natively for fix verification (no in-cluster controller dependency); RBAC
  manifests in `deploy/rbac/` are the hard permission wall
- **Runbooks** — markdown in `runbooks/`, surfaced by the `read_runbook` tool

---

## Repo layout

```
ora/
  agent.py                # triage agent loop (Sonnet→Opus routing), cost tracking
  config.py               # pydantic-settings (ORA_ prefix)
  server.py               # FastAPI: /healthz, /webhook, /reports, /remediations + bearer auth
  redaction.py            # egress boundary: log allowlist + secret scrubber
  store.py                # SQLite incident index + restart-safe alert dedup
  watchdog.py             # external-vantage cluster-reachability probe (edge-triggered)
  alertmanager.py         # Alertmanager v4 webhook payload schema
  remediation.py          # Sonnet planner + RemediationPlan persistence
  remediation_pipeline.py # gates → sandbox → verify → decide → promote/rollback
  sandbox_gc.py           # reaps expired ora.dev/sandbox=true namespaces
  gitops.py               # open_remediation_pr — local-only GitOps PR artifact
  sweeper.py              # APScheduler: namespace sweep + sandbox GC ticks
  caching.py              # rolling prompt-cache breakpoint helper
  slack.py                # triage + pipeline-milestone notifications, deep-links
  agents/
    classifier.py         # Haiku — severity + routing gate ahead of triage
    verifier.py           # Haiku — is the sandbox healthy? (red→green assertion)
    decision.py           # Sonnet — promote/rollback/escalate (forced tool-use)
  tools/
    registry.py           # TOOLS list + TOOL_HANDLERS dict
    prometheus.py         # query_prometheus
    loki.py               # query_loki
    kubernetes.py         # kubectl_get / kubectl_describe / kubectl_logs
    github.py             # recent_commits
    argocd.py             # recent_deploys
    runbook.py            # read_runbook
    skills.py             # Agent Skills loader (SKILL.md catalogs)
    repo.py               # read_repo_file
    validator.py          # SSV: validator performance / cluster status / operator health
    remediation_tools.py  # native sandbox lifecycle (ns+quota+limits+RoleBinding) + apply
deploy/rbac/              # ora-readonly.yaml (shadow) + ora-remediator.yaml (gated) + docs
examples/                 # real end-to-end run artifacts (PR markdown + plan JSON)
Dockerfile                # non-root external-vantage image; docker-compose.yml alongside
demo_deploy/
  argocd-apps/            # root apps: monitoring, ora-demo
  crossplane/             # LEGACY: old XRD-based sandbox (replaced by native namespaces)
  monitoring-apps/        # kube-prometheus-stack, loki-stack (Helm via ArgoCD)
  scenarios/
    apps/                 # one child ArgoCD Application per scenario
    manifests/
      broken-worker/      # invalid image  → ImagePullBackOff
      crashloop/          # busybox exits 1 → CrashLoopBackOff
      cascade/            # fake-postgres down → fake-app cascade (two alerts)
      configmap-demo/     # healthy until you delete its ConfigMap (interactive demo)
  kubernetes/             # NodePort services, Ora RBAC
runbooks/                 # markdown runbooks (k8s/, infra/, apps/)
scripts/                  # break/fix/test helpers, live GitOps validation
tests/                    # pytest suite (mocked kubectl + Anthropic; one live validation script)
reports/                  # generated JSON reports + GitOps artifacts (gitignored)
```

---

## Tools (19)

**Investigation (read-only)**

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
| `read_repo_file` | Read a file from the infra repo |

**SSV / Ethereum**

| Tool | What it does |
|---|---|
| `get_validator_performance` | Validator attestation/proposal performance |
| `get_ssv_cluster_status` | SSV operator-cluster status |
| `check_operator_health` | Operator liveness/health check |

**Remediation (native sandbox)**

| Tool | What it does |
|---|---|
| `create_sandbox` | Provision a TTL'd, quota-capped sandbox namespace |
| `destroy_sandbox` | Tear a sandbox down |
| `apply_to_sandbox` | Apply manifests to a sandbox (dry-run or real) |
| `wait_for_ready` | Block until a workload is Ready (or timeout) |

**Control**

| Tool | What it does |
|---|---|
| `submit_report` | Submit the final triage report (ends the investigation) |

---

## Quick start

**Requirements**: Python 3.11+, `kubectl`, minikube (for the live demo), an
Anthropic API key.

```bash
git clone https://github.com/zuberOne/ora.git
cd ora
python -m venv .venv && source .venv/bin/activate
pip install -e .

cp .env.example .env
# Edit .env — at minimum set ORA_ANTHROPIC_API_KEY

python -m ora.server
```

Server runs at `http://localhost:8023`; reports UI at `/reports`.

**Test without a cluster:**
```bash
python scripts/test_run.py --fake
```

**Run the test suite:**
```bash
python -m pytest tests/ -q
```

---

## Demo (minikube + ArgoCD)

`demo_deploy/` is an ArgoCD **app-of-apps** that declaratively manages four
broken-workload scenarios. ArgoCD keeps them synced into a broken state, so
alerts fire deterministically and Ora keeps investigating.

```bash
minikube start --cpus 4 --memory 8192 --driver docker
git clone https://github.com/zuberOne/ora.git && cd ora
./setup.sh          # installs ArgoCD, monitoring stack, Ora RBAC, demo scenarios
echo "ORA_ANTHROPIC_API_KEY=sk-ant-..." >> .env
source .venv/bin/activate && python -m ora.server
```

This repo is **public**, so ArgoCD syncs it **without any credentials** — no
GitHub account or token is needed to run the demo. (Fork it and repoint the
`repoURL`s only if you want to push your own changes; see `INSTALL.md`.)

Scenarios that fire automatically once synced:

- `ora-demo-broken-worker` — invalid image → `BrokenWorkerDown`
- `ora-demo-crashloop` — busybox exits 1 → `CrashWorkerCrashLooping`
- `ora-demo-cascade` — fake-postgres fails → fake-app cascade → two alerts
- `configmap-demo` — healthy until you `kubectl delete configmap demo-app-config -n ora-test`; the interactive **break → remediate** demo

**Full pipeline:**
```
ArgoCD syncs broken workloads
  → Prometheus fires PrometheusRule alerts
    → Alertmanager delivers to http://host.minikube.internal:8023/webhook
      → Ora investigates → report at http://localhost:8023/reports
        → (opt-in) sandbox-verified fix → GitOps PR artifact
```

| Service | URL |
|---|---|
| Ora UI | `http://localhost:8023/reports` |
| Prometheus | `http://$(minikube ip):30090` |
| Loki | `http://$(minikube ip):30300` |
| ArgoCD UI | `https://localhost:44380` |

---

## Environment variables

| Variable | Default | Description |
|---|---|---|
| `ORA_ANTHROPIC_API_KEY` | *(required)* | Anthropic API key |
| `ORA_PROMETHEUS_URL` | `http://victoriametrics:8428` | Prometheus base URL |
| `ORA_LOKI_URL` | `http://loki:3100` | Loki base URL |
| `ORA_ARGOCD_URL` / `ORA_ARGOCD_TOKEN` | *(empty)* | ArgoCD API for `recent_deploys` |
| `ORA_GITHUB_TOKEN` / `ORA_GITHUB_ORG` | *(empty)* | GitHub read PAT + org for `recent_commits` (optional) |
| `ORA_MODEL` | `claude-opus-4-8` | Triage/planning model (classifier/escalation/decision/verifier models configurable separately) |
| `ORA_MAX_TOOL_ITERATIONS` | `8` | Max tool calls per investigation |
| `ORA_KUBECTL_CONTEXT` | `minikube` | kubectl context |
| `ORA_DEDUP_WINDOW_MINUTES` | `30` | Suppress duplicate alerts within this window |
| `ORA_SHADOW_MODE` | `true` | Hard stop on all cluster writes — triage + notify only |
| `ORA_API_TOKEN` | *(empty)* | Bearer token for all routes except `/healthz`; **required** for any non-localhost deployment |
| `ORA_LOG_ALLOWLIST` | `psql, postgres, rabbit, rabbitmq` | Workloads whose log bodies may reach the Anthropic API; all others summarized to counts |
| `ORA_REMEDIATION_ENABLED` | `false` | Enable the sandbox→verify→GitOps remediation pipeline |
| `ORA_REMEDIABLE_NAMESPACES` | `[]` | Blast-radius allowlist (JSON list) |
| `ORA_SLACK_WEBHOOK_URL` | *(empty)* | Slack incoming webhook (optional) |
| `ORA_SMTP_HOST` / `ORA_EMAIL_TO` | *(empty)* | SMTP email notifications — set both to enable; works alongside or instead of Slack |

---

## Adding a tool

1. Write a handler in `ora/tools/your_module.py`.
2. Register it: `TOOL_HANDLERS["your_tool"] = your_handler`.
3. Add the tool schema to `TOOLS` in `ora/tools/registry.py`.
4. Import your module in `ora/tools/__init__.py`.

The agent loop in `agent.py` needs no changes.

---

## Design notes

- **Read-only by default.** Remediation is off unless `ORA_REMEDIATION_ENABLED=true`,
  and even then it's gated on human approval and a namespace allowlist.
- **Honest verification.** The sandbox is asserted *broken* before the fix
  (red→green), so a fix that does nothing cannot pass.
- **GitOps over direct apply.** `promote` opens a reviewable PR artifact rather
  than mutating a cluster ArgoCD manages — no drift, reversible, auditable.
- **Local-only PR.** `github_pr_enabled=false` by default; the PR is a local
  artifact (diff + evidence). Real GitHub PRs are a future hook behind a token.
- **Scoped logs.** Reports copy only the 3–10 log lines that explain the failure,
  not full dumps. `reports/` is gitignored.
- **One incident → one pipeline.** A per-namespace lock prevents concurrent
  remediation of the same workload.

---

## License

[Apache License 2.0](LICENSE). Copyright © 2026 zuberOne.
