"""Tests for ora/redaction.py — the prod-safety log redaction gate."""

import pytest
from unittest.mock import patch


def _fresh_redact(source, namespace, workload, text, extra_patterns=None):
    """Import redact_logs with a clean compiled-pattern cache."""
    import ora.redaction as mod
    # Force re-compilation so monkeypatched settings take effect.
    mod._COMPILED = []
    from ora.redaction import redact_logs
    return redact_logs(source, namespace, workload, text)


# ---------------------------------------------------------------------------
# 1. Allowlisted source — body preserved
# ---------------------------------------------------------------------------

def test_allowlisted_source_body_preserved():
    text = "SELECT * FROM users WHERE id = 1\nINFO connection established"
    result = _fresh_redact("psql-primary-0", "default", "psql-primary", text)
    assert "SELECT * FROM users" in result
    assert "[redacted:" not in result


# ---------------------------------------------------------------------------
# 2. Non-allowlisted source — body replaced with summary, counts correct
# ---------------------------------------------------------------------------

def test_non_allowlisted_summary_with_counts():
    lines = (
        ["ERROR something broke"] * 3
        + ["WARN disk almost full"] * 2
        + ["INFO request handled"] * 10
        + ["plain line with no level"] * 5
    )
    text = "\n".join(lines)
    result = _fresh_redact("atlantic-api", "prod", "atlantic-api", text)

    assert "[redacted:" in result
    assert "atlantic-api" in result
    assert "ORA_LOG_ALLOWLIST" in result
    assert "20 lines" in result
    assert "3 ERROR" in result
    assert "2 WARN" in result
    assert "10 INFO" in result
    assert "5 other" in result
    # Raw log body must not appear
    assert "something broke" not in result
    assert "disk almost full" not in result


# ---------------------------------------------------------------------------
# 3. Allowlist match via namespace, not source
# ---------------------------------------------------------------------------

def test_allowlist_match_via_namespace():
    text = "INFO rabbitmq consumer started"
    result = _fresh_redact("some-pod", "rabbitmq", "some-workload", text)
    assert "consumer started" in result
    assert "[redacted:" not in result


def test_allowlist_match_via_workload():
    text = "INFO postgres backup done"
    result = _fresh_redact("backup-job-xyz", "default", "postgres-backup", text)
    assert "backup done" in result
    assert "[redacted:" not in result


# ---------------------------------------------------------------------------
# 4. Secret scrubbing on an ALLOWLISTED log
# ---------------------------------------------------------------------------

def test_secret_scrubbing_on_allowlisted_postgres_connstr():
    text = "connecting to postgres://myuser:s3cr3tpass@db.internal:5432/mydb"
    result = _fresh_redact("psql-primary", "default", "psql", text)
    assert "s3cr3tpass" not in result
    assert "[REDACTED-SECRET]" in result


def test_secret_scrubbing_bearer_token():
    text = "Authorization: Bearer eyJhbGciOiJSUzI1NiJ9.eyJzdWIiOiJ1c2VyIn0.signature_here_extra"
    result = _fresh_redact("psql-primary", "default", "psql", text)
    assert "eyJhbGciOiJSUzI1NiJ9" not in result
    assert "[REDACTED-SECRET]" in result


def test_secret_scrubbing_aws_key():
    text = "Using AWS key AKIAIOSFODNN7EXAMPLE for S3 access"
    result = _fresh_redact("psql-primary", "default", "psql", text)
    assert "AKIAIOSFODNN7EXAMPLE" not in result
    assert "[REDACTED-SECRET]" in result


def test_secret_scrubbing_github_token():
    text = "Cloning with token ghp_ABCDEFGHIJKLMNOPQRSTUVWXYZabcdef1234"
    result = _fresh_redact("psql-primary", "default", "psql", text)
    assert "ghp_ABCDEFGHIJKLMNOPQRSTUVWXYZabcdef1234" not in result
    assert "[REDACTED-SECRET]" in result


def test_secret_scrubbing_amqp_connstr():
    text = "amqp://guest:guest_password@rabbitmq.svc:5672/vhost"
    result = _fresh_redact("psql-primary", "default", "rabbitmq", text)
    assert "guest_password" not in result
    assert "[REDACTED-SECRET]" in result


# ---------------------------------------------------------------------------
# 5. Secret scrubbing applies even before non-allowlisted summary
# ---------------------------------------------------------------------------

def test_no_raw_secret_in_non_allowlisted_output():
    secret = "AKIAIOSFODNN7EXAMPLE"
    text = f"ERROR using key {secret} failed\nINFO retrying"
    result = _fresh_redact("unknown-app", "prod", "unknown-app", text)
    # Body is redacted wholesale, but secret must never appear
    assert secret not in result
    assert "[redacted:" in result


# ---------------------------------------------------------------------------
# 6. Extra redaction_patterns from settings are honoured
# ---------------------------------------------------------------------------

