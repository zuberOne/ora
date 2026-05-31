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
    action: str            # "promoted" | "rolled_back" | "escalated" | "failed"
    sandbox_namespace: str
    verification_healthy: bool
    decision_rationale: str
    duration_seconds: float
    error: str = ""


async def run_pipeline(plan) -> PipelineResult:
    """
    Execute remediation plan in a sandbox, verify, then promote or rollback.
    plan: RemediationPlan from ora.remediation
    """
    from ora.tools.remediation_tools import (
        create_sandbox, destroy_sandbox,
        apply_to_sandbox, wait_for_ready, seed_sandbox,
    )
    from ora.agents.verifier import verify_sandbox
    from ora.agents.decision import decide
    from ora.remediation import save_remediation
    from ora.slack import post_to_slack

    t0 = asyncio.get_event_loop().time()
    sandbox_ns = ""

    def _duration():
        return asyncio.get_event_loop().time() - t0

    def _update_plan(status: str, notes: str = ""):
        plan.status = status
        if notes:
            plan.notes = notes
        save_remediation(plan)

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

        # ── 2. Dry-run apply ───────────────────────────────────────────────
        log.info("pipeline[%s]: dry-run apply to %s", plan.id, sandbox_ns)
        _update_plan("dry_run")
        dry_result = await asyncio.to_thread(
            apply_to_sandbox, plan.claim_yaml, sandbox_ns, True
        )
        if "error" in dry_result.lower():
            raise RuntimeError(f"dry-run failed: {dry_result[:500]}")

        # ── 3. Real apply ──────────────────────────────────────────────────
        log.info("pipeline[%s]: applying to sandbox", plan.id)
        _update_plan("applying")
        apply_result = await asyncio.to_thread(
            apply_to_sandbox, plan.claim_yaml, sandbox_ns, False
        )
        log.info("pipeline[%s]: apply result: %s", plan.id, apply_result[:100])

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
        verification = await asyncio.to_thread(
            verify_sandbox, sandbox_ns, plan.alert_name, "ora-test"
        )
        log.info(
            "pipeline[%s]: verification healthy=%s confidence=%.2f reason=%s",
            plan.id, verification.healthy, verification.confidence, verification.reason
        )

        # ── 6. Decision ───────────────────────────────────────────────────
        log.info("pipeline[%s]: running decision agent (Sonnet)", plan.id)
        _update_plan("deciding")
        decision = await asyncio.to_thread(
            decide, plan.action_summary, verification
        )
        log.info(
            "pipeline[%s]: decision=%s confidence=%.2f rationale=%s",
            plan.id, decision.action, decision.confidence, decision.rationale
        )

        # ── 7. Act on decision ────────────────────────────────────────────
        if decision.action == "promote":
            log.info("pipeline[%s]: promoting to production", plan.id)
            _update_plan("promoting")
            promote_result = await asyncio.to_thread(
                apply_to_sandbox, plan.claim_yaml, plan.staging_namespace, False
            )
            log.info("pipeline[%s]: promoted: %s", plan.id, promote_result[:100])
            _update_plan("promoted", decision.rationale)
            _cleanup_sandbox(destroy_sandbox, plan.id[:12])
            return PipelineResult(
                plan_id=plan.id, action="promoted", sandbox_namespace=sandbox_ns,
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
            return PipelineResult(
                plan_id=plan.id, action="escalated", sandbox_namespace=sandbox_ns,
                verification_healthy=verification.healthy,
                decision_rationale=decision.rationale, duration_seconds=_duration(),
            )

    except Exception as e:
        log.exception("pipeline[%s]: unhandled error", plan.id)
        _update_plan("failed", str(e))
        if sandbox_ns:
            _cleanup_sandbox(destroy_sandbox, plan.id[:12])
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
