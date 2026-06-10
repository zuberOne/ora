"""Tests for ora/slack.py — Slack notification helpers."""

import json
import logging
from unittest.mock import MagicMock, patch

import httpx
import pytest

import ora.config as cfg_mod
from ora.slack import post_to_slack, post_pipeline_update, _report_link


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

FIRING_PAYLOAD = {
    "status": "firing",
    "commonLabels": {"alertname": "HighCPU"},
}

RESOLVED_PAYLOAD = {
    "status": "resolved",
    "commonLabels": {"alertname": "HighCPU"},
}

FULL_REPORT = {
    "probable_cause": "CPU spike caused by runaway process",
    "confidence": "high",
    "evidence": [
        {"observation": "CPU at 99%", "source": "prometheus"},
    ],
    "suggested_actions": ["Restart the pod", "Check for runaway processes"],
    "runbook_references": ["https://runbooks.example.com/cpu"],
    "recent_changes_in_blast_radius": ["Deployed v1.2.3 at 10:00"],
}

WEBHOOK_URL = "https://hooks.slack.com/services/TEST"


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _mock_response(status_code: int = 200) -> MagicMock:
    resp = MagicMock()
    resp.status_code = status_code
    resp.raise_for_status = MagicMock()
    return resp


# ---------------------------------------------------------------------------
# 1. Full triage message block structure
# ---------------------------------------------------------------------------

class TestPostToSlackFullTriage:
    def test_sends_header_block(self, monkeypatch):
        monkeypatch.setattr(cfg_mod.settings, "slack_webhook_url", WEBHOOK_URL)
        monkeypatch.setattr(cfg_mod.settings, "public_base_url", "")
        mock_post = MagicMock(return_value=_mock_response())
        with patch("httpx.post", mock_post):
            post_to_slack(FIRING_PAYLOAD, FULL_REPORT)

        payload = mock_post.call_args[1]["json"]
        blocks = payload["blocks"]
        header = blocks[0]
        assert header["type"] == "header"
        assert "FIRING" in header["text"]["text"]
        assert "HighCPU" in header["text"]["text"]

    def test_sends_probable_cause_with_confidence(self, monkeypatch):
        monkeypatch.setattr(cfg_mod.settings, "slack_webhook_url", WEBHOOK_URL)
        monkeypatch.setattr(cfg_mod.settings, "public_base_url", "")
        mock_post = MagicMock(return_value=_mock_response())
        with patch("httpx.post", mock_post):
            post_to_slack(FIRING_PAYLOAD, FULL_REPORT)

        blocks = mock_post.call_args[1]["json"]["blocks"]
        cause_block = blocks[1]
        assert "Probable cause" in cause_block["text"]["text"]
        assert "high" in cause_block["text"]["text"]
        assert "CPU spike" in cause_block["text"]["text"]

    def test_evidence_block_present(self, monkeypatch):
        monkeypatch.setattr(cfg_mod.settings, "slack_webhook_url", WEBHOOK_URL)
        monkeypatch.setattr(cfg_mod.settings, "public_base_url", "")
        mock_post = MagicMock(return_value=_mock_response())
        with patch("httpx.post", mock_post):
            post_to_slack(FIRING_PAYLOAD, FULL_REPORT)

        texts = [
            b["text"]["text"]
            for b in mock_post.call_args[1]["json"]["blocks"]
            if b.get("type") == "section"
        ]
        assert any("Evidence" in t and "CPU at 99%" in t for t in texts)

    def test_suggested_actions_block_present(self, monkeypatch):
        monkeypatch.setattr(cfg_mod.settings, "slack_webhook_url", WEBHOOK_URL)
        monkeypatch.setattr(cfg_mod.settings, "public_base_url", "")
        mock_post = MagicMock(return_value=_mock_response())
        with patch("httpx.post", mock_post):
            post_to_slack(FIRING_PAYLOAD, FULL_REPORT)

        texts = [
            b["text"]["text"]
            for b in mock_post.call_args[1]["json"]["blocks"]
            if b.get("type") == "section"
        ]
        assert any("Suggested actions" in t and "Restart the pod" in t for t in texts)

    def test_runbooks_in_context_block(self, monkeypatch):
        monkeypatch.setattr(cfg_mod.settings, "slack_webhook_url", WEBHOOK_URL)
        monkeypatch.setattr(cfg_mod.settings, "public_base_url", "")
        mock_post = MagicMock(return_value=_mock_response())
        with patch("httpx.post", mock_post):
            post_to_slack(FIRING_PAYLOAD, FULL_REPORT)

        context_blocks = [
            b for b in mock_post.call_args[1]["json"]["blocks"]
            if b.get("type") == "context"
        ]
        all_context_text = " ".join(
            e["text"] for b in context_blocks for e in b.get("elements", [])
        )
        assert "runbooks.example.com" in all_context_text

    def test_recent_changes_block_inserted(self, monkeypatch):
        monkeypatch.setattr(cfg_mod.settings, "slack_webhook_url", WEBHOOK_URL)
        monkeypatch.setattr(cfg_mod.settings, "public_base_url", "")
        mock_post = MagicMock(return_value=_mock_response())
        with patch("httpx.post", mock_post):
            post_to_slack(FIRING_PAYLOAD, FULL_REPORT)

        texts = [
            b["text"]["text"]
            for b in mock_post.call_args[1]["json"]["blocks"]
            if b.get("type") == "section"
        ]
        assert any("Recent changes" in t and "Deployed v1.2.3" in t for t in texts)

    def test_error_report_sends_warning_text(self, monkeypatch):
        monkeypatch.setattr(cfg_mod.settings, "slack_webhook_url", WEBHOOK_URL)
        monkeypatch.setattr(cfg_mod.settings, "public_base_url", "")
        mock_post = MagicMock(return_value=_mock_response())
        with patch("httpx.post", mock_post):
            post_to_slack(FIRING_PAYLOAD, {"error": "triage exploded"})

        payload = mock_post.call_args[1]["json"]
        assert "text" in payload
        assert "triage exploded" in payload["text"]
        assert ":warning:" in payload["text"]


