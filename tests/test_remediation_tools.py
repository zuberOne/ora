"""Unit tests for Phase 2B execution tools in remediation_tools.py."""
import json
import subprocess
import textwrap
from datetime import datetime, timezone, timedelta
from unittest.mock import patch, MagicMock, call

import pytest
import yaml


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
        """create_sandbox returns '<name>-sandbox' after apply + verify."""
        from ora.tools.remediation_tools import create_sandbox

        apply_proc = _make_proc(stdout="namespace/my-sb-sandbox created")
        get_proc = _make_proc(stdout="my-sb-sandbox   Active   0s")

        with patch("subprocess.run", side_effect=[apply_proc, get_proc]):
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

    def test_yaml_has_four_docs_with_labels_and_expiry(self):
        """create_sandbox writes a four-doc YAML: Namespace + ResourceQuota +
        LimitRange + the per-sandbox ora-sandbox-writer RoleBinding."""
        from ora.tools.remediation_tools import create_sandbox

        written_yaml: dict = {}

        def fake_run(cmd, **kwargs):
            if "-f" in cmd:
                idx = list(cmd).index("-f")
                with open(cmd[idx + 1]) as fh:
                    written_yaml["content"] = fh.read()
                return _make_proc(stdout="created")
            # verify call: kubectl get namespace test-sandbox
            return _make_proc(stdout="test-sandbox   Active")

        with patch("subprocess.run", side_effect=fake_run):
            result = create_sandbox("test", ttl_minutes=45)

        assert result == "test-sandbox"
        assert "content" in written_yaml

        docs = list(yaml.safe_load_all(written_yaml["content"]))
        assert len(docs) == 4, f"expected 4 docs, got {len(docs)}"

        # --- Namespace doc ---
        ns_doc = docs[0]
        assert ns_doc["kind"] == "Namespace"
        assert ns_doc["metadata"]["name"] == "test-sandbox"
        assert ns_doc["metadata"]["labels"]["ora.dev/sandbox"] == "true"
        assert ns_doc["metadata"]["labels"]["ora.dev/managed-by"] == "ora"
        assert "ora.dev/expires-at" in ns_doc["metadata"]["annotations"]
        assert "ora.dev/created-at" in ns_doc["metadata"]["annotations"]

        # Expiry should be ~45 minutes from now (within 2-minute tolerance).
        expires_str = ns_doc["metadata"]["annotations"]["ora.dev/expires-at"]
        expires = datetime.fromisoformat(expires_str.replace("Z", "+00:00"))
        delta = expires - datetime.now(timezone.utc)
        assert 43 * 60 <= delta.total_seconds() <= 47 * 60, (
            f"expiry delta {delta.total_seconds()}s not in expected range for 45 min TTL"
        )

        # --- ResourceQuota doc ---
        quota_doc = docs[1]
        assert quota_doc["kind"] == "ResourceQuota"
        assert quota_doc["metadata"]["name"] == "ora-sandbox-quota"
        assert quota_doc["metadata"]["namespace"] == "test-sandbox"
        hard = quota_doc["spec"]["hard"]
        assert hard["pods"] == "10"
        assert hard["limits.cpu"] == "4"

        # --- LimitRange doc ---
        lr_doc = docs[2]
        assert lr_doc["kind"] == "LimitRange"
        assert lr_doc["metadata"]["name"] == "ora-sandbox-limits"
        assert lr_doc["metadata"]["namespace"] == "test-sandbox"
        container_limit = lr_doc["spec"]["limits"][0]
        assert container_limit["default"]["cpu"] == "500m"
        assert container_limit["defaultRequest"]["memory"] == "128Mi"

        # --- RoleBinding doc: per-sandbox write grant for the ora SA ---
        rb_doc = docs[3]
        assert rb_doc["kind"] == "RoleBinding"
        assert rb_doc["metadata"]["name"] == "ora-sandbox-writer"
        assert rb_doc["metadata"]["namespace"] == "test-sandbox"
        assert rb_doc["roleRef"]["kind"] == "ClusterRole"
        assert rb_doc["roleRef"]["name"] == "ora-sandbox-writer"
        assert rb_doc["subjects"][0] == {
            "kind": "ServiceAccount", "name": "ora", "namespace": "ora-system",
        }

    def test_verify_returns_error_when_namespace_absent(self):
        """create_sandbox returns error if verify kubectl finds nothing after apply."""
        from ora.tools.remediation_tools import create_sandbox

        apply_proc = _make_proc(stdout="created")
        get_proc = _make_proc(stdout="", returncode=0)  # namespace name absent from output

        with patch("subprocess.run", side_effect=[apply_proc, get_proc]):
            result = create_sandbox("missing")

        assert "not found after apply" in result or "error" in result.lower()


# ---------------------------------------------------------------------------
# destroy_sandbox
# ---------------------------------------------------------------------------

