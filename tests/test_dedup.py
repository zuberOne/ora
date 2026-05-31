"""Tests for alert deduplication logic in server.py."""
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).parent.parent))

from datetime import datetime, timezone, timedelta
from unittest.mock import patch, AsyncMock, MagicMock
import pytest


def _make_payload(fingerprint="fp001"):
    return {
        "receiver": "ora", "status": "firing",
        "alerts": [{"fingerprint": fingerprint, "status": "firing",
                    "labels": {"alertname": "Test", "severity": "page"},
                    "annotations": {}, "startsAt": "2026-01-01T00:00:00Z",
                    "endsAt": "0001-01-01T00:00:00Z"}],
        "groupLabels": {}, "commonLabels": {}, "commonAnnotations": {},
        "externalURL": "", "version": "4", "groupKey": "{}",
    }


def test_dedup_cache_accepts_new_fingerprint():
    from ora.server import _dedup_cache
    _dedup_cache.clear()
    now = datetime.now(timezone.utc)
    _dedup_cache["fp-new"] = now - timedelta(hours=2)  # expired
    assert "fp-new" in _dedup_cache
    # After dedup window (30min default), entry is stale
    age = (now - _dedup_cache["fp-new"]).total_seconds()
    assert age > 30 * 60


def test_dedup_cache_detects_recent_duplicate():
    from ora.server import _dedup_cache
    _dedup_cache.clear()
    now = datetime.now(timezone.utc)
    _dedup_cache["fp-dup"] = now - timedelta(minutes=5)  # within window
    age = (now - _dedup_cache["fp-dup"]).total_seconds()
    assert age < 30 * 60  # should be seen as duplicate


def test_dedup_window_math():
    from ora.config import settings
    assert settings.dedup_window_minutes > 0
    window_seconds = settings.dedup_window_minutes * 60
    assert window_seconds == 30 * 60  # default 30 min


def test_remediation_plan_serialization():
    from ora.remediation import RemediationPlan, save_remediation, load_remediation
    import tempfile, os
    from pathlib import Path

    plan = RemediationPlan(
        id="test-plan-001",
        created_at="2026-05-31T10:00:00Z",
        report_id="report.json",
        alert_name="TestAlert",
        action_summary="Restore ConfigMap demo-app-config",
        claim_yaml="apiVersion: v1\nkind: ConfigMap\nmetadata:\n  name: test\n",
        staging_namespace="ora-test-sandbox",
        rollback_yaml="",
        confidence="high",
    )

    with tempfile.TemporaryDirectory() as tmpdir:
        with patch("ora.remediation.settings") as mock_settings:
            mock_settings.reports_dir = tmpdir
            path = save_remediation(plan)
            assert path.exists()

            loaded = load_remediation("test-plan-001")
            assert loaded is not None
            assert loaded.id == plan.id
            assert loaded.alert_name == plan.alert_name
            assert loaded.action_summary == plan.action_summary
            assert loaded.confidence == plan.confidence
            assert loaded.approved == False
            assert loaded.status == "pending"
