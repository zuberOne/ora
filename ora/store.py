"""SQLite-backed persistence store for Ora.

Provides:
  - Cross-restart alert deduplication (replaces the in-memory _dedup_cache)
  - Incident index for the UI / future queries

Uses stdlib sqlite3 only — no extra dependencies.
Thread-safety: a module-level lock guards all DB access so the store is safe
under FastAPI's default threadpool (sync background tasks run on threads).
"""

import logging
import sqlite3
import threading
import time
from pathlib import Path

from ora.config import settings

log = logging.getLogger(__name__)

_lock = threading.Lock()


def _db_path() -> str:
    return settings.state_db_path


def _connect() -> sqlite3.Connection:
    path = _db_path()
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    return conn


def init_db() -> None:
    """Create tables if they do not exist (idempotent)."""
    try:
        with _lock:
            conn = _connect()
            try:
                conn.executescript(
                    """
                    CREATE TABLE IF NOT EXISTS dedup (
                        fingerprint  TEXT PRIMARY KEY,
                        last_seen    REAL NOT NULL,
                        alert_name   TEXT NOT NULL DEFAULT '',
                        namespace    TEXT NOT NULL DEFAULT ''
                    );

                    CREATE TABLE IF NOT EXISTS incidents (
                        id           INTEGER PRIMARY KEY AUTOINCREMENT,
                        fingerprint  TEXT NOT NULL,
                        alert_name   TEXT NOT NULL DEFAULT '',
                        namespace    TEXT NOT NULL DEFAULT '',
                        report_path  TEXT NOT NULL DEFAULT '',
                        plan_path    TEXT NOT NULL DEFAULT '',
                        status       TEXT NOT NULL DEFAULT '',
                        created_at   REAL NOT NULL
                    );
                    """
                )
                conn.commit()
            finally:
                conn.close()
    except Exception:
        log.exception("store.init_db failed — running without persistence")


def seen_recently(fingerprint: str, window_minutes: int) -> bool:
    """Return True if *fingerprint* was last seen within *window_minutes* minutes."""
    try:
        with _lock:
            conn = _connect()
            try:
                threshold = time.time() - window_minutes * 60
                row = conn.execute(
                    "SELECT last_seen FROM dedup WHERE fingerprint = ?",
                    (fingerprint,),
                ).fetchone()
                if row is None:
                    return False
                return row["last_seen"] >= threshold
            finally:
                conn.close()
    except Exception:
        log.exception("store.seen_recently failed — treating as not seen")
        return False


def mark_seen(
    fingerprint: str,
    alert_name: str = "",
    namespace: str = "",
) -> None:
    """Upsert a fingerprint with the current timestamp."""
    try:
        with _lock:
            conn = _connect()
            try:
                conn.execute(
                    """
                    INSERT INTO dedup (fingerprint, last_seen, alert_name, namespace)
                    VALUES (?, ?, ?, ?)
                    ON CONFLICT(fingerprint) DO UPDATE SET
                        last_seen  = excluded.last_seen,
                        alert_name = excluded.alert_name,
                        namespace  = excluded.namespace
                    """,
                    (fingerprint, time.time(), alert_name, namespace),
                )
                conn.commit()
            finally:
                conn.close()
    except Exception:
        log.exception("store.mark_seen failed — fingerprint %s not persisted", fingerprint)


def record_incident(
    fingerprint: str,
    alert_name: str = "",
    namespace: str = "",
    report_path: str = "",
    plan_path: str = "",
    status: str = "",
) -> None:
    """Append a new incident row (always inserts, does not deduplicate)."""
    try:
        with _lock:
            conn = _connect()
            try:
                conn.execute(
                    """
                    INSERT INTO incidents
                        (fingerprint, alert_name, namespace, report_path, plan_path, status, created_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (fingerprint, alert_name, namespace, report_path, plan_path, status, time.time()),
                )
                conn.commit()
            finally:
                conn.close()
    except Exception:
        log.exception("store.record_incident failed")


def recent_incidents(limit: int = 50) -> list[dict]:
    """Return the *limit* most recent incidents as plain dicts, newest first."""
    try:
        with _lock:
            conn = _connect()
            try:
                rows = conn.execute(
                    """
                    SELECT fingerprint, alert_name, namespace, report_path,
                           plan_path, status, created_at
                    FROM incidents
                    ORDER BY created_at DESC
                    LIMIT ?
                    """,
                    (limit,),
                ).fetchall()
                return [dict(r) for r in rows]
            finally:
                conn.close()
    except Exception:
        log.exception("store.recent_incidents failed — returning empty list")
        return []
