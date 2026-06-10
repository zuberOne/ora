"""
Tests for ora/watchdog.py

Covers:
  - check_cluster_reachable: happy path, failure path, subprocess exception
  - watchdog_tick edge-trigger logic:
      reachable          → no notify
      unreachable (1st)  → notify called once
      still unreachable  → NOT notified again
      recovered then     → not notified on recovery
      unreachable again  → notified again
"""
from __future__ import annotations

import subprocess
from unittest.mock import MagicMock, patch

import pytest

# Reset the module-level edge-trigger state before each test so tests are
# independent of run order.
import ora.watchdog as wd


@pytest.fixture(autouse=True)
def reset_watchdog_state():
    wd._last_reachable = None
    yield
    wd._last_reachable = None


# ── check_cluster_reachable ──────────────────────────────────────────────────

def _completed(returncode: int, stdout: str = "", stderr: str = "") -> subprocess.CompletedProcess:
    return subprocess.CompletedProcess(args=[], returncode=returncode, stdout=stdout, stderr=stderr)


def test_check_reachable_ok():
    with patch("subprocess.run", return_value=_completed(0, stdout="ok")):
        reachable, detail = wd.check_cluster_reachable()
    assert reachable is True
    assert "healthy" in detail


def test_check_reachable_nonzero_exit():
    with patch("subprocess.run", return_value=_completed(1, stderr="connection refused")):
        reachable, detail = wd.check_cluster_reachable()
    assert reachable is False
    assert "connection refused" in detail


def test_check_reachable_unexpected_output():
    """kubectl exits 0 but body isn't 'ok' (e.g. partial response)."""
    with patch("subprocess.run", return_value=_completed(0, stdout="not ok")):
        reachable, detail = wd.check_cluster_reachable()
    assert reachable is False


def test_check_reachable_timeout():
    with patch("subprocess.run", side_effect=subprocess.TimeoutExpired(cmd="kubectl", timeout=15)):
        reachable, detail = wd.check_cluster_reachable()
    assert reachable is False
    assert "timed out" in detail


def test_check_reachable_file_not_found():
    with patch("subprocess.run", side_effect=FileNotFoundError):
        reachable, detail = wd.check_cluster_reachable()
    assert reachable is False
    assert "not found" in detail


def test_check_reachable_generic_exception():
    """Any unexpected exception must be caught; function must never raise."""
    with patch("subprocess.run", side_effect=RuntimeError("boom")):
        reachable, detail = wd.check_cluster_reachable()
    assert reachable is False
    assert "boom" in detail


# ── watchdog_tick edge-trigger ───────────────────────────────────────────────

def _make_notify():
    return MagicMock()


def test_tick_reachable_no_notify():
    notify = _make_notify()
    with patch.object(wd, "check_cluster_reachable", return_value=(True, "ok")):
        wd.watchdog_tick(notify)
    notify.assert_not_called()


def test_tick_unreachable_first_time_notifies():
    notify = _make_notify()
    with patch.object(wd, "check_cluster_reachable", return_value=(False, "connection refused")):
        wd.watchdog_tick(notify)
    notify.assert_called_once()
    payload = notify.call_args[0][0]
    assert payload["status"] == "firing"
    alerts = payload["alerts"]
    assert len(alerts) == 1
    assert alerts[0]["labels"]["alertname"] == "ClusterAPIUnreachable"


def test_tick_still_unreachable_not_notified_again():
    """Edge trigger: second consecutive unreachable tick must NOT re-fire notify."""
    notify = _make_notify()
    with patch.object(wd, "check_cluster_reachable", return_value=(False, "still down")):
        wd.watchdog_tick(notify)  # first tick — fires
        wd.watchdog_tick(notify)  # second tick — should NOT fire
    notify.assert_called_once()


def test_tick_recovered_then_unreachable_notifies_again():
    """After recovery, a new unreachable transition must fire notify again."""
    notify = _make_notify()

    # 1. First tick: unreachable → notified
    with patch.object(wd, "check_cluster_reachable", return_value=(False, "down")):
        wd.watchdog_tick(notify)
    assert notify.call_count == 1

    # 2. Recovery tick: reachable → NOT notified
    with patch.object(wd, "check_cluster_reachable", return_value=(True, "ok")):
        wd.watchdog_tick(notify)
    assert notify.call_count == 1

    # 3. Goes down again → notified again
    with patch.object(wd, "check_cluster_reachable", return_value=(False, "down again")):
        wd.watchdog_tick(notify)
    assert notify.call_count == 2


def test_tick_payload_shape():
    """Synthetic payload must match the Alertmanager-style schema the rest of Ora consumes."""
    notify = _make_notify()
    with patch.object(wd, "check_cluster_reachable", return_value=(False, "API timeout")):
        wd.watchdog_tick(notify)

    payload = notify.call_args[0][0]
    # Top-level fields Alertmanager payloads always have
    for key in ("receiver", "status", "alerts", "groupLabels", "commonLabels",
                "commonAnnotations", "externalURL", "version"):
        assert key in payload, f"missing key: {key}"

    alert = payload["alerts"][0]
    for key in ("status", "labels", "annotations", "startsAt", "endsAt", "fingerprint"):
        assert key in alert, f"alert missing key: {key}"

    assert alert["labels"]["severity"] == "critical"
    assert alert["labels"]["alertname"] == "ClusterAPIUnreachable"


def test_tick_notify_exception_does_not_propagate():
    """If notify raises, watchdog_tick must swallow the exception and update state."""
    notify = MagicMock(side_effect=RuntimeError("slack is down"))
    with patch.object(wd, "check_cluster_reachable", return_value=(False, "cluster down")):
        # Should not raise
        wd.watchdog_tick(notify)
    # State should have been updated despite the exception
    assert wd._last_reachable is False
