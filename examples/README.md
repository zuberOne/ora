# Example artifacts

Real output from an end-to-end gated remediation run on minikube
(2026-06-10, alert `DemoAppDown`: a Deployment crash-looping on a missing
ConfigMap). Sanitized only by making file paths repo-relative — the analysis,
decisions, and costs are verbatim.

| File | What it is |
|---|---|
| [`remediation-pr.md`](remediation-pr.md) | The GitOps "PR" artifact Ora produces on `promote`: root cause, decision rationale, unified diff of the fix, sandbox evidence |
| [`remediation-plan.json`](remediation-plan.json) | The full `RemediationPlan` record: planner output, human approval, red/green sandbox verification, decision audit trail, per-stage token cost (~$0.30 total) |

The flow that produced these: alert → triage (high confidence) → planner drafts
minimal fix → **human approval** → TTL'd sandbox namespace → seed failing
workload → assert broken (*red*) → apply fix → verify healthy (*green*) →
decision `promote` → this PR artifact. Ora never wrote to the "production"
namespace — the fix ships as a reviewable diff.
