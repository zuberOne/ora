"""Tests for ora/remediation_pipeline.py."""
import sys, asyncio
from pathlib import Path
sys.path.insert(0, str(Path(__file__).parent.parent))

from dataclasses import dataclass
from unittest.mock import patch, MagicMock, call
import pytest

from ora.agents.verifier import VerificationResult
from ora.agents.decision import DecisionResult
from ora.remediation_pipeline import PipelineResult


def _make_plan(plan_id="plan-abc", approved=True, status="approved"):
    from ora.remediation import RemediationPlan
    p = RemediationPlan(
        id=plan_id,
        created_at="2026-05-31T10:00:00Z",
        report_id="report.json",
        alert_name="DemoAppDown",
        action_summary="Restore ConfigMap demo-app-config",
        claim_yaml="apiVersion: v1\nkind: ConfigMap\nmetadata:\n  name: demo-app-config\n",
        staging_namespace="ora-test",
        rollback_yaml="",
        confidence="high",
        approved=approved,
        status=status,
    )
    return p


def _run(coro):
    return asyncio.run(coro)


@pytest.fixture(autouse=True)
def _disable_shadow_mode():
    """The pipeline write-path tests exercise cluster mutation, which by design is
    blocked while shadow_mode is on (the Week-1 prod default) or while
    remediation_enabled is off. Open both gates for these tests, regardless of
    what a local .env says."""
    from ora.config import settings
    prev_shadow = settings.shadow_mode
    prev_enabled = settings.remediation_enabled
    settings.shadow_mode = False
    settings.remediation_enabled = True
    yield
    settings.shadow_mode = prev_shadow
    settings.remediation_enabled = prev_enabled


class TestShadowMode:
    def test_shadow_mode_blocks_pipeline(self):
        """With shadow_mode on, run_pipeline must refuse before any cluster work."""
        from ora.config import settings
        from ora.remediation_pipeline import run_pipeline
        prev = settings.shadow_mode
        settings.shadow_mode = True
        try:
            with patch("ora.remediation_pipeline.asyncio.to_thread") as to_thread, \
                 patch("ora.remediation.save_remediation"):
                result = _run(run_pipeline(_make_plan()))
            assert result.action == "blocked_shadow_mode"
            assert result.sandbox_namespace == ""
            to_thread.assert_not_called()  # no sandbox / apply / anything
        finally:
            settings.shadow_mode = prev


class TestExecutionGates:
    def test_remediation_disabled_blocks_pipeline(self):
        """With remediation_enabled off, run_pipeline refuses before any cluster work."""
        from ora.config import settings
        from ora.remediation_pipeline import run_pipeline
        prev = settings.remediation_enabled
        settings.remediation_enabled = False
        try:
            with patch("ora.remediation_pipeline.asyncio.to_thread") as to_thread, \
                 patch("ora.remediation.save_remediation"):
                result = _run(run_pipeline(_make_plan()))
            assert result.action == "blocked_disabled"
            to_thread.assert_not_called()
        finally:
            settings.remediation_enabled = prev

    def test_unapproved_plan_blocks_pipeline(self):
        """run_pipeline itself enforces the human gate — an unapproved plan must
        not execute even if a caller (e.g. /remediations/{id}/run) skips the check."""
        from ora.remediation_pipeline import run_pipeline
        with patch("ora.remediation_pipeline.asyncio.to_thread") as to_thread, \
             patch("ora.remediation.save_remediation"):
            result = _run(run_pipeline(_make_plan(approved=False, status="pending")))
        assert result.action == "blocked_unapproved"
        to_thread.assert_not_called()


class TestPipelineResult:
    def test_fields(self):
        r = PipelineResult(
            plan_id="x", action="promoted", sandbox_namespace="x-sandbox",
            verification_healthy=True, decision_rationale="all good",
            duration_seconds=12.5,
        )
        assert r.action == "promoted"
        assert r.error == ""

    def test_failed_has_error(self):
        r = PipelineResult(
            plan_id="x", action="failed", sandbox_namespace="",
            verification_healthy=False, decision_rationale="",
            duration_seconds=1.0, error="connection refused",
        )
        assert r.error == "connection refused"