class TestDestroySandbox:
    def _labeled_ns_json(self, name: str) -> str:
        return json.dumps({
            "metadata": {
                "name": name,
                "labels": {"ora.dev/sandbox": "true"},
            }
        })

    def _unlabeled_ns_json(self, name: str) -> str:
        return json.dumps({
            "metadata": {
                "name": name,
                "labels": {},
            }
        })

    def test_success_returns_destroyed(self):
        """destroy_sandbox returns 'destroyed' when namespace carries the safety label."""
        from ora.tools.remediation_tools import destroy_sandbox

        get_proc = _make_proc(stdout=self._labeled_ns_json("my-sb-sandbox"))
        del_proc = _make_proc(stdout='namespace "my-sb-sandbox" deleted')

        with patch("subprocess.run", side_effect=[get_proc, del_proc]):
            result = destroy_sandbox("my-sb")

        assert result == "destroyed"

    def test_accepts_full_sandbox_name(self):
        """destroy_sandbox handles 'name-sandbox' form without double-suffixing."""
        from ora.tools.remediation_tools import destroy_sandbox

        get_proc = _make_proc(stdout=self._labeled_ns_json("my-sb-sandbox"))
        del_proc = _make_proc(stdout="deleted")

        with patch("subprocess.run", side_effect=[get_proc, del_proc]) as mock_run:
            result = destroy_sandbox("my-sb-sandbox")

        assert result == "destroyed"
        # Confirm the delete command targeted exactly "my-sb-sandbox", not "my-sb-sandbox-sandbox".
        delete_args = mock_run.call_args_list[1][0][0]
        assert "my-sb-sandbox" in delete_args
        assert "my-sb-sandbox-sandbox" not in " ".join(delete_args)

    def test_refuses_unlabeled_namespace(self):
        """destroy_sandbox refuses to delete a namespace without ora.dev/sandbox=true label."""
        from ora.tools.remediation_tools import destroy_sandbox

        get_proc = _make_proc(stdout=self._unlabeled_ns_json("prod-namespace-sandbox"))

        with patch("subprocess.run", return_value=get_proc) as mock_run:
            result = destroy_sandbox("prod-namespace")

        assert "safety check failed" in result
        assert "ora.dev/sandbox=true" in result
        # Must not have called delete.
        assert mock_run.call_count == 1

    def test_kubectl_get_failure_returns_error(self):
        """destroy_sandbox returns error string when the initial get fails."""
        from ora.tools.remediation_tools import destroy_sandbox

        get_proc = _make_proc(stderr="not found", returncode=1)

        with patch("subprocess.run", return_value=get_proc):
            result = destroy_sandbox("my-sb")

        assert "kubectl error" in result

    def test_kubectl_delete_failure_returns_error(self):
        """destroy_sandbox returns error when the delete call fails."""
        from ora.tools.remediation_tools import destroy_sandbox

        get_proc = _make_proc(stdout=self._labeled_ns_json("my-sb-sandbox"))
        del_proc = _make_proc(stderr="forbidden", returncode=1)

        with patch("subprocess.run", side_effect=[get_proc, del_proc]):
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

    def test_namespace_rewrite_uses_real_yaml_parse(self):
        """Namespace rewrite uses YAML parse — 'namespace: foo' inside a ConfigMap
        data field must NOT be rewritten (the regex footgun this replaces would have
        clobbered it)."""
        from ora.tools.remediation_tools import apply_to_sandbox

        # This manifest has "namespace: production" as a string value inside data,
        # NOT as a metadata field.  Only metadata.namespace should be updated.
        manifest = textwrap.dedent("""\
            apiVersion: v1
            kind: ConfigMap
            metadata:
              name: app-config
            data:
              app.conf: |
                namespace: production
                database: main
        """)

        written_yaml: dict = {}

        def fake_run(cmd, **kwargs):
            if "-f" in cmd:
                idx = list(cmd).index("-f")
                with open(cmd[idx + 1]) as fh:
                    written_yaml["content"] = fh.read()
            return _make_proc(stdout="configured")

        with patch("subprocess.run", side_effect=fake_run):
            apply_to_sandbox(manifest, "target-ns", dry_run=False)

        assert "content" in written_yaml
        docs = list(yaml.safe_load_all(written_yaml["content"]))
        assert docs[0]["metadata"]["namespace"] == "target-ns"
        # The raw string value inside data must be untouched.
        assert "namespace: production" in docs[0]["data"]["app.conf"]

    def test_refuses_namespace_kind(self):
        """apply_to_sandbox returns an error for cluster-scoped Namespace kind."""
        from ora.tools.remediation_tools import apply_to_sandbox

        manifest = "apiVersion: v1\nkind: Namespace\nmetadata:\n  name: my-ns\n"

        with patch("subprocess.run") as mock_run:
            result = apply_to_sandbox(manifest, "target-ns", dry_run=False)

        assert "error" in result.lower()
        assert "Namespace" in result or "cluster-scoped" in result
        mock_run.assert_not_called()

    def test_refuses_cluster_role_kind(self):
        """apply_to_sandbox returns an error for ClusterRole (another cluster-scoped kind)."""
        from ora.tools.remediation_tools import apply_to_sandbox

        manifest = (
            "apiVersion: rbac.authorization.k8s.io/v1\n"
            "kind: ClusterRole\n"
            "metadata:\n"
            "  name: my-role\n"
            "rules: []\n"
        )

        with patch("subprocess.run") as mock_run:
            result = apply_to_sandbox(manifest, "target-ns", dry_run=False)

        assert "error" in result.lower()
        mock_run.assert_not_called()

    def test_multi_doc_rewrites_namespace_scoped_docs(self):
        """Multi-doc YAML: all namespace-scoped docs get their namespace rewritten."""
        from ora.tools.remediation_tools import apply_to_sandbox

        manifest = textwrap.dedent("""\
            apiVersion: v1
            kind: ConfigMap
            metadata:
              name: cm1
              namespace: old-ns
            ---
            apiVersion: v1
            kind: Secret
            metadata:
              name: sec1
        """)

        written_yaml: dict = {}

        def fake_run(cmd, **kwargs):
            if "-f" in cmd:
                idx = list(cmd).index("-f")
                with open(cmd[idx + 1]) as fh:
                    written_yaml["content"] = fh.read()
            return _make_proc(stdout="ok")

        with patch("subprocess.run", side_effect=fake_run):
            apply_to_sandbox(manifest, "sandbox-ns", dry_run=False)

        docs = list(yaml.safe_load_all(written_yaml["content"]))
        for doc in docs:
            if isinstance(doc, dict):
                assert doc["metadata"]["namespace"] == "sandbox-ns"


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