def test_extra_redaction_pattern_honoured(monkeypatch):
    import ora.config as cfg_mod
    import ora.redaction as mod

    monkeypatch.setattr(cfg_mod.settings, "redaction_patterns", [r"INTERNAL-TOKEN-\w+"])
    mod._COMPILED = []  # force recompile with new pattern

    text = "connecting to rabbitmq, token=INTERNAL-TOKEN-abc123 used"
    result = _fresh_redact("psql-primary", "default", "rabbitmq", text)
    assert "INTERNAL-TOKEN-abc123" not in result
    assert "[REDACTED-SECRET]" in result

    # Cleanup
    monkeypatch.setattr(cfg_mod.settings, "redaction_patterns", [])
    mod._COMPILED = []


# ---------------------------------------------------------------------------
# 7. Token-based allowlist — substring near-misses must NOT pass
# ---------------------------------------------------------------------------

def test_substring_near_miss_not_allowlisted():
    # 'grabbit' contains 'rabbit' as a substring but is a different workload.
    text = "ERROR grabbit failed\nINFO retry"
    result = _fresh_redact("grabbit-api", "prod", "grabbit-api", text)
    assert "[redacted:" in result
    assert "grabbit failed" not in result


def test_postgresql_token_allowlisted():
    # Delimited token match: 'postgres' appears as a token in 'postgres-primary-0'.
    text = "INFO checkpoint complete"
    result = _fresh_redact("postgres-primary-0", "data", "postgres-primary", text)
    assert "checkpoint complete" in result
    assert "[redacted:" not in result


# ---------------------------------------------------------------------------
# 8. Hardened secret patterns
# ---------------------------------------------------------------------------

def test_password_colon_form_scrubbed():
    text = "INFO config loaded password: hunter2supersecret done"
    result = _fresh_redact("psql-primary", "default", "psql", text)
    assert "hunter2supersecret" not in result
    assert "[REDACTED-SECRET]" in result


def test_generic_api_key_scrubbed():
    text = "INFO startup api_key=AbC123XyZ987SecretValue loaded"
    result = _fresh_redact("psql-primary", "default", "psql", text)
    assert "AbC123XyZ987SecretValue" not in result
    assert "[REDACTED-SECRET]" in result


def test_gcp_private_key_id_scrubbed():
    text = '{"type":"service_account","private_key_id":"abcdef0123456789deadbeef"}'
    result = _fresh_redact("psql-primary", "default", "psql", text)
    assert "abcdef0123456789deadbeef" not in result
    assert "[REDACTED-SECRET]" in result


def test_pem_private_key_scrubbed():
    text = (
        "-----BEGIN RSA PRIVATE KEY-----\n"
        "MIIEowIBAAKCAQEAabcdef1234567890\n"
        "-----END RSA PRIVATE KEY-----"
    )
    result = _fresh_redact("psql-primary", "default", "psql", text)
    assert "MIIEowIBAAKCAQEAabcdef1234567890" not in result
    assert "[REDACTED-SECRET]" in result


def test_pem_private_key_json_escaped_scrubbed():
    text = '{"private_key":"-----BEGIN PRIVATE KEY-----\\nMIIEvQIBADANBg\\n-----END PRIVATE KEY-----\\n"}'
    result = _fresh_redact("psql-primary", "default", "psql", text)
    assert "MIIEvQIBADANBg" not in result
    assert "[REDACTED-SECRET]" in result


# ---------------------------------------------------------------------------
# 9. Public scrub() — egress chokepoint for non-log tools
# ---------------------------------------------------------------------------

def test_scrub_scrubs_secrets():
    import ora.redaction as mod
    mod._COMPILED = []
    from ora.redaction import scrub
    out = scrub("env: DATABASE_PASSWORD=topsecretvalue123 here")
    assert "topsecretvalue123" not in out
    assert "[REDACTED-SECRET]" in out


def test_scrub_passthrough_clean_text():
    from ora.redaction import scrub
    text = "Name: my-deployment\nReplicas: 3/3\nImage: registry/app:v1.2.3"
    assert scrub(text) == text


def test_scrub_handles_empty():
    from ora.redaction import scrub
    assert scrub("") == ""
    assert scrub(None) is None


# ---------------------------------------------------------------------------
# 10. save_report scrubs the alert payload before writing to disk
# ---------------------------------------------------------------------------

def test_save_report_scrubs_alert_payload(tmp_path, monkeypatch):
    import json
    from ora import agent as agent_mod
    from ora.config import settings

    monkeypatch.setattr(settings, "reports_dir", str(tmp_path))

    alert_payload = {
        "commonLabels": {"alertname": "TestAlert"},
        "annotations": {"runbook": "https://user:s3cr3t_pass@internal.example.com/runbook"},
    }
    report = {"summary": "test triage"}

    path = agent_mod.save_report(alert_payload, report)

    saved = json.loads(path.read_text())
    raw = json.dumps(saved["alert"])
    assert "s3cr3t_pass" not in raw
    assert "[REDACTED-SECRET]" in raw
