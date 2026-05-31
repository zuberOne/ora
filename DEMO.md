# Ora — Demo Script

Interview demo walkthrough. Total time: ~12 minutes.

---

## Before you start (setup checklist)

```bash
# 1. Verify minikube is running
minikube status

# 2. Verify ArgoCD apps are Synced/Healthy
kubectl --context minikube get applications -n argocd

# 3. Start Ora server (in a separate terminal, keep it visible)
cd ~/Repos/ora
source .venv/bin/activate
python -m ora.server

# 4. Clear old reports so the UI starts clean
curl -X POST http://localhost:8080/reports/clear

# 5. Open browser tabs:
#    - http://localhost:8080/reports     (Ora UI)
#    - ArgoCD UI (minikube service argocd-server -n argocd --url)
#    - Prometheus: http://192.168.49.2:30090
```

If Alertmanager fires before you're ready, or doesn't fire at all:
```bash
# Force-trigger a scenario manually (bypasses Alertmanager entirely)
python scripts/test_run.py --crashloop
```

---

## Section 1 — The problem statement (1 min)

**Say:** "On-call is painful. The first 5 minutes of every alert are the same: open Grafana, check which pods are down, look at recent deploys, grep logs. Ora automates that first pass so the engineer gets a structured report instead of a blank terminal."

**Show:** The empty `/reports` page. "This is where reports land. Let's generate one."

---

## Section 2 — ArgoCD: the demo is GitOps (2 min)

**Say:** "The broken workloads running in this cluster are managed by ArgoCD. They're declared in Git — ArgoCD keeps syncing them into a broken state, which means alerts keep firing deterministically. This is how you build a repeatable demo."

**Show:** ArgoCD UI → `ora-demo` application → expand the app tree showing three child apps: `ora-demo-broken-worker`, `ora-demo-crashloop`, `ora-demo-cascade`, all Synced.

**Say:** "App-of-apps pattern. The root app points at `demo_deploy/scenarios/apps/` in the repo. Each child app points at a directory of manifests — Deployments plus PrometheusRules. ArgoCD syncs the broken workloads, Prometheus picks up the PrometheusRules, and when pods fail the alerts fire automatically."

**Talking point:** "In production, ArgoCD manages the actual infrastructure. Ora reads ArgoCD's sync history via API to check for recent deploys in the blast radius of an alert."

---

## Section 3 — Crossplane (30 sec)

**Say:** "Crossplane is also installed here. Today Ora is read-only — it investigates and reports. The natural next step is giving it a remediation path: Ora detects a failed database pod, Crossplane provisions a replacement RDS instance. The hook point is there."

**Show:**
```bash
kubectl --context minikube get providers
kubectl --context minikube get compositions 2>/dev/null || echo "no compositions yet"
```

---

## Section 4 — Ora's agent loop — the code (2 min)

**Show:** `ora/agent.py`, scroll to `run_triage`.

**Say:** "This is the agent loop. It's a bounded loop — maximum 8 tool calls. Each iteration: send the current conversation to Claude, check if it called `submit_report` (done), otherwise run the tool and feed the result back. That's it."

**Point at the tools list in `registry.py`:**

**Say:** "Ten tools. `query_prometheus` to confirm the alert is real. `kubectl_describe` and `kubectl_logs` for pod inspection. `read_runbook` to pull the relevant playbook. `recent_deploys` to check for ArgoCD syncs in the last 24h. The agent decides which tools to call and in what order — we just provide the menu."

**Say:** "Claude Opus 4 with adaptive thinking. The system prompt has prompt caching on it — so the tool definitions and system instructions are cached across API calls within the same investigation. Keeps latency down."

---

## Section 5 — Trigger a scenario and watch it run (4 min)

**Say:** "Let's watch it work. The crashloop scenario is the most readable — a busybox pod exits with code 1 because it can't find its config file."

**Option A — wait for Alertmanager (if repeat_interval hasn't silenced it):**
- Show Alertmanager UI, verify alert is firing
- Watch Ora server terminal for `POST /webhook`

**Option B — inject manually (reliable, always works):**
```bash
python scripts/test_run.py --crashloop
```

**Watch the terminal:** "You can see each iteration logged — which tool was called, how many tokens, stop reason. The agent reads the runbook first, then confirms with Prometheus, then fetches logs."

**When it finishes, show the terminal output:**
```
iterations : 5
tokens     : 12,400 in / 890 out / 8,200 cache hit
cost       : $0.0842
saved      → reports/2026-...CrashWorkerCrashLooping.json
```

**Say:** "5 tool calls, about 8 cents. An on-call engineer costs a lot more than that at 3 AM."

---

## Section 6 — The report UI (2 min)

**Open** http://localhost:8080/reports

**Show the list page:** "Timestamp, alert name, confidence level, probable cause — at a glance. Cost and iteration count per investigation."

**Click into the report:**

**Walk through in order:**
1. **Probable Cause** — "One sentence. High confidence. This is what Claude thinks happened."
2. **Suggested Actions** — "Numbered, ordered. First action is what to do right now."
3. **Runbook References** — "Links directly to the runbook in GitHub. The agent reads this before doing anything else."
4. **Evidence** — "Every claim is cited. Source: `kubectl_logs`, `query_prometheus`. Not hallucinated."
5. **Key Log Lines** — "The actual log lines that explain the failure, verbatim. The system prompt instructs the agent: 3-10 lines maximum, only the lines that show the root cause."

---

## Section 7 — Cascade scenario (optional, if time allows, 2 min)

**Say:** "Let's run a harder one — a cascade failure. Postgres goes down, the app loses its database connection, two alerts fire simultaneously."

```bash
python scripts/test_run.py --cascade
```

**Show the report:** "Ora correlates both alerts and identifies the root cause as the database failure, not the app. Suggested actions start with Postgres, not the application pods."

---

## Section 8 — What's next (1 min)

**Say:**
- "Real Loki integration — today LogQL is stubbed, logs come from kubectl. Proper Loki gives us historical logs across pod restarts."
- "GitHub API for `recent_commits` — right now it's a stub. Wiring it to the real repo means Ora can say 'commit abc123 by X was deployed 20 minutes before this alert fired'."
- "RBAC hardening — Ora's ServiceAccount today has broad log access. Production version restricts it to specific namespaces, and developers tag sensitive log lines with `#redacted`."
- "Slack integration is stubbed — one function call away from shipping the report to the on-call channel."

---

## Recovery / fallback notes

| Problem | Fix |
|---|---|
| No report appears after break | Alertmanager repeat_interval silenced it — use `python scripts/test_run.py --crashloop` instead |
| Ora server not running | `cd ~/Repos/ora && python -m ora.server` |
| minikube not reachable | `minikube start` then wait ~2 min for pods |
| ArgoCD apps not Synced | `kubectl --context minikube get applications -n argocd` — check for error status |
| Prometheus unreachable | NodePort is at `192.168.49.2:30090` — verify with `curl http://192.168.49.2:30090/-/healthy` |
