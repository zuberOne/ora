"""Tests for ora/remediation_pipeline.py."""
import sys, asyncio
from pathlib import Path
sys.path.insert(0, str(Path(__file__).parent.parent))

from dataclasses import dataclass
from unittest.mock import patch, MagicMock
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
    def _patches(self):
        return {
            "create_sandbox": patch("ora.tools.remediation_tools.create_sandbox", return_value="plan-abc-sandbox"),
            "apply_dry":      patch("ora.tools.remediation_tools.apply_to_sandbox", side_effect=["ok", "applied"]),
            "wait":           patch("ora.tools.remediation_tools.wait_for_ready", return_value="ready"),
            "verify":         patch("ora.agents.verifier.verify_sandbox",
                                    return_value=VerificationResult(healthy=True, confidence=0.95, reason="pods running")),
            "decide":         patch("ora.agents.decision.decide",
                                    return_value=DecisionResult(action="promote", rationale="healthy", confidence=0.95)),
            "destroy":        patch("ora.remediation_pipeline._cleanup_sandbox"),
            "save":           patch("ora.remediation.save_remediation"),
        }

    def test_promote_path(self):
        from contextlib import ExitStack
        from ora.remediation_pipeline import run_pipeline
        plan = _make_plan()
        with ExitStack() as stack:
            stack.enter_context(patch("ora.tools.remediation_tools.create_sandbox", return_value="plan-abc-sandbox"))
            stack.enter_context(patch("ora.tools.remediation_tools.apply_to_sandbox", side_effect=["ok", "applied", "promoted"]))
            stack.enter_context(patch("ora.tools.remediation_tools.wait_for_ready", return_value="ready"))
            stack.enter_context(patch("ora.agents.verifier.verify_sandbox",
                return_value=VerificationResult(healthy=True, confidence=0.95, reason="pods running")))
            stack.enter_context(patch("ora.agents.decision.decide",
                return_value=DecisionResult(action="promote", rationale="healthy", confidence=0.95)))
            stack.enter_context(patch("ora.remediation_pipeline._cleanup_sandbox"))
            stack.enter_context(patch("ora.remediation.save_remediation"))
            result = _run(run_pipeline(plan))
        assert result.action == "promoted"
        assert result.verification_healthy is True
        assert "healthy" in result.decision_rationale

    def test_rollback_path(self):
        plan = _make_plan()
        with patch("ora.tools.remediation_tools.create_sandbox", return_value="plan-abc-sandbox"), \
             patch("ora.tools.remediation_tools.apply_to_sandbox", side_effect=["ok", "applied", "n/a"]), \
             patch("ora.tools.remediation_tools.wait_for_ready", return_value="timeout"), \
             patch("ora.agents.verifier.verify_sandbox",
                   return_value=VerificationResult(healthy=False, confidence=0.1, reason="pods not ready")), \
             patch("ora.agents.decision.decide",
                   return_value=DecisionResult(action="rollback", rationale="not recovered", confidence=0.9)), \
             patch("ora.remediation_pipeline._cleanup_sandbox"), \
             patch("ora.remediation.save_remediation"):
            result = _run(__import__("ora.remediation_pipeline", fromlist=["run_pipeline"]).run_pipeline(plan))
        assert result.action == "rolled_back"

    def test_dry_run_failure_returns_failed(self):
        plan = _make_plan()
        with patch("ora.tools.remediation_tools.create_sandbox", return_value="plan-abc-sandbox"), \
             patch("ora.tools.remediation_tools.apply_to_sandbox", return_value="Error: invalid manifest"), \
             patch("ora.remediation_pipeline._cleanup_sandbox"), \
             patch("ora.remediation.save_remediation"):
            result = _run(__import__("ora.remediation_pipeline", fromlist=["run_pipeline"]).run_pipeline(plan))
        assert result.action == "failed"
        assert "dry-run failed" in result.error

    def test_sandbox_creation_failure_returns_failed(self):
        plan = _make_plan()
        with patch("ora.tools.remediation_tools.create_sandbox", return_value="kubectl apply error: forbidden"), \
             patch("ora.remediation.save_remediation"):
            result = _run(__import__("ora.remediation_pipeline", fromlist=["run_pipeline"]).run_pipeline(plan))
        assert result.action == "failed"
        assert "sandbox creation failed" in result.error

    def test_escalate_keeps_sandbox_alive(self):
        plan = _make_plan()
        destroy_mock = MagicMock()
        with patch("ora.tools.remediation_tools.create_sandbox", return_value="plan-abc-sandbox"), \
             patch("ora.tools.remediation_tools.apply_to_sandbox", side_effect=["ok", "applied", "n/a"]), \
             patch("ora.tools.remediation_tools.wait_for_ready", return_value="ready"), \
             patch("ora.agents.verifier.verify_sandbox",
                   return_value=VerificationResult(healthy=True, confidence=0.5, reason="ambiguous")), \
             patch("ora.agents.decision.decide",
                   return_value=DecisionResult(action="escalate", rationale="needs human review", confidence=0.5)), \
             patch("ora.remediation_pipeline._cleanup_sandbox", destroy_mock), \
             patch("ora.remediation.save_remediation"):
            result = _run(__import__("ora.remediation_pipeline", fromlist=["run_pipeline"]).run_pipeline(plan))
        assert result.action == "escalated"
        destroy_mock.assert_not_called()
