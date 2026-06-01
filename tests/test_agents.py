"""Tests for ora/agents/verifier.py and ora/agents/decision.py."""
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).parent.parent))

import json
from unittest.mock import patch, MagicMock
from ora.agents.verifier import VerificationResult
from ora.agents.decision import DecisionResult, decide


# ── VerificationResult ─────────────────────────────────────────────────────

def test_verification_result_healthy():
    v = VerificationResult(healthy=True, confidence=0.95, reason="all pods running")
    assert v.healthy is True
    assert v.confidence == 0.95
    assert v.reason == "all pods running"


def test_verification_result_defaults():
    v = VerificationResult(healthy=False, confidence=0.1, reason="timeout")
    assert v.pod_status == ""
    assert v.metric_status == ""


# ── DecisionResult ──────────────────────────────────────────────────────────

def test_decision_result_fields():
    d = DecisionResult(action="promote", rationale="healthy", confidence=0.9)
    assert d.action == "promote"
    assert d.rationale == "healthy"
    assert d.confidence == 0.9


def test_decision_result_default_confidence():
    d = DecisionResult(action="rollback", rationale="failed")
    assert d.confidence == 1.0


# ── decide() ────────────────────────────────────────────────────────────────

def _mock_anthropic_response(payload: dict):
    """Mock a forced submit_decision tool_use response (new pattern)."""
    block = MagicMock()
    block.type = "tool_use"
    block.name = "submit_decision"
    block.input = payload
    mock_response = MagicMock()
    mock_response.content = [block]
    return mock_response


def test_decide_promote():
    verification = VerificationResult(healthy=True, confidence=0.95, reason="pods running, metric cleared")
    mock_resp = _mock_anthropic_response({"action": "promote", "rationale": "all clear", "confidence": 0.95})

    with patch("ora.agents.decision.anthropic.Anthropic") as MockClient:
        MockClient.return_value.messages.create.return_value = mock_resp
        result, _ = decide("ConfigMap restored in demo-app", verification)

    assert result.action == "promote"
    assert result.confidence == 0.95


def test_decide_rollback():
    verification = VerificationResult(healthy=False, confidence=0.2, reason="pods still crashing")
    mock_resp = _mock_anthropic_response({"action": "rollback", "rationale": "not recovered", "confidence": 0.9})

    with patch("ora.agents.decision.anthropic.Anthropic") as MockClient:
        MockClient.return_value.messages.create.return_value = mock_resp
        result, _ = decide("Apply ConfigMap", verification)

    assert result.action == "rollback"


def test_decide_no_tool_use_returns_escalate():
    verification = VerificationResult(healthy=False, confidence=0.5, reason="unclear")
    # response with only a text block (no submit_decision tool_use) → escalate
    block = MagicMock()
    block.type = "text"
    block.text = "this is not a tool call"
    mock_resp = MagicMock()
    mock_resp.content = [block]

    with patch("ora.agents.decision.anthropic.Anthropic") as MockClient:
        MockClient.return_value.messages.create.return_value = mock_resp
        result, _ = decide("some plan", verification)

    assert result.action == "escalate"
    assert "tool_use" in result.rationale.lower()


def test_decide_missing_action_defaults_escalate():
    verification = VerificationResult(healthy=True, confidence=0.7, reason="maybe ok")
    mock_resp = _mock_anthropic_response({"rationale": "no action field", "confidence": 0.5})

    with patch("ora.agents.decision.anthropic.Anthropic") as MockClient:
        MockClient.return_value.messages.create.return_value = mock_resp
        result, _ = decide("plan", verification)

    assert result.action == "escalate"


# ── tools registry sanity ────────────────────────────────────────────────────

def test_all_tool_handlers_registered():
    from ora.tools.registry import TOOL_HANDLERS
    import ora.tools  # noqa — trigger side effects
    expected = {
        "query_prometheus", "query_loki", "kubectl_get", "kubectl_describe",
        "kubectl_logs", "recent_commits", "recent_deploys", "read_runbook",
        "read_repo_file", "list_xrds", "get_claim",
        "check_operator_health", "get_ssv_cluster_status", "get_validator_performance",
    }
    for name in expected:
        assert name in TOOL_HANDLERS, f"missing handler: {name}"


def test_tool_handlers_are_callable():
    from ora.tools.registry import TOOL_HANDLERS
    import ora.tools  # noqa
    for name, fn in TOOL_HANDLERS.items():
        assert callable(fn), f"{name} handler is not callable"
