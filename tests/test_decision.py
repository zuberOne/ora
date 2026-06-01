"""Tests for ora/agents/decision.py — forced tool_use pattern."""
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).parent.parent))

from unittest.mock import patch, MagicMock
from ora.agents.verifier import VerificationResult
from ora.agents.decision import DecisionResult, decide


def _mock_anthropic_tool_response(action: str, rationale: str, confidence: float):
    """Create a mock response with a submit_decision tool_use block."""
    mock_tool_use = MagicMock()
    mock_tool_use.type = "tool_use"
    mock_tool_use.name = "submit_decision"
    mock_tool_use.input = {
        "action": action,
        "rationale": rationale,
        "confidence": confidence,
    }

    mock_response = MagicMock()
    mock_response.content = [mock_tool_use]
    return mock_response


def _mock_anthropic_text_response(text: str):
    """Create a mock response with only text (no tool_use)."""
    mock_text = MagicMock()
    mock_text.type = "text"
    mock_text.text = text

    mock_response = MagicMock()
    mock_response.content = [mock_text]
    return mock_response


# ── Test submit_decision tool_use block parsing ──────────────────────────────

def test_decide_promote():
    """Tool response with action=promote and normal confidence."""
    verification = VerificationResult(healthy=True, confidence=0.95, reason="pods running, metric cleared")
    mock_resp = _mock_anthropic_tool_response("promote", "all clear", 0.95)

    with patch("ora.agents.decision.anthropic.Anthropic") as MockClient:
        MockClient.return_value.messages.create.return_value = mock_resp
        result, _ = decide("ConfigMap restored in demo-app", verification)

    assert result.action == "promote"
    assert result.rationale == "all clear"
    assert result.confidence == 0.95


def test_decide_rollback():
    """Tool response with action=rollback."""
    verification = VerificationResult(healthy=False, confidence=0.2, reason="pods still crashing")
    mock_resp = _mock_anthropic_tool_response("rollback", "not recovered", 0.9)

    with patch("ora.agents.decision.anthropic.Anthropic") as MockClient:
        MockClient.return_value.messages.create.return_value = mock_resp
        result, _ = decide("Apply ConfigMap", verification)

    assert result.action == "rollback"
    assert result.rationale == "not recovered"
    assert result.confidence == 0.9


def test_decide_escalate():
    """Tool response with action=escalate."""
    verification = VerificationResult(healthy=True, confidence=0.7, reason="maybe ok")
    mock_resp = _mock_anthropic_tool_response("escalate", "ambiguous", 0.5)

    with patch("ora.agents.decision.anthropic.Anthropic") as MockClient:
        MockClient.return_value.messages.create.return_value = mock_resp
        result, _ = decide("plan", verification)

    assert result.action == "escalate"
    assert result.rationale == "ambiguous"
    assert result.confidence == 0.5


# ── Test confidence clamping ──────────────────────────────────────────────────

def test_decide_confidence_above_max_clamped_to_one():
    """Confidence 1.7 should be clamped to 1.0."""
    verification = VerificationResult(healthy=True, confidence=0.9, reason="good")
    mock_resp = _mock_anthropic_tool_response("promote", "very sure", 1.7)

    with patch("ora.agents.decision.anthropic.Anthropic") as MockClient:
        MockClient.return_value.messages.create.return_value = mock_resp
        result, _ = decide("plan", verification)

    assert result.action == "promote"
    assert result.confidence == 1.0, "confidence should be clamped to 1.0"


def test_decide_confidence_below_min_clamped_to_zero():
    """Confidence -0.5 should be clamped to 0.0."""
    verification = VerificationResult(healthy=False, confidence=0.1, reason="bad")
    mock_resp = _mock_anthropic_tool_response("rollback", "very unsure", -0.5)

    with patch("ora.agents.decision.anthropic.Anthropic") as MockClient:
        MockClient.return_value.messages.create.return_value = mock_resp
        result, _ = decide("plan", verification)

    assert result.action == "rollback"
    assert result.confidence == 0.0, "confidence should be clamped to 0.0"


