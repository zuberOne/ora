"""Tests for ora/agents/classifier.py."""
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).parent.parent))

from unittest.mock import patch, MagicMock
from ora.agents.classifier import Classification, classify, _FAIL_OPEN
from ora.config import settings


def _mock_classification_response(payload: dict):
    """Build a mock forced submit_classification tool_use response."""
    block = MagicMock()
    block.type = "tool_use"
    block.name = "submit_classification"
    block.input = payload
    mock_response = MagicMock()
    mock_response.content = [block]
    mock_response.usage.input_tokens = 100
    mock_response.usage.output_tokens = 50
    mock_response.usage.cache_read_input_tokens = 0
    mock_response.usage.cache_creation_input_tokens = 0
    return mock_response


# ── 1. Happy path: mocked tool_use returns parsed Classification + usage dict ──

def test_classify_returns_classification_and_usage():
    alert = {"labels": {"alertname": "KubePodCrashLooping", "namespace": "prod"}}
    mock_resp = _mock_classification_response({
        "severity": "high",
        "category": "rollout",
        "should_triage": True,
        "rationale": "pod is crash-looping in prod",
    })

    with patch("ora.agents.classifier.anthropic.Anthropic") as MockClient:
        MockClient.return_value.messages.create.return_value = mock_resp
        result, usage = classify(alert)

    assert isinstance(result, Classification)
    assert result.severity == "high"
    assert result.category == "rollout"
    assert result.should_triage is True
    assert "crash" in result.rationale.lower()

    # usage dict must have the four token keys
    assert "input_tokens" in usage
    assert "output_tokens" in usage
    assert "cache_read_tokens" in usage
    assert "cache_write_tokens" in usage
    assert usage["input_tokens"] == 100
    assert usage["output_tokens"] == 50
    assert "cost_usd" in usage
    assert usage["cost_usd"] >= 0


def test_classify_noise_alert():
    alert = {"labels": {"alertname": "Watchdog"}}
    mock_resp = _mock_classification_response({
        "severity": "noise",
        "category": "other",
        "should_triage": False,
        "rationale": "Watchdog heartbeat — not actionable",
    })

    with patch("ora.agents.classifier.anthropic.Anthropic") as MockClient:
        MockClient.return_value.messages.create.return_value = mock_resp
        result, _ = classify(alert)

    assert result.severity == "noise"
    assert result.should_triage is False


# ── 2. Fail-open: exception → default Classification with should_triage=True ──

def test_classify_fails_open_on_api_exception():
    alert = {"labels": {"alertname": "NodeNotReady"}}

    with patch("ora.agents.classifier.anthropic.Anthropic") as MockClient:
        MockClient.return_value.messages.create.side_effect = RuntimeError("network error")
        result, usage = classify(alert)

    assert result.should_triage is True
    assert result.severity == "high"
    assert result.category == "other"
    assert "classifier failed" in result.rationale
    # usage dict should still be present (zeroed out)
    assert usage["input_tokens"] == 0
    assert usage["output_tokens"] == 0


def test_classify_fails_open_on_missing_tool_use():
    """Response with no submit_classification block → fail open."""
    alert = {"labels": {"alertname": "HighMemory"}}
    text_block = MagicMock()
    text_block.type = "text"
    text_block.text = "I cannot classify this"
    mock_resp = MagicMock()
    mock_resp.content = [text_block]
    mock_resp.usage.input_tokens = 10
    mock_resp.usage.output_tokens = 5
    mock_resp.usage.cache_read_input_tokens = 0
    mock_resp.usage.cache_creation_input_tokens = 0

    with patch("ora.agents.classifier.anthropic.Anthropic") as MockClient:
        MockClient.return_value.messages.create.return_value = mock_resp
        result, _ = classify(alert)

    assert result.should_triage is True
    assert result.severity == "high"


# ── 3. classify() uses settings.classifier_model ──────────────────────────────

def test_classify_uses_settings_classifier_model():
    alert = {"labels": {"alertname": "KubeNodeUnreachable"}}
    mock_resp = _mock_classification_response({
        "severity": "critical",
        "category": "node",
        "should_triage": True,
        "rationale": "node unreachable",
    })

    with patch("ora.agents.classifier.anthropic.Anthropic") as MockClient:
        mock_create = MockClient.return_value.messages.create
        mock_create.return_value = mock_resp
        classify(alert)

    assert mock_create.call_args is not None
    model_used = mock_create.call_args.kwargs.get("model")
    assert model_used == settings.classifier_model, (
        f"Expected model={settings.classifier_model!r}, got {model_used!r}"
    )


# ── 4. Invalid severity enum is coerced to "high" ────────────────────────────

def test_classify_invalid_severity_coerced():
    alert = {"labels": {"alertname": "WeirdAlert"}}
    mock_resp = _mock_classification_response({
        "severity": "UNKNOWN_VALUE",
        "category": "other",
        "should_triage": True,
        "rationale": "not sure",
    })

    with patch("ora.agents.classifier.anthropic.Anthropic") as MockClient:
        MockClient.return_value.messages.create.return_value = mock_resp
        result, _ = classify(alert)

    assert result.severity == "high"
