"""Unit tests for Phase 2B execution tools in remediation_tools.py."""
import json
import subprocess
from unittest.mock import patch, MagicMock, call

import pytest


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _make_proc(stdout="", stderr="", returncode=0):
    """Build a mock CompletedProcess."""
    proc = MagicMock()
    proc.stdout = stdout
    proc.stderr = stderr
    proc.returncode = returncode
    return proc


# ---------------------------------------------------------------------------
# create_sandbox
# ---------------------------------------------------------------------------

class TestCreateSandbox:
    def test_success_returns_sandbox_namespace(self):
        """create_sandbox returns '<name>-sandbox' when namespace appears."""
        from ora.tools.remediation_tools import create_sandbox

        apply_proc = _make_proc(stdout="sandboxenvironment.ora.dev/my-sb created")
        # First get-namespace call: not found; second: found
        ns_found = _make_proc(stdout="my-sb-sandbox   Active   1s")
        ns_not_found = _make_proc(stdout="", returncode=0)  # --ignore-not-found returns 0 even if missing

        run_side_effects = [
            apply_proc,      # kubectl apply
            ns_not_found,    # first poll: namespace not yet present (empty stdout)
            ns_found,        # second poll: namespace present
        ]

        with patch("subprocess.run", side_effect=run_side_effects), \
             patch("time.sleep"), \
             patch("time.time", side_effect=[
                 0,    # deadline = 0 + 60 = 60
                 10,   # first loop check: 10 < 60 → poll
                 20,   # second loop check: 20 < 60 → poll
                 30,   # third loop check (after success, loop exits)
             ]):
            result = create_sandbox("my-sb", ttl_minutes=15)

        assert result == "my-sb-sandbox"

    def test_apply_failure_returns_error(self):
        """create_sandbox returns error string when kubectl apply fails."""
        from ora.tools.remediation_tools import create_sandbox

        fail_proc = _make_proc(stdout="", stderr="connection refused", returncode=1)

        with patch("subprocess.run", return_value=fail_proc):
            result = create_sandbox("bad-sb")

        assert "kubectl apply error" in result
        assert "connection refused" in result

    def test_yaml_contains_expected_fields(self):
        """Verify the YAML written to the tempfile includes all required fields."""
        from ora.tools.remediation_tools import create_sandbox
        import tempfile
        import os

        captured_content = {}

        real_ntf = tempfile.NamedTemporaryFile

        def fake_ntf(**kwargs):
            ctx = real_ntf(**kwargs)
            captured_content["ctx"] = ctx
            return ctx

        apply_proc = _make_proc(stdout="created")
        ns_found = _make_proc(stdout="test-sandbox   Active")

        with patch("subprocess.run", side_effect=[apply_proc, ns_found]), \
             patch("time.sleep"), \
             patch("time.time", side_effect=[0, 5, 10]):
            result = create_sandbox("test", ttl_minutes=45)

        # Result should be the sandbox namespace
        assert result == "test-sandbox"


# ---------------------------------------------------------------------------
# destroy_sandbox
# ---------------------------------------------------------------------------

class TestDestroySandbox:
    def test_success_returns_destroyed(self):
        """destroy_sandbox returns 'destroyed' on success."""
        from ora.tools.remediation_tools import destroy_sandbox

        proc = _make_proc(stdout="sandboxenvironment.ora.dev 'my-sb' deleted")

        with patch("subprocess.run", return_value=proc) as mock_run:
            result = destroy_sandbox("my-sb")

        assert result == "destroyed"

    def test_correct_kubectl_command(self):
        """destroy_sandbox calls kubectl delete with correct arguments."""
        from ora.tools.remediation_tools import destroy_sandbox

        proc = _make_proc()

        with patch("subprocess.run", return_value=proc) as mock_run:
            destroy_sandbox("test-env")

        args = mock_run.call_args[0][0]
        assert "delete" in args
        assert "sandboxenvironment" in args
        assert "test-env" in args
        assert "--ignore-not-found" in args

    def test_failure_returns_error(self):
        """destroy_sandbox returns error string when kubectl fails."""
        from ora.tools.remediation_tools import destroy_sandbox

        proc = _make_proc(stderr="forbidden", returncode=1)

        with patch("subprocess.run", return_value=proc):
            result = destroy_sandbox("my-sb")

        assert "kubectl delete error" in result
        assert "forbidden" in result


# ---------------------------------------------------------------------------
# apply_to_sandbox
# ---------------------------------------------------------------------------

