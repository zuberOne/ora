"""Tests for ora/mailer.py — SMTP email notification helpers."""

import logging
from unittest.mock import MagicMock, patch

import ora.config as cfg_mod
from ora.mailer import email_report, email_pipeline_update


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


def _configure(monkeypatch, **overrides):
    base = {
        "smtp_host": "smtp.example.com",
        "smtp_port": 587,
        "smtp_starttls": True,
        "smtp_username": "",
        "smtp_password": "",
        "email_from": "ora@example.com",
        "email_to": ["oncall@example.com"],
        "public_base_url": "",
    }
    base.update(overrides)
    for key, value in base.items():
        monkeypatch.setattr(cfg_mod.settings, key, value)


def _sent_message(mock_smtp):
    smtp_instance = mock_smtp.return_value.__enter__.return_value
    return smtp_instance.send_message.call_args[0][0]


class TestEmailDisabled:
    def test_no_smtp_when_host_unset(self, monkeypatch):
        _configure(monkeypatch, smtp_host="")
        with patch("smtplib.SMTP") as mock_smtp:
            email_report(FIRING_PAYLOAD, FULL_REPORT)
        mock_smtp.assert_not_called()

    def test_no_smtp_when_recipients_unset(self, monkeypatch):
        _configure(monkeypatch, email_to=[])
        with patch("smtplib.SMTP") as mock_smtp:
            email_pipeline_update("plan-1", "applied")
        mock_smtp.assert_not_called()

    def test_stdout_fallback_logs(self, monkeypatch, caplog):
        _configure(monkeypatch, smtp_host="")
        with caplog.at_level(logging.INFO, logger="ora.mailer"):
            email_report(FIRING_PAYLOAD, FULL_REPORT)
        assert any("EMAIL (stdout fallback)" in r.message for r in caplog.records)


class TestEmailReport:
    def test_firing_subject_and_body(self, monkeypatch):
        _configure(monkeypatch)
        with patch("smtplib.SMTP") as mock_smtp:
            email_report(FIRING_PAYLOAD, FULL_REPORT)
        msg = _sent_message(mock_smtp)
        assert "FIRING" in msg["Subject"]
        assert "HighCPU" in msg["Subject"]
        body = msg.get_content()
        assert "CPU spike caused by runaway process" in body
        assert "CPU at 99%" in body
        assert "Restart the pod" in body
        assert "Deployed v1.2.3" in body
        assert "runbooks.example.com" in body

    def test_recipients_and_sender(self, monkeypatch):
        _configure(monkeypatch, email_to=["a@example.com", "b@example.com"])
        with patch("smtplib.SMTP") as mock_smtp:
            email_report(FIRING_PAYLOAD, FULL_REPORT)
        msg = _sent_message(mock_smtp)
        assert msg["From"] == "ora@example.com"
        assert msg["To"] == "a@example.com, b@example.com"

    def test_resolved_compact(self, monkeypatch):
        _configure(monkeypatch)
        with patch("smtplib.SMTP") as mock_smtp:
            email_report(RESOLVED_PAYLOAD, FULL_REPORT)
        msg = _sent_message(mock_smtp)
        assert "RESOLVED" in msg["Subject"]
        assert "Probable cause" not in msg.get_content()

    def test_error_report(self, monkeypatch):
        _configure(monkeypatch)
        with patch("smtplib.SMTP") as mock_smtp:
            email_report(FIRING_PAYLOAD, {"error": "triage exploded"})
        msg = _sent_message(mock_smtp)
        assert "ERROR" in msg["Subject"]
        assert "triage exploded" in msg.get_content()

    def test_deep_link_when_base_url_set(self, monkeypatch):
        _configure(monkeypatch, public_base_url="https://ora.example.com")
        with patch("smtplib.SMTP") as mock_smtp:
            email_report(FIRING_PAYLOAD, FULL_REPORT, report_id="2024-01-01_HighCPU.json")
        body = _sent_message(mock_smtp).get_content()
        assert "https://ora.example.com/reports/2024-01-01_HighCPU.json" in body


class TestEmailPipelineUpdate:
    def test_known_stage_label_and_detail(self, monkeypatch):
        _configure(monkeypatch)
        with patch("smtplib.SMTP") as mock_smtp:
            email_pipeline_update("plan-xyz", "verification_failed", detail="3/5 pods unhealthy")
        msg = _sent_message(mock_smtp)
        assert "plan-xyz" in msg["Subject"]
        assert "Verification failed" in msg["Subject"]
        assert "3/5 pods unhealthy" in msg.get_content()

    def test_unknown_stage_falls_back_to_raw(self, monkeypatch):
        _configure(monkeypatch)
        with patch("smtplib.SMTP") as mock_smtp:
            email_pipeline_update("plan-x", "totally_unknown_stage")
        assert "totally_unknown_stage" in _sent_message(mock_smtp)["Subject"]


class TestTransport:
    def test_starttls_and_login_used_when_configured(self, monkeypatch):
        _configure(monkeypatch, smtp_username="ora", smtp_password="pw")
        with patch("smtplib.SMTP") as mock_smtp:
            email_pipeline_update("plan-1", "applied")
        smtp_instance = mock_smtp.return_value.__enter__.return_value
        smtp_instance.starttls.assert_called_once()
        smtp_instance.login.assert_called_once_with("ora", "pw")

    def test_no_starttls_when_disabled(self, monkeypatch):
        _configure(monkeypatch, smtp_starttls=False)
        with patch("smtplib.SMTP") as mock_smtp:
            email_pipeline_update("plan-1", "applied")
        smtp_instance = mock_smtp.return_value.__enter__.return_value
        smtp_instance.starttls.assert_not_called()

    def test_smtp_error_does_not_propagate(self, monkeypatch, caplog):
        _configure(monkeypatch)
        with patch("smtplib.SMTP", side_effect=OSError("connection refused")):
            with caplog.at_level(logging.ERROR, logger="ora.mailer"):
                email_report(FIRING_PAYLOAD, FULL_REPORT)
        assert any("Failed to send email" in r.message for r in caplog.records)