# ---------------------------------------------------------------------------
# 2. Resolved-alert compact path
# ---------------------------------------------------------------------------

class TestResolvedAlert:
    def test_resolved_sends_compact_text_not_blocks(self, monkeypatch):
        monkeypatch.setattr(cfg_mod.settings, "slack_webhook_url", WEBHOOK_URL)
        monkeypatch.setattr(cfg_mod.settings, "public_base_url", "")
        mock_post = MagicMock(return_value=_mock_response())
        with patch("httpx.post", mock_post):
            post_to_slack(RESOLVED_PAYLOAD, FULL_REPORT)

        payload = mock_post.call_args[1]["json"]
        assert "text" in payload
        assert "blocks" not in payload
        assert ":white_check_mark:" in payload["text"]
        assert "RESOLVED" in payload["text"]
        assert "HighCPU" in payload["text"]

    def test_resolved_no_link_when_no_base_url(self, monkeypatch):
        monkeypatch.setattr(cfg_mod.settings, "slack_webhook_url", WEBHOOK_URL)
        monkeypatch.setattr(cfg_mod.settings, "public_base_url", "")
        mock_post = MagicMock(return_value=_mock_response())
        with patch("httpx.post", mock_post):
            post_to_slack(RESOLVED_PAYLOAD, FULL_REPORT, report_id="2024-01-01_HighCPU.json")

        payload = mock_post.call_args[1]["json"]
        assert "View full report" not in payload["text"]

    def test_resolved_link_present_when_base_url_set(self, monkeypatch):
        monkeypatch.setattr(cfg_mod.settings, "slack_webhook_url", WEBHOOK_URL)
        monkeypatch.setattr(cfg_mod.settings, "public_base_url", "https://ora.example.com")
        mock_post = MagicMock(return_value=_mock_response())
        with patch("httpx.post", mock_post):
            post_to_slack(RESOLVED_PAYLOAD, FULL_REPORT, report_id="2024-01-01_HighCPU.json")

        payload = mock_post.call_args[1]["json"]
        assert "View full report" in payload["text"]
        assert "https://ora.example.com/reports/2024-01-01_HighCPU.json" in payload["text"]


# ---------------------------------------------------------------------------
# 3. Deep-link present when public_base_url set, absent when empty
# ---------------------------------------------------------------------------

