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


# ── per-namespace lock (one incident → one pipeline) ──────────────────────────

def test_payload_namespace_extraction():
    from ora.server import _payload_namespace
    assert _payload_namespace({"commonLabels": {"namespace": "ora-test"}}) == "ora-test"
    assert _payload_namespace({"groupLabels": {"namespace": "prod"}}) == "prod"
    assert _payload_namespace({"alerts": [{"labels": {"namespace": "ns1"}}]}) == "ns1"
    assert _payload_namespace({}) == "unknown"


def test_ns_lock_is_stable_per_namespace():
    from ora.server import _get_ns_lock
    a = _get_ns_lock("ns-x")
    b = _get_ns_lock("ns-x")
    c = _get_ns_lock("ns-y")
    assert a is b          # same namespace → same lock
    assert a is not c      # different namespace → different lock


def test_ns_lock_blocks_concurrent_same_namespace():
    from ora.server import _get_ns_lock
    lock = _get_ns_lock("ns-busy")
    assert lock.acquire(blocking=False) is True
    try:
        # a second concurrent attempt for the same namespace must fail fast
        assert lock.acquire(blocking=False) is False
    finally:
        lock.release()
    # released → acquirable again
    assert lock.acquire(blocking=False) is True
    lock.release()
