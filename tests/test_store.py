"""Tests for ora/store.py — SQLite-backed dedup + incident index."""
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))


@pytest.fixture(autouse=True)
def _tmp_db(tmp_path, monkeypatch):
    """Point settings.state_db_path at a temporary file for every test."""
    db_file = tmp_path / "test_ora.db"
    # Patch the settings object used inside store
    import ora.store as store_mod
    from ora.config import settings
    monkeypatch.setattr(settings, "state_db_path", str(db_file))
    # Re-init so tables are created against the tmp path
    store_mod.init_db()
    yield db_file


def test_mark_seen_then_seen_recently_true():
    import ora.store as store
    store.mark_seen("fp-abc", alert_name="TestAlert", namespace="default")
    assert store.seen_recently("fp-abc", window_minutes=30) is True


def test_seen_recently_unknown_fingerprint_false():
    import ora.store as store
    assert store.seen_recently("fp-never-seen", window_minutes=30) is False


def test_seen_recently_outside_window_false(monkeypatch):
    """Manually write an old timestamp; seen_recently should return False."""
    import sqlite3
    import ora.store as store

    # Insert a row that is 35 minutes old
    old_ts = time.time() - 35 * 60
    db_path = store._db_path()
    conn = sqlite3.connect(db_path)
    conn.execute(
        "INSERT INTO dedup (fingerprint, last_seen, alert_name, namespace) VALUES (?, ?, ?, ?)",
        ("fp-old", old_ts, "OldAlert", "ns"),
    )
    conn.commit()
    conn.close()

    assert store.seen_recently("fp-old", window_minutes=30) is False


def test_mark_seen_upserts():
    """mark_seen on the same fingerprint twice should update last_seen."""
    import sqlite3
    import ora.store as store

    store.mark_seen("fp-dup")
    t1_row = sqlite3.connect(store._db_path()).execute(
        "SELECT last_seen FROM dedup WHERE fingerprint='fp-dup'"
    ).fetchone()

    time.sleep(0.05)
    store.mark_seen("fp-dup")
    t2_row = sqlite3.connect(store._db_path()).execute(
        "SELECT last_seen FROM dedup WHERE fingerprint='fp-dup'"
    ).fetchone()

    assert t2_row[0] >= t1_row[0]


def test_persistence_across_restart(tmp_path, monkeypatch):
    """Simulate a process restart by reimporting / calling init_db again."""
    import importlib
    import ora.store as store
    from ora.config import settings

    db_file = tmp_path / "restart_test.db"
    monkeypatch.setattr(settings, "state_db_path", str(db_file))
    store.init_db()

    store.mark_seen("fp-persist", alert_name="A", namespace="ns1")
    assert store.seen_recently("fp-persist", window_minutes=30) is True

    # Simulate restart: call init_db again (idempotent) without clearing
    store.init_db()
    # Data should still be there
    assert store.seen_recently("fp-persist", window_minutes=30) is True


def test_record_incident_and_recent_incidents():
    import ora.store as store

    store.record_incident(
        fingerprint="fp-inc1",
        alert_name="CPUHigh",
        namespace="prod",
        report_path="/reports/r1.json",
        plan_path="",
        status="triaged",
    )
    store.record_incident(
        fingerprint="fp-inc2",
        alert_name="MemLeak",
        namespace="staging",
        report_path="/reports/r2.json",
        plan_path="/plans/p1.json",
        status="remediated",
    )

    incidents = store.recent_incidents(limit=50)
    assert len(incidents) == 2
    # newest first
    fps = [i["fingerprint"] for i in incidents]
    assert fps[0] == "fp-inc2"
    assert fps[1] == "fp-inc1"

    assert incidents[0]["alert_name"] == "MemLeak"
    assert incidents[1]["namespace"] == "prod"
    assert incidents[1]["status"] == "triaged"


def test_recent_incidents_limit():
    import ora.store as store

    for i in range(10):
        store.record_incident(fingerprint=f"fp-{i}", alert_name=f"A{i}", namespace="ns")

    assert len(store.recent_incidents(limit=5)) == 5
    assert len(store.recent_incidents(limit=10)) == 10


def test_init_db_idempotent():
    """Calling init_db multiple times must not raise or corrupt data."""
    import ora.store as store

    store.mark_seen("fp-idem", alert_name="X", namespace="y")
    store.init_db()
    store.init_db()
    assert store.seen_recently("fp-idem", window_minutes=30) is True