class TestRunPipeline:
    def test_promote_path(self):
        """Promote path: open_remediation_pr called once; apply_to_sandbox never called
        with plan.staging_namespace; plan.pr_url is set; action == 'pr_opened'."""
        from contextlib import ExitStack
        from ora.remediation_pipeline import run_pipeline
        plan = _make_plan()
        apply_mock = MagicMock(side_effect=["ok", "applied"])
        with ExitStack() as stack:
            stack.enter_context(patch("ora.config.settings.remediable_namespaces", ["ora-test"]))
            stack.enter_context(patch("ora.tools.remediation_tools.create_sandbox", return_value="plan-abc-sandbox"))
            stack.enter_context(patch("ora.tools.remediation_tools.apply_to_sandbox", apply_mock))
            stack.enter_context(patch("ora.tools.remediation_tools.wait_for_ready", return_value="ready"))
            stack.enter_context(patch("ora.tools.remediation_tools.seed_sandbox", return_value="seeded"))
            stack.enter_context(patch("ora.agents.verifier.assert_repro_broken", return_value=True))
            stack.enter_context(patch("ora.agents.verifier.verify_sandbox",
                return_value=(VerificationResult(healthy=True, confidence=0.95, reason="pods running"), {})))
            stack.enter_context(patch("ora.agents.decision.decide",
                return_value=(DecisionResult(action="promote", rationale="healthy", confidence=0.95), {})))
            stack.enter_context(patch("ora.gitops.open_remediation_pr", return_value="/tmp/pr-body.md"))
            stack.enter_context(patch("ora.remediation_pipeline._cleanup_sandbox"))
            stack.enter_context(patch("ora.remediation.save_remediation"))
            result = _run(run_pipeline(plan))

        # Action must be "pr_opened" (not "promoted")
        assert result.action == "pr_opened"
        assert result.verification_healthy is True
        assert "healthy" in result.decision_rationale

        # plan.pr_url must be set to the artifact path
        assert plan.pr_url == "/tmp/pr-body.md"

        # apply_to_sandbox must NOT have been called with plan.staging_namespace
        for c in apply_mock.call_args_list:
            args = c[0]
            if len(args) >= 2:
                assert args[1] != plan.staging_namespace, (
                    "apply_to_sandbox must NOT be called with the production namespace in the promote path"
                )

    def test_pr_opened_calls_open_remediation_pr_once(self):
        """Verify open_remediation_pr is called exactly once on the promote path."""
        from contextlib import ExitStack
        from ora.remediation_pipeline import run_pipeline
        plan = _make_plan()
        gitops_mock = MagicMock(return_value="/reports/gitops/remediation-plan-abc.md")
        with ExitStack() as stack:
            stack.enter_context(patch("ora.config.settings.remediable_namespaces", ["ora-test"]))
            stack.enter_context(patch("ora.tools.remediation_tools.create_sandbox", return_value="plan-abc-sandbox"))
            stack.enter_context(patch("ora.tools.remediation_tools.apply_to_sandbox", side_effect=["ok", "applied"]))
            stack.enter_context(patch("ora.tools.remediation_tools.wait_for_ready", return_value="ready"))
            stack.enter_context(patch("ora.tools.remediation_tools.seed_sandbox", return_value="seeded"))
            stack.enter_context(patch("ora.agents.verifier.assert_repro_broken", return_value=True))
            stack.enter_context(patch("ora.agents.verifier.verify_sandbox",
                return_value=(VerificationResult(healthy=True, confidence=0.95, reason="pods running"), {})))
            stack.enter_context(patch("ora.agents.decision.decide",
                return_value=(DecisionResult(action="promote", rationale="looks good", confidence=0.95), {})))
            stack.enter_context(patch("ora.gitops.open_remediation_pr", gitops_mock))
            stack.enter_context(patch("ora.remediation_pipeline._cleanup_sandbox"))
            stack.enter_context(patch("ora.remediation.save_remediation"))
            result = _run(run_pipeline(plan))

        gitops_mock.assert_called_once_with(plan)
        assert result.action == "pr_opened"
        assert plan.pr_url == "/reports/gitops/remediation-plan-abc.md"

    def test_rollback_path(self):
        plan = _make_plan()
        with patch("ora.config.settings.remediable_namespaces", ["ora-test"]), \
             patch("ora.tools.remediation_tools.create_sandbox", return_value="plan-abc-sandbox"), \
             patch("ora.tools.remediation_tools.apply_to_sandbox", side_effect=["ok", "applied"]), \
             patch("ora.tools.remediation_tools.wait_for_ready", return_value="timeout"), \
             patch("ora.agents.verifier.assert_repro_broken", return_value=True), \
             patch("ora.agents.verifier.verify_sandbox",
                   return_value=(VerificationResult(healthy=False, confidence=0.1, reason="pods not ready"), {})), \
             patch("ora.agents.decision.decide",
                   return_value=(DecisionResult(action="rollback", rationale="not recovered", confidence=0.9), {})), \
             patch("ora.remediation_pipeline._cleanup_sandbox"), \
             patch("ora.remediation.save_remediation"):
            result = _run(__import__("ora.remediation_pipeline", fromlist=["run_pipeline"]).run_pipeline(plan))
        assert result.action == "rolled_back"

    def test_dry_run_failure_returns_failed(self):
        plan = _make_plan()
        with patch("ora.config.settings.remediable_namespaces", ["ora-test"]), \
             patch("ora.tools.remediation_tools.create_sandbox", return_value="plan-abc-sandbox"), \
             patch("ora.agents.verifier.assert_repro_broken", return_value=True), \
             patch("ora.tools.remediation_tools.apply_to_sandbox", return_value="Error: invalid manifest"), \
             patch("ora.remediation_pipeline._cleanup_sandbox"), \
             patch("ora.remediation.save_remediation"):
            result = _run(__import__("ora.remediation_pipeline", fromlist=["run_pipeline"]).run_pipeline(plan))
        assert result.action == "failed"
        assert "dry-run failed" in result.error

    def test_sandbox_creation_failure_returns_failed(self):
        plan = _make_plan()
        with patch("ora.config.settings.remediable_namespaces", ["ora-test"]), \
             patch("ora.tools.remediation_tools.create_sandbox", return_value="kubectl apply error: forbidden"), \
             patch("ora.remediation.save_remediation"):
            result = _run(__import__("ora.remediation_pipeline", fromlist=["run_pipeline"]).run_pipeline(plan))
        assert result.action == "failed"
        assert "sandbox creation failed" in result.error

    def test_escalate_keeps_sandbox_alive(self):
        plan = _make_plan()
        destroy_mock = MagicMock()
        with patch("ora.config.settings.remediable_namespaces", ["ora-test"]), \
             patch("ora.tools.remediation_tools.create_sandbox", return_value="plan-abc-sandbox"), \
             patch("ora.tools.remediation_tools.apply_to_sandbox", side_effect=["ok", "applied"]), \
             patch("ora.tools.remediation_tools.wait_for_ready", return_value="ready"), \
             patch("ora.agents.verifier.assert_repro_broken", return_value=True), \
             patch("ora.agents.verifier.verify_sandbox",
                   return_value=(VerificationResult(healthy=True, confidence=0.5, reason="ambiguous"), {})), \
             patch("ora.agents.decision.decide",
                   return_value=(DecisionResult(action="escalate", rationale="needs human review", confidence=0.5), {})), \
             patch("ora.remediation_pipeline._cleanup_sandbox", destroy_mock), \
             patch("ora.remediation.save_remediation"):
            result = _run(__import__("ora.remediation_pipeline", fromlist=["run_pipeline"]).run_pipeline(plan))
        assert result.action == "escalated"
        destroy_mock.assert_not_called()

    # ── New tests for Track A features ─────────────────────────────────────

    def test_allowlist_gate_blocks_non_allowlisted_namespace(self):
        """Namespace not in remediable_namespaces → escalated with NO sandbox created."""
        from ora.remediation_pipeline import run_pipeline
        plan = _make_plan()
        create_mock = MagicMock()
        with patch("ora.config.settings.remediable_namespaces", []),  \
             patch("ora.tools.remediation_tools.create_sandbox", create_mock), \
             patch("ora.remediation.save_remediation"):
            result = _run(run_pipeline(plan))

        assert result.action == "escalated"
        assert result.sandbox_namespace == ""
        assert "not allowlisted" in result.decision_rationale or "allowlist" in result.decision_rationale.lower()
        # Must NOT have created any sandbox
        create_mock.assert_not_called()

    def test_allowlist_gate_different_namespace(self):
        """Plan with staging_namespace='prod' blocked when only 'staging' is allowed."""
        from ora.remediation import RemediationPlan
        from ora.remediation_pipeline import run_pipeline
        plan = RemediationPlan(
            id="plan-prod",
            created_at="2026-05-31T10:00:00Z",
            report_id="report.json",
            alert_name="ProdAlert",
            action_summary="Fix prod",
            claim_yaml="apiVersion: v1\n",
            staging_namespace="prod-ns",
            rollback_yaml="",
            confidence="high",
            approved=True,
            status="approved",
        )
        create_mock = MagicMock()
        with patch("ora.config.settings.remediable_namespaces", ["staging-ns"]), \
             patch("ora.tools.remediation_tools.create_sandbox", create_mock), \
             patch("ora.remediation.save_remediation"):
            result = _run(run_pipeline(plan))

        assert result.action == "escalated"
        create_mock.assert_not_called()

    def test_allowlist_gate_allows_listed_namespace(self):
        """Namespace in remediable_namespaces proceeds past the gate."""
        from ora.remediation_pipeline import run_pipeline
        plan = _make_plan()  # staging_namespace="ora-test"
        with patch("ora.config.settings.remediable_namespaces", ["ora-test"]), \
             patch("ora.tools.remediation_tools.create_sandbox", return_value="plan-abc-sandbox"), \
             patch("ora.tools.remediation_tools.apply_to_sandbox", side_effect=["ok", "applied"]), \
             patch("ora.tools.remediation_tools.wait_for_ready", return_value="ready"), \
             patch("ora.agents.verifier.assert_repro_broken", return_value=True), \
             patch("ora.agents.verifier.verify_sandbox",
                   return_value=(VerificationResult(healthy=True, confidence=0.95, reason="pods running"), {})), \
             patch("ora.agents.decision.decide",
                   return_value=(DecisionResult(action="promote", rationale="healthy", confidence=0.95), {})), \
             patch("ora.gitops.open_remediation_pr", return_value="/tmp/pr.md"), \
             patch("ora.remediation_pipeline._cleanup_sandbox"), \
             patch("ora.remediation.save_remediation"):
            result = _run(run_pipeline(plan))
        # Got past the gate → should not be the allowlist escalation result
        assert result.sandbox_namespace != ""
        assert result.action == "pr_opened"

    def test_repro_broken_recorded_in_audit_when_true(self):
        """assert_repro_broken=True is stored in plan.audit['repro_broken']."""
        from ora.remediation_pipeline import run_pipeline
        plan = _make_plan()
        with patch("ora.config.settings.remediable_namespaces", ["ora-test"]), \
             patch("ora.tools.remediation_tools.create_sandbox", return_value="plan-abc-sandbox"), \
             patch("ora.tools.remediation_tools.apply_to_sandbox", side_effect=["ok", "applied"]), \
             patch("ora.tools.remediation_tools.wait_for_ready", return_value="ready"), \
             patch("ora.agents.verifier.assert_repro_broken", return_value=True), \
             patch("ora.agents.verifier.verify_sandbox",
                   return_value=(VerificationResult(healthy=True, confidence=0.95, reason="pods running"), {})), \
             patch("ora.agents.decision.decide",
                   return_value=(DecisionResult(action="promote", rationale="healthy", confidence=0.95), {})), \
             patch("ora.gitops.open_remediation_pr", return_value="/tmp/pr.md"), \
             patch("ora.remediation_pipeline._cleanup_sandbox"), \
             patch("ora.remediation.save_remediation"):
            result = _run(run_pipeline(plan))
        assert plan.audit.get("repro_broken") is True

    def test_repro_broken_recorded_in_audit_when_false(self):
        """assert_repro_broken=False is stored and pipeline continues (doesn't abort)."""
        from ora.remediation_pipeline import run_pipeline
        plan = _make_plan()
        with patch("ora.config.settings.remediable_namespaces", ["ora-test"]), \
             patch("ora.tools.remediation_tools.create_sandbox", return_value="plan-abc-sandbox"), \
             patch("ora.tools.remediation_tools.apply_to_sandbox", side_effect=["ok", "applied"]), \
             patch("ora.tools.remediation_tools.wait_for_ready", return_value="ready"), \
             patch("ora.agents.verifier.assert_repro_broken", return_value=False), \
             patch("ora.agents.verifier.verify_sandbox",
                   return_value=(VerificationResult(healthy=False, confidence=0.3, reason="ambiguous"), {})), \
             patch("ora.agents.decision.decide",
                   return_value=(DecisionResult(action="escalate", rationale="uncertain", confidence=0.4), {})), \
             patch("ora.remediation_pipeline._cleanup_sandbox"), \
             patch("ora.remediation.save_remediation"):
            result = _run(run_pipeline(plan))
        assert plan.audit.get("repro_broken") is False
        # Pipeline must continue (not abort early) — result is some terminal status
        assert result.action in ("escalated", "rolled_back", "pr_opened", "failed")

    def test_failed_keeps_sandbox_alive(self):
        """Unhandled exception in pipeline must NOT destroy the sandbox."""
        from ora.remediation_pipeline import run_pipeline
        plan = _make_plan()
        destroy_mock = MagicMock()
        with patch("ora.config.settings.remediable_namespaces", ["ora-test"]), \
             patch("ora.tools.remediation_tools.create_sandbox", return_value="plan-abc-sandbox"), \
             patch("ora.agents.verifier.assert_repro_broken", return_value=True), \
             patch("ora.tools.remediation_tools.apply_to_sandbox", side_effect=RuntimeError("unexpected crash")), \
             patch("ora.remediation_pipeline._cleanup_sandbox", destroy_mock), \
             patch("ora.remediation.save_remediation"):
            result = _run(run_pipeline(plan))
        assert result.action == "failed"
        # Sandbox must be kept alive — _cleanup_sandbox must NOT be called on failure
        destroy_mock.assert_not_called()

    def test_promote_audit_trail_populated(self):
        """On promote path, plan.audit contains the full structured evidence trail."""
        from ora.remediation_pipeline import run_pipeline
        plan = _make_plan()
        with patch("ora.config.settings.remediable_namespaces", ["ora-test"]), \
             patch("ora.tools.remediation_tools.create_sandbox", return_value="plan-abc-sandbox"), \
             patch("ora.tools.remediation_tools.apply_to_sandbox", side_effect=["ok", "applied"]), \
             patch("ora.tools.remediation_tools.wait_for_ready", return_value="ready"), \
             patch("ora.agents.verifier.assert_repro_broken", return_value=True), \
             patch("ora.agents.verifier.verify_sandbox",
                   return_value=(VerificationResult(healthy=True, confidence=0.95, reason="pods running"), {})), \
             patch("ora.agents.decision.decide",
                   return_value=(DecisionResult(action="promote", rationale="healthy", confidence=0.95), {})), \
             patch("ora.gitops.open_remediation_pr", return_value="/tmp/audit-pr.md"), \
             patch("ora.remediation_pipeline._cleanup_sandbox"), \
             patch("ora.remediation.save_remediation"):
            result = _run(run_pipeline(plan))

        audit = plan.audit
        assert audit.get("alert_name") == "DemoAppDown"
        assert audit.get("repro_broken") is True
        assert isinstance(audit.get("verification"), dict)
        assert audit["verification"]["healthy"] is True
        assert isinstance(audit.get("decision"), dict)
        assert audit["decision"]["action"] == "promote"
        assert audit.get("pr_url") == "/tmp/audit-pr.md"