class TestDeepLink:
    def test_deep_link_appended_when_base_url_and_report_id(self, monkeypatch):
        monkeypatch.setattr(cfg_mod.settings, "slack_webhook_url", WEBHOOK_URL)
        monkeypatch.setattr(cfg_mod.settings, "public_base_url", "https://ora.example.com/")
        mock_post = MagicMock(return_value=_mock_response())
        with patch("httpx.post", mock_post):
            post_to_slack(FIRING_PAYLOAD, FULL_REPORT, report_id="2024-01-01_HighCPU.json")

        blocks = mock_post.call_args[1]["json"]["blocks"]
        context_blocks = [b for b in blocks if b.get("type") == "context"]
        all_text = " ".join(
            e["text"] for b in context_blocks for e in b.get("elements", [])
        )
        assert "https://ora.example.com/reports/2024-01-01_HighCPU.json" in all_text
        assert "View full report" in all_text

    def test_deep_link_absent_when_no_base_url(self, monkeypatch):
        monkeypatch.setattr(cfg_mod.settings, "slack_webhook_url", WEBHOOK_URL)
        monkeypatch.setattr(cfg_mod.settings, "public_base_url", "")
        mock_post = MagicMock(return_value=_mock_response())
        with patch("httpx.post", mock_post):
            post_to_slack(FIRING_PAYLOAD, FULL_REPORT, report_id="2024-01-01_HighCPU.json")

        blocks = mock_post.call_args[1]["json"]["blocks"]
        all_block_text = json.dumps(blocks)
        assert "View full report" not in all_block_text

    def test_deep_link_absent_when_no_report_id(self, monkeypatch):
        monkeypatch.setattr(cfg_mod.settings, "slack_webhook_url", WEBHOOK_URL)
        monkeypatch.setattr(cfg_mod.settings, "public_base_url", "https://ora.example.com")
        mock_post = MagicMock(return_value=_mock_response())
        with patch("httpx.post", mock_post):
            post_to_slack(FIRING_PAYLOAD, FULL_REPORT)  # no report_id

        blocks = mock_post.call_args[1]["json"]["blocks"]
        all_block_text = json.dumps(blocks)
        assert "View full report" not in all_block_text

    def test_report_link_strips_trailing_slash(self, monkeypatch):
        monkeypatch.setattr(cfg_mod.settings, "public_base_url", "https://ora.example.com/")
        link = _report_link("myreport.json")
        assert link == "https://ora.example.com/reports/myreport.json"

    def test_report_link_none_when_no_base_url(self, monkeypatch):
        monkeypatch.setattr(cfg_mod.settings, "public_base_url", "")
        assert _report_link("myreport.json") is None


# ---------------------------------------------------------------------------
# 4. post_pipeline_update known stage payload
# ---------------------------------------------------------------------------

class TestPostPipelineUpdate:
    def test_known_stage_sandbox_ready(self, monkeypatch):
        monkeypatch.setattr(cfg_mod.settings, "slack_webhook_url", WEBHOOK_URL)
        monkeypatch.setattr(cfg_mod.settings, "public_base_url", "")
        mock_post = MagicMock(return_value=_mock_response())
        with patch("httpx.post", mock_post):
            post_pipeline_update("plan-abc-123", "sandbox_ready")

        blocks = mock_post.call_args[1]["json"]["blocks"]
        assert blocks[0]["type"] == "section"
        text = blocks[0]["text"]["text"]
        assert "plan-abc-123" in text
        assert ":package:" in text
        assert "Sandbox ready" in text

    def test_known_stage_verification_failed(self, monkeypatch):
        monkeypatch.setattr(cfg_mod.settings, "slack_webhook_url", WEBHOOK_URL)
        monkeypatch.setattr(cfg_mod.settings, "public_base_url", "")
        mock_post = MagicMock(return_value=_mock_response())
        with patch("httpx.post", mock_post):
            post_pipeline_update("plan-xyz", "verification_failed", detail="3/5 pods unhealthy")

        text = mock_post.call_args[1]["json"]["blocks"][0]["text"]["text"]
        assert ":x:" in text
        assert "Verification failed" in text
        assert "3/5 pods unhealthy" in text

    def test_detail_line_appended(self, monkeypatch):
        monkeypatch.setattr(cfg_mod.settings, "slack_webhook_url", WEBHOOK_URL)
        monkeypatch.setattr(cfg_mod.settings, "public_base_url", "")
        mock_post = MagicMock(return_value=_mock_response())
        with patch("httpx.post", mock_post):
            post_pipeline_update("plan-1", "applied", detail="applied 2 resources")

        text = mock_post.call_args[1]["json"]["blocks"][0]["text"]["text"]
        assert "applied 2 resources" in text

    def test_deep_link_in_pipeline_update(self, monkeypatch):
        monkeypatch.setattr(cfg_mod.settings, "slack_webhook_url", WEBHOOK_URL)
        monkeypatch.setattr(cfg_mod.settings, "public_base_url", "https://ora.example.com")
        mock_post = MagicMock(return_value=_mock_response())
        with patch("httpx.post", mock_post):
            post_pipeline_update("plan-1", "verified", report_id="2024-01-01_Alert.json")

        blocks = mock_post.call_args[1]["json"]["blocks"]
        assert len(blocks) == 2
        context_text = blocks[1]["elements"][0]["text"]
        assert "https://ora.example.com/reports/2024-01-01_Alert.json" in context_text
        assert "View full report" in context_text

    def test_all_known_stages_have_non_empty_emoji_and_label(self, monkeypatch):
        monkeypatch.setattr(cfg_mod.settings, "slack_webhook_url", WEBHOOK_URL)
        monkeypatch.setattr(cfg_mod.settings, "public_base_url", "")
        known_stages = [
            "sandbox_ready", "applied", "verified", "verification_failed",
            "decision", "artifact_ready", "escalated", "approved", "blocked_shadow_mode",
        ]
        for stage in known_stages:
            mock_post = MagicMock(return_value=_mock_response())
            with patch("httpx.post", mock_post):
                post_pipeline_update("plan-x", stage)
            text = mock_post.call_args[1]["json"]["blocks"][0]["text"]["text"]
            assert ":" in text, f"Stage {stage!r} has no emoji in text: {text!r}"
            assert "plan-x" in text


