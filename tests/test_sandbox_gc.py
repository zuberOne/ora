"""Unit tests for ora/sandbox_gc.py."""
import json
from datetime import datetime, timezone, timedelta
from unittest.mock import patch, MagicMock, call

import pytest


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _make_proc(stdout="", stderr="", returncode=0):
    proc = MagicMock()
    proc.stdout = stdout
    proc.stderr = stderr
    proc.returncode = returncode
    return proc


def _ns_obj(name: str, expires_at: str | None, labeled: bool = True) -> dict:
    """Build a fake namespace object as returned by kubectl -o json."""
    labels: dict = {"ora.dev/sandbox": "true"} if labeled else {}
    annotations: dict = {}
    if expires_at is not None:
        annotations["ora.dev/expires-at"] = expires_at
    return {
        "metadata": {
            "name": name,
            "labels": labels,
            "annotations": annotations,
        }
    }


def _ns_list_json(*items) -> str:
    return json.dumps({"items": list(items)})


def _past(hours: int = 1) -> str:
    dt = datetime.now(timezone.utc) - timedelta(hours=hours)
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def _future(hours: int = 1) -> str:
    dt = datetime.now(timezone.utc) + timedelta(hours=hours)
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


# ---------------------------------------------------------------------------
# gc_expired_sandboxes
# ---------------------------------------------------------------------------

class TestGcExpiredSandboxes:
    def test_deletes_expired_sandbox(self):
        """GC deletes a sandbox whose expires-at annotation is in the past."""
        from ora.sandbox_gc import gc_expired_sandboxes

        ns_list = _ns_list_json(_ns_obj("expired-sb-sandbox", _past(hours=2)))
        labeled_get = json.dumps(
            {"metadata": {"name": "expired-sb-sandbox", "labels": {"ora.dev/sandbox": "true"}}}
        )

        procs = [
            _make_proc(stdout=ns_list),   # get namespaces -l ora.dev/sandbox=true
            _make_proc(stdout=labeled_get),  # destroy_sandbox: get namespace -o json
            _make_proc(stdout="deleted"),    # destroy_sandbox: delete namespace
        ]

        with patch("subprocess.run", side_effect=procs):
            result = gc_expired_sandboxes()

        assert "deleted 1 expired" in result
        assert "expired-sb-sandbox" in result

    def test_does_not_delete_unexpired_sandbox(self):
        """GC leaves a sandbox alone when its expiry is still in the future."""
        from ora.sandbox_gc import gc_expired_sandboxes

        ns_list = _ns_list_json(_ns_obj("fresh-sb-sandbox", _future(hours=1)))

        with patch("subprocess.run", return_value=_make_proc(stdout=ns_list)) as mock_run:
            result = gc_expired_sandboxes()

        # Only one kubectl call: the initial list. No delete.
        assert mock_run.call_count == 1
        assert "deleted 0 expired" in result
        assert "checked 1" in result

    def test_skips_missing_annotation(self):
        """GC skips (never deletes) a sandbox with no expires-at annotation."""
        from ora.sandbox_gc import gc_expired_sandboxes

        ns_list = _ns_list_json(_ns_obj("no-expiry-sandbox", expires_at=None))

        with patch("subprocess.run", return_value=_make_proc(stdout=ns_list)) as mock_run:
            result = gc_expired_sandboxes()

        assert mock_run.call_count == 1
        assert "deleted 0" in result

    def test_skips_malformed_annotation(self):
        """GC skips (never deletes) a sandbox whose expires-at is not a valid date."""
        from ora.sandbox_gc import gc_expired_sandboxes

        ns_list = _ns_list_json(_ns_obj("bad-date-sandbox", "not-a-real-date"))

        with patch("subprocess.run", return_value=_make_proc(stdout=ns_list)) as mock_run:
            result = gc_expired_sandboxes()

        assert mock_run.call_count == 1
        assert "deleted 0" in result

    def test_mixed_batch_deletes_only_expired(self):
        """With one expired and one fresh sandbox, only the expired one is deleted."""
        from ora.sandbox_gc import gc_expired_sandboxes

        ns_list = _ns_list_json(
            _ns_obj("old-sb-sandbox", _past(hours=3)),
            _ns_obj("new-sb-sandbox", _future(hours=5)),
        )
        labeled_get = json.dumps(
            {"metadata": {"name": "old-sb-sandbox", "labels": {"ora.dev/sandbox": "true"}}}
        )

        procs = [
            _make_proc(stdout=ns_list),      # get namespaces
            _make_proc(stdout=labeled_get),   # destroy: get namespace old-sb-sandbox
            _make_proc(stdout="deleted"),     # destroy: delete namespace old-sb-sandbox
        ]

        with patch("subprocess.run", side_effect=procs) as mock_run:
            result = gc_expired_sandboxes()

        assert "checked 2 sandboxes" in result
        assert "deleted 1 expired" in result
        assert "old-sb-sandbox" in result
        assert "new-sb-sandbox" not in result
        assert mock_run.call_count == 3

    def test_kubectl_list_failure_returns_error(self):
        """GC returns an error string when the initial kubectl list call fails."""
        from ora.sandbox_gc import gc_expired_sandboxes

        with patch("subprocess.run", return_value=_make_proc(stderr="connection refused", returncode=1)):
            result = gc_expired_sandboxes()

        assert "gc error" in result
        assert "connection refused" in result

    def test_destroy_sandbox_label_check_prevents_unlabeled_delete(self):
        """GC respects destroy_sandbox's safety check — an unlabeled ns is not deleted."""
        from ora.sandbox_gc import gc_expired_sandboxes

        # The list call returns a namespace marked expired.
        ns_list = _ns_list_json(_ns_obj("sneaky-sandbox", _past(hours=1)))
        # But the get-namespace call (inside destroy_sandbox) returns it WITHOUT the label.
        unlabeled_get = json.dumps(
            {"metadata": {"name": "sneaky-sandbox", "labels": {}}}
        )

        procs = [
            _make_proc(stdout=ns_list),       # get namespaces (gc's own call)
            _make_proc(stdout=unlabeled_get),  # destroy_sandbox: get namespace -o json
        ]

        with patch("subprocess.run", side_effect=procs) as mock_run:
            result = gc_expired_sandboxes()

        # delete must never be called (only 2 calls total)
        assert mock_run.call_count == 2
        # Result reports 0 deleted because destroy_sandbox refused.
        assert "deleted 0" in result or "checked 1" in result

    def test_summary_format_empty_cluster(self):
        """GC summary is correct when no sandbox namespaces exist at all."""
        from ora.sandbox_gc import gc_expired_sandboxes

        ns_list = json.dumps({"items": []})

        with patch("subprocess.run", return_value=_make_proc(stdout=ns_list)):
            result = gc_expired_sandboxes()

        assert "checked 0 sandboxes" in result
        assert "deleted 0 expired" in result