def test_decide_confidence_at_boundaries():
    """Test exact boundary values 0.0 and 1.0."""
    verification = VerificationResult(healthy=True, confidence=0.5, reason="neutral")

    mock_resp = _mock_anthropic_tool_response("promote", "at max", 1.0)
    with patch("ora.agents.decision.anthropic.Anthropic") as MockClient:
        MockClient.return_value.messages.create.return_value = mock_resp
        result, _ = decide("plan", verification)
    assert result.confidence == 1.0

    mock_resp = _mock_anthropic_tool_response("promote", "at min", 0.0)
    with patch("ora.agents.decision.anthropic.Anthropic") as MockClient:
        MockClient.return_value.messages.create.return_value = mock_resp
        result, _ = decide("plan", verification)
    assert result.confidence == 0.0


# ── Test tool_use missing ──────────────────────────────────────────────────────

def test_decide_no_tool_use_block_fallback():
    """Response with no tool_use block should return escalate with confidence 0.0."""
    verification = VerificationResult(healthy=True, confidence=0.5, reason="neutral")
    mock_resp = _mock_anthropic_text_response("some text but no tool call")

    with patch("ora.agents.decision.anthropic.Anthropic") as MockClient:
        MockClient.return_value.messages.create.return_value = mock_resp
        result, _ = decide("plan", verification)

    assert result.action == "escalate"
    assert result.confidence == 0.0
    assert "tool_use" in result.rationale.lower()


# ── Test unknown/invalid action ──────────────────────────────────────────────────

def test_decide_unknown_action_becomes_escalate():
    """Unknown action value like 'frobnicate' should become 'escalate'."""
    verification = VerificationResult(healthy=True, confidence=0.7, reason="ok")
    mock_resp = _mock_anthropic_tool_response("frobnicate", "something weird", 0.5)

    with patch("ora.agents.decision.anthropic.Anthropic") as MockClient:
        MockClient.return_value.messages.create.return_value = mock_resp
        result, _ = decide("plan", verification)

    assert result.action == "escalate", "unknown action should fall back to escalate"
    assert result.rationale == "something weird"


def test_decide_invalid_action_case_sensitive():
    """Action values are case-sensitive: 'Promote' should become 'escalate'."""
    verification = VerificationResult(healthy=True, confidence=0.7, reason="ok")
    mock_resp = _mock_anthropic_tool_response("Promote", "wrong case", 0.5)

    with patch("ora.agents.decision.anthropic.Anthropic") as MockClient:
        MockClient.return_value.messages.create.return_value = mock_resp
        result, _ = decide("plan", verification)

    assert result.action == "escalate", "case mismatch should fall back to escalate"


# ── Test non-numeric confidence ──────────────────────────────────────────────────

def test_decide_non_numeric_confidence_defaults_to_half():
    """Non-numeric confidence like 'high' should default to 0.5."""
    verification = VerificationResult(healthy=True, confidence=0.7, reason="ok")
    mock_resp = _mock_anthropic_tool_response("promote", "some reason", "high")

    with patch("ora.agents.decision.anthropic.Anthropic") as MockClient:
        MockClient.return_value.messages.create.return_value = mock_resp
        result, _ = decide("plan", verification)

    assert result.action == "promote"
    assert result.confidence == 0.5, "non-numeric confidence should default to 0.5"


def test_decide_none_confidence_defaults_to_half():
    """Missing confidence key should default to 0.5."""
    verification = VerificationResult(healthy=True, confidence=0.7, reason="ok")

    # Mock without confidence in the input
    mock_tool_use = MagicMock()
    mock_tool_use.type = "tool_use"
    mock_tool_use.name = "submit_decision"
    mock_tool_use.input = {
        "action": "promote",
        "rationale": "some reason",
    }
    mock_response = MagicMock()
    mock_response.content = [mock_tool_use]

    with patch("ora.agents.decision.anthropic.Anthropic") as MockClient:
        MockClient.return_value.messages.create.return_value = mock_response
        result, _ = decide("plan", verification)

    assert result.action == "promote"
    assert result.confidence == 0.5, "missing confidence should default to 0.5"


# ── Test exception handling ──────────────────────────────────────────────────────

def test_decide_api_exception_fallback():
    """API exception should return escalate with confidence 0.0."""
    verification = VerificationResult(healthy=True, confidence=0.5, reason="neutral")

    with patch("ora.agents.decision.anthropic.Anthropic") as MockClient:
        MockClient.return_value.messages.create.side_effect = Exception("API error")
        result, _ = decide("plan", verification)

    assert result.action == "escalate"
    assert result.confidence == 0.0
    assert "error" in result.rationale.lower()