# ---------------------------------------------------------------------------
# 5. Unknown stage fallback
# ---------------------------------------------------------------------------

class TestUnknownStageFallback:
    def test_unknown_stage_uses_information_source_emoji(self, monkeypatch):
        monkeypatch.setattr(cfg_mod.settings, "slack_webhook_url", WEBHOOK_URL)
        monkeypatch.setattr(cfg_mod.settings, "public_base_url", "")
        mock_post = MagicMock(return_value=_mock_response())
        with patch("httpx.post", mock_post):
            post_pipeline_update("plan-x", "totally_unknown_stage")

        text = mock_post.call_args[1]["json"]["blocks"][0]["text"]["text"]
        assert ":information_source:" in text
        assert "totally_unknown_stage" in text


# ---------------------------------------------------------------------------
# 6. Webhook unset → no httpx call (stdout fallback)
# ---------------------------------------------------------------------------

class TestWebhookUnset:
    def test_no_httpx_call_when_webhook_empty_post_to_slack(self, monkeypatch):
        monkeypatch.setattr(cfg_mod.settings, "slack_webhook_url", "")
        with patch("httpx.post") as mock_post:
            post_to_slack(FIRING_PAYLOAD, FULL_REPORT)
        mock_post.assert_not_called()

    def test_no_httpx_call_when_webhook_empty_pipeline_update(self, monkeypatch):
        monkeypatch.setattr(cfg_mod.settings, "slack_webhook_url", "")
        with patch("httpx.post") as mock_post:
            post_pipeline_update("plan-1", "applied")
        mock_post.assert_not_called()

    def test_stdout_fallback_logs_payload(self, monkeypatch, caplog):
        monkeypatch.setattr(cfg_mod.settings, "slack_webhook_url", "")
        monkeypatch.setattr(cfg_mod.settings, "public_base_url", "")
        with caplog.at_level(logging.INFO, logger="ora.slack"):
            post_to_slack(FIRING_PAYLOAD, FULL_REPORT)
        assert any("SLACK (stdout fallback)" in r.message for r in caplog.records)


# ---------------------------------------------------------------------------
# 7. httpx exception swallowed — no raise
# ---------------------------------------------------------------------------

class TestExceptionSwallowed:
    def test_httpx_error_does_not_propagate_post_to_slack(self, monkeypatch):
        monkeypatch.setattr(cfg_mod.settings, "slack_webhook_url", WEBHOOK_URL)
        monkeypatch.setattr(cfg_mod.settings, "public_base_url", "")
        with patch("httpx.post", side_effect=httpx.ConnectError("connection refused")):
            # Must not raise
            post_to_slack(FIRING_PAYLOAD, FULL_REPORT)

    def test_httpx_error_does_not_propagate_pipeline_update(self, monkeypatch):
        monkeypatch.setattr(cfg_mod.settings, "slack_webhook_url", WEBHOOK_URL)
        monkeypatch.setattr(cfg_mod.settings, "public_base_url", "")
        with patch("httpx.post", side_effect=httpx.ConnectError("connection refused")):
            # Must not raise
            post_pipeline_update("plan-1", "sandbox_ready")

    def test_httpx_timeout_does_not_propagate(self, monkeypatch):
        monkeypatch.setattr(cfg_mod.settings, "slack_webhook_url", WEBHOOK_URL)
        monkeypatch.setattr(cfg_mod.settings, "public_base_url", "")
        with patch("httpx.post", side_effect=httpx.TimeoutException("timed out")):
            post_to_slack(FIRING_PAYLOAD, FULL_REPORT)

    def test_exception_is_logged(self, monkeypatch, caplog):
        monkeypatch.setattr(cfg_mod.settings, "slack_webhook_url", WEBHOOK_URL)
        monkeypatch.setattr(cfg_mod.settings, "public_base_url", "")
        with patch("httpx.post", side_effect=httpx.ConnectError("connection refused")):
            with caplog.at_level(logging.ERROR, logger="ora.slack"):
                post_to_slack(FIRING_PAYLOAD, FULL_REPORT)
        assert any("Failed to post to Slack" in r.message for r in caplog.records)
