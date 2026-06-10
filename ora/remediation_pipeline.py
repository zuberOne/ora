"""
Remediation Pipeline — Phase 2 execution.

Orchestrates: sandbox create → apply → wait → verify → decide → promote/rollback.
All execution is gated on ORA_REMEDIATION_ENABLED=true and plan.approved=true.

Model cost breakdown per run:
  - Planning (Opus):     already done in Phase 1 (~$0.35)
  - Verification (Haiku): ~$0.004
  - Decision (Sonnet):    ~$0.016
  - Total Phase 2:        ~$0.02
"""
import asyncio
import logging
from dataclasses import dataclass
from datetime import datetime, timezone

log = logging.getLogger(__name__)


@dataclass
class PipelineResult:
    plan_id: str
    action: str            # "promoted" | "rolled_back" | "escalated" | "failed" | "pr_opened"
    sandbox_namespace: str
    verification_healthy: bool
    decision_rationale: str
    duration_seconds: float
    error: str = ""


async def run_pipeline(plan) -> PipelineResult:
    """
    Execute remediation plan in a sandbox, verify, then promote or rollback.
    plan: RemediationPlan from ora.remediation

    Actions returned:
      "promoted"    — legacy; now replaced by "pr_opened" for the promote path
      "rolled_back" — decision was rollback; sandbox destroyed
      "escalated"   — decision was escalate; sandbox kept alive for inspection
      "failed"      — unhandled exception; sandbox kept alive for inspection
      "pr_opened"   — promote path: GitOps PR artifact written, sandbox destroyed
    """
    from ora.tools.remediation_tools import (
        create_sandbox, destroy_sandbox,
        apply_to_sandbox, wait_for_ready, seed_sandbox,
    )
    from ora.agents.verifier import verify_sandbox, assert_repro_broken
    from ora.agents.decision import decide
    from ora.remediation import _compute_cost
    from ora.remediation import save_remediation
    from ora.slack import post_pipeline_update
    import ora.gitops as _gitops
    from ora.config import settings

    t0 = asyncio.get_event_loop().time()
    sandbox_ns = ""
    report_id = getattr(plan, "report_id", None) or None

    def _notify(stage: str, detail: str = ""):
        # Slack milestones never break the pipeline (post_pipeline_update
        # already swallows transport errors; this guards import-time surprises).
        try:
            post_pipeline_update(plan.id, stage, detail=detail, report_id=report_id)
        except Exception:
            log.exception("pipeline[%s]: slack milestone %s failed", plan.id, stage)

    def _duration():
        return asyncio.get_event_loop().time() - t0

    # ── Shadow-mode hard stop (defense in depth) ───────────────────────────
    # Week-1 prod posture is read-only. Even if a human clicks "approve" in the UI,
    # the pipeline refuses to touch any cluster while shadow_mode is set.
    if settings.shadow_mode:
        log.warning("pipeline[%s]: blocked — ORA_SHADOW_MODE is on (read-only posture)", plan.id)
        _notify("blocked_shadow_mode")
        return PipelineResult(
            plan_id=plan.id, action="blocked_shadow_mode", sandbox_namespace="",
            verification_healthy=False,
            decision_rationale="shadow_mode is enabled; no cluster writes performed",
            duration_seconds=_duration(),
        )

    def _update_plan(status: str, notes: str = ""):
        plan.status = status
        if notes:
            plan.notes = notes
        save_remediation(plan)

    # ── Remediation + approval gates (defense in depth) ────────────────────
    # The docstring contract: execution requires ORA_REMEDIATION_ENABLED=true
    # AND plan.approved=true. Enforce it HERE, not just at the call sites —
    # the /remediations/{id}/run endpoint (and any future caller) must not be
    # able to bypass the human gate.
    if not settings.remediation_enabled:
        log.warning("pipeline[%s]: blocked — ORA_REMEDIATION_ENABLED is off", plan.id)
        return PipelineResult(
            plan_id=plan.id, action="blocked_disabled", sandbox_namespace="",
            verification_healthy=False,
            decision_rationale="remediation_enabled is off; no cluster writes performed",
            duration_seconds=_duration(),
        )
    if not getattr(plan, "approved", False):
        log.warning("pipeline[%s]: blocked — plan has not been human-approved", plan.id)
        return PipelineResult(
            plan_id=plan.id, action="blocked_unapproved", sandbox_namespace="",
            verification_healthy=False,
            decision_rationale="plan.approved is False; human approval required",
            duration_seconds=_duration(),
        )

    # ── 0. Allowlist gate ──────────────────────────────────────────────────
    # Must happen BEFORE any sandbox is created to close the blast-radius hole.
    prod_ns = plan.staging_namespace or "ora-test"
    remediable = settings.remediable_namespaces  # list; empty = nothing remediable
    if prod_ns not in remediable:
        log.info(
            "pipeline[%s]: namespace %s not in remediable_namespaces %s — escalating without sandbox",
            plan.id, prod_ns, remediable,
        )
        _update_plan(
            "escalated",
            f"namespace '{prod_ns}' is not in the remediable_namespaces allowlist; no sandbox created",
        )
        _notify("escalated", f"namespace '{prod_ns}' not in remediable_namespaces allowlist")
        return PipelineResult(
            plan_id=plan.id, action="escalated", sandbox_namespace="",
            verification_healthy=False,
            decision_rationale=f"namespace '{prod_ns}' not allowlisted",
            duration_seconds=_duration(),
        )

    try:
        # ── 1. Create sandbox ──────────────────────────────────────────────
        log.info("pipeline[%s]: creating sandbox", plan.id)
        _update_plan("creating_sandbox")
        sandbox_result = await asyncio.to_thread(
            create_sandbox, plan.id[:12], ttl_minutes=30
        )
        if not sandbox_result.endswith("-sandbox"):
            raise RuntimeError(f"sandbox creation failed: {sandbox_result}")
        sandbox_ns = sandbox_result
        log.info("pipeline[%s]: sandbox ready at %s", plan.id, sandbox_ns)
        _notify("sandbox_ready", sandbox_ns)

        # ── 1b. Seed the failing workload into the sandbox ─────────────────
        # Without the real workload present, applying only the fix (e.g. a
        # ConfigMap) produces zero pods and verification can never confirm health.
        source_ns = plan.staging_namespace or "ora-test"
        if plan.target_workload:
            log.info("pipeline[%s]: seeding workload %s from %s", plan.id, plan.target_workload, source_ns)
            _update_plan("seeding")
            seed_result = await asyncio.to_thread(
                seed_sandbox, plan.target_workload, source_ns, sandbox_ns
            )
            log.info("pipeline[%s]: seed result: %s", plan.id, seed_result)

        # ── 1c. Red→green verification: confirm sandbox is BROKEN pre-fix ──
        workload_name = plan.target_workload or "demo-app"
        log.info("pipeline[%s]: asserting repro broken for %s in %s", plan.id, workload_name, sandbox_ns)
        repro_broken = await asyncio.to_thread(
            assert_repro_broken, sandbox_ns, workload_name
        )
        plan.audit["repro_broken"] = repro_broken
        if repro_broken:
            log.info("pipeline[%s]: repro_broken=True — sandbox confirmed in BROKEN state", plan.id)
        else:
            log.warning(
                "pipeline[%s]: repro_broken=False — could not reproduce failure in sandbox; "
                "fix cannot be validated; proceeding but decision will likely escalate",
                plan.id,
            )

        # ── 2. Dry-run apply ───────────────────────────────────────────────
        log.info("pipeline[%s]: dry-run apply to %s", plan.id, sandbox_ns)
        _update_plan("dry_run")
        dry_result = await asyncio.to_thread(
            apply_to_sandbox, plan.claim_yaml, sandbox_ns, True
        )
        if dry_result.lower().startswith("error"):
            raise RuntimeError(f"dry-run failed: {dry_result[:500]}")

        # ── 3. Real apply ──────────────────────────────────────────────────
        log.info("pipeline[%s]: applying to sandbox", plan.id)
        _update_plan("applying")
        apply_result = await asyncio.to_thread(
            apply_to_sandbox, plan.claim_yaml, sandbox_ns, False
        )
        log.info("pipeline[%s]: apply result: %s", plan.id, apply_result[:100])
        _notify("applied", apply_result[:200])

        # ── 4. Wait for ready ──────────────────────────────────────────────
        log.info("pipeline[%s]: waiting for ready", plan.id)
        _update_plan("waiting")
        wait_result = await asyncio.to_thread(
            wait_for_ready, plan.target_workload or "demo-app", sandbox_ns, 120
        )
        if wait_result == "timeout":
            log.warning("pipeline[%s]: timeout waiting for ready", plan.id)

        # ── 5. Verify ─────────────────────────────────────────────────────
        log.info("pipeline[%s]: running verifier (Haiku)", plan.id)
        _update_plan("verifying")
        verification, verifier_usage = await asyncio.to_thread(
            verify_sandbox, sandbox_ns, plan.alert_name, "ora-test"
        )
        plan.cost["verifier"] = {**verifier_usage, "usd": _compute_cost(verifier_usage)}
        log.info(
            "pipeline[%s]: verification healthy=%s confidence=%.2f reason=%s",
            plan.id, verification.healthy, verification.confidence, verification.reason
        )
        _notify(
            "verified" if verification.healthy else "verification_failed",
            verification.reason,
        )

        # ── 6. Decision ───────────────────────────────────────────────────
        log.info("pipeline[%s]: running decision agent (Sonnet)", plan.id)
        _update_plan("deciding")
        decision, decision_usage = await asyncio.to_thread(
            decide, plan.action_summary, verification
        )
        plan.cost["decision"] = {**decision_usage, "usd": _compute_cost(decision_usage)}
        total_usd = sum(v.get("usd", 0) for v in plan.cost.values())
        plan.cost["total_usd"] = round(total_usd, 6)
        log.info(
            "pipeline[%s]: decision=%s confidence=%.2f rationale=%s cost=$%.4f",
            plan.id, decision.action, decision.confidence, decision.rationale, total_usd
        )
        _notify("decision", f"{decision.action}: {decision.rationale}")

        # ── 7. Act on decision ────────────────────────────────────────────
        if decision.action == "promote":
            log.info("pipeline[%s]: opening GitOps remediation PR", plan.id)
            # Populate the audit trail + notes BEFORE generating the PR artifact so the
            # PR body carries the full evidence (verification reason + decision rationale).
            plan.audit.update({
                "alert_name": plan.alert_name,
                "repro_broken": plan.audit.get("repro_broken"),
                "verification": {
                    "healthy": verification.healthy,
                    "confidence": verification.confidence,
                    "reason": verification.reason,
                },
                "decision": {
                    "action": decision.action,
                    "rationale": decision.rationale,
                    "confidence": decision.confidence,
                },
            })
            plan.notes = decision.rationale
            _update_plan("promoting", decision.rationale)
            pr_path = await asyncio.to_thread(_gitops.open_remediation_pr, plan)
            plan.pr_url = pr_path
            plan.audit["pr_url"] = pr_path
            log.info("pipeline[%s]: PR artifact written to %s", plan.id, pr_path)
            _update_plan("pr_opened", decision.rationale)
            _notify("artifact_ready", pr_path)
            _cleanup_sandbox(destroy_sandbox, plan.id[:12])
            return PipelineResult(
                plan_id=plan.id, action="pr_opened", sandbox_namespace=sandbox_ns,
                verification_healthy=verification.healthy,
                decision_rationale=decision.rationale, duration_seconds=_duration(),
            )

        elif decision.action == "rollback":
            log.info("pipeline[%s]: rolling back", plan.id)
            _update_plan("rolled_back", decision.rationale)
            _cleanup_sandbox(destroy_sandbox, plan.id[:12])
            return PipelineResult(
                plan_id=plan.id, action="rolled_back", sandbox_namespace=sandbox_ns,
                verification_healthy=verification.healthy,
                decision_rationale=decision.rationale, duration_seconds=_duration(),
            )

        else:  # escalate — keep sandbox alive for human inspection
            log.info("pipeline[%s]: escalating, sandbox kept alive at %s", plan.id, sandbox_ns)
            _update_plan("escalated", f"sandbox kept alive for inspection: {sandbox_ns}\n{decision.rationale}")
            _notify("escalated", f"sandbox kept alive: {sandbox_ns} — {decision.rationale}")
            return PipelineResult(
                plan_id=plan.id, action="escalated", sandbox_namespace=sandbox_ns,
                verification_healthy=verification.healthy,
                decision_rationale=decision.rationale, duration_seconds=_duration(),
            )

    except Exception as e:
        log.exception("pipeline[%s]: unhandled error", plan.id)
        _update_plan("failed", str(e))
        # Keep sandbox alive on failure for human inspection (do NOT destroy it).
        if sandbox_ns:
            log.info("pipeline[%s]: sandbox %s kept alive for inspection after failure", plan.id, sandbox_ns)
        return PipelineResult(
            plan_id=plan.id, action="failed", sandbox_namespace=sandbox_ns,
            verification_healthy=False, decision_rationale="",
            duration_seconds=_duration(), error=str(e),
        )


def _cleanup_sandbox(destroy_fn, name: str) -> None:
    try:
        result = destroy_fn(name)
        log.info("pipeline: sandbox %s destroyed: %s", name, result)
    except Exception:
        log.exception("pipeline: failed to destroy sandbox %s", name)