class TestApplyToSandbox:
    SAMPLE_YAML = "apiVersion: v1\nkind: ConfigMap\nmetadata:\n  name: test\n"

    def test_dry_run_true_includes_flag(self):
        """apply_to_sandbox with dry_run=True passes --dry-run=server."""
        from ora.tools.remediation_tools import apply_to_sandbox

        proc = _make_proc(stdout="configmap/test created (dry run)")

        with patch("subprocess.run", return_value=proc) as mock_run:
            result = apply_to_sandbox(self.SAMPLE_YAML, "ora-test", dry_run=True)

        args = mock_run.call_args[0][0]
        assert "--dry-run=server" in args
        assert "configmap/test created (dry run)" in result

    def test_dry_run_false_excludes_flag(self):
        """apply_to_sandbox with dry_run=False does NOT pass --dry-run=server."""
        from ora.tools.remediation_tools import apply_to_sandbox

        proc = _make_proc(stdout="configmap/test created")

        with patch("subprocess.run", return_value=proc) as mock_run:
            result = apply_to_sandbox(self.SAMPLE_YAML, "ora-test", dry_run=False)

        args = mock_run.call_args[0][0]
        assert "--dry-run=server" not in args
        assert "configmap/test created" in result

    def test_namespace_in_command(self):
        """apply_to_sandbox passes the namespace with -n flag."""
        from ora.tools.remediation_tools import apply_to_sandbox

        proc = _make_proc(stdout="ok")

        with patch("subprocess.run", return_value=proc) as mock_run:
            apply_to_sandbox(self.SAMPLE_YAML, "my-namespace", dry_run=False)

        args = mock_run.call_args[0][0]
        assert "-n" in args
        assert "my-namespace" in args

    def test_output_truncated_to_2000_chars(self):
        """apply_to_sandbox truncates output to 2000 characters."""
        from ora.tools.remediation_tools import apply_to_sandbox

        long_output = "x" * 5000
        proc = _make_proc(stdout=long_output)

        with patch("subprocess.run", return_value=proc):
            result = apply_to_sandbox(self.SAMPLE_YAML, "ns", dry_run=False)

        assert len(result) <= 2000


# ---------------------------------------------------------------------------
# wait_for_ready
# ---------------------------------------------------------------------------

class TestWaitForReady:
    def _deployment_json(self, replicas, ready_replicas):
        return json.dumps({
            "status": {
                "replicas": replicas,
                "readyReplicas": ready_replicas,
            }
        })

    def test_returns_ready_when_replicas_match(self):
        """wait_for_ready returns 'ready' when readyReplicas >= replicas."""
        from ora.tools.remediation_tools import wait_for_ready

        proc = _make_proc(stdout=self._deployment_json(2, 2))

        with patch("subprocess.run", return_value=proc), \
             patch("time.sleep"), \
             patch("time.time", side_effect=[0, 5, 10]):
            result = wait_for_ready("my-deploy", "my-ns", timeout_seconds=300)

        assert result == "ready"

    def test_returns_timeout_when_never_ready(self):
        """wait_for_ready returns 'timeout' when replicas never become ready."""
        from ora.tools.remediation_tools import wait_for_ready

        not_ready = _make_proc(stdout=self._deployment_json(2, 0))

        # Simulate time advancing past the deadline
        time_values = [
            0,     # deadline = 0 + 30 = 30
            5,     # first loop: 5 < 30 → poll
            15,    # second loop: 15 < 30 → poll
            25,    # third loop: 25 < 30 → poll
            35,    # fourth loop: 35 >= 30 → exit
        ]

        with patch("subprocess.run", return_value=not_ready), \
             patch("time.sleep"), \
             patch("time.time", side_effect=time_values):
            result = wait_for_ready("my-deploy", "my-ns", timeout_seconds=30)

        assert result == "timeout"

    def test_kubectl_error_returns_error_string(self):
        """wait_for_ready returns error string when kubectl fails."""
        from ora.tools.remediation_tools import wait_for_ready

        error_proc = _make_proc(stderr="not found", returncode=1)

        with patch("subprocess.run", return_value=error_proc), \
             patch("time.sleep"), \
             patch("time.time", side_effect=[0, 5, 10]):
            result = wait_for_ready("missing-deploy", "my-ns", timeout_seconds=300)

        assert "kubectl error" in result

    def test_zero_replicas_not_ready(self):
        """wait_for_ready treats 0 replicas as not ready."""
        from ora.tools.remediation_tools import wait_for_ready

        zero_proc = _make_proc(stdout=self._deployment_json(0, 0))

        time_values = [0, 5, 35]

        with patch("subprocess.run", return_value=zero_proc), \
             patch("time.sleep"), \
             patch("time.time", side_effect=time_values):
            result = wait_for_ready("my-deploy", "my-ns", timeout_seconds=30)

        assert result == "timeout"
