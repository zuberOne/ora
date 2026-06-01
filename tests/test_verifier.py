"""
Tests for ora/agents/verifier.py

Covers:
  - assert_repro_broken(): pure kubectl logic, no Anthropic calls
  - verify_sandbox(): mocked Anthropic client returning a submit_verification tool_use
"""
import sys
import json
from pathlib import Path
sys.path.insert(0, str(Path(__file__).parent.parent))

import pytest
from unittest.mock import patch, MagicMock

from ora.agents.verifier import assert_repro_broken, verify_sandbox, VerificationResult


# ── helpers ──────────────────────────────────────────────────────────────────

def _pod_item(name: str, phase: str, container_statuses: list) -> dict:
    """Build a trimmed kubectl_get pod item as returned by ora.tools.kubernetes.kubectl_get."""
    return {
        "name": name,
        "namespace": "sandbox-ns",
        "status": {
            "phase": phase,
            "containerStatuses": container_statuses,
        },
        "spec_replicas": None,
        "conditions": [],
    }


def _cs(ready: bool, waiting_reason: str = "") -> dict:
    """Build a container status dict."""
    cs: dict = {"ready": ready}
    if waiting_reason:
        cs["state"] = {"waiting": {"reason": waiting_reason}}
    else:
        cs["state"] = {"running": {}}
    return cs


# ── assert_repro_broken ───────────────────────────────────────────────────────

class TestAssertReproBroken:
    """Unit tests for the pure-kubectl broken-state detector."""

    PATCH_TARGET = "ora.tools.kubernetes.kubectl_get"

    def _patch(self, pod_items: list):
        """Return a context-manager that patches kubectl_get with a JSON pod list."""
        return patch(self.PATCH_TARGET, return_value=json.dumps(pod_items))

    # --- CrashLoopBackOff / 0 Ready → True (repro confirmed broken) ----------

    def test_crashloop_pods_return_true(self):
        pods = [
            _pod_item("app-0", "Running", [_cs(False, "CrashLoopBackOff")]),
            _pod_item("app-1", "Running", [_cs(False, "CrashLoopBackOff")]),
        ]
        with self._patch(pods):
            result = assert_repro_broken("sandbox-ns", "myapp")
        assert result is True

    def test_error_state_returns_true(self):
        pods = [_pod_item("app-0", "Failed", [_cs(False, "Error")])]
        with self._patch(pods):
            result = assert_repro_broken("sandbox-ns", "myapp")
        assert result is True

    def test_image_pull_backoff_returns_true(self):
        pods = [_pod_item("app-0", "Pending", [_cs(False, "ImagePullBackOff")])]
        with self._patch(pods):
            result = assert_repro_broken("sandbox-ns", "myapp")
        assert result is True

    def test_oomkilled_returns_true(self):
        pods = [_pod_item("app-0", "Running", [_cs(False, "OOMKilled")])]
        with self._patch(pods):
            result = assert_repro_broken("sandbox-ns", "myapp")
        assert result is True

    def test_not_ready_zero_ready_replicas_returns_true(self):
        """Pods exist but ready=False and phase is not Running."""
        pods = [_pod_item("app-0", "Pending", [_cs(False)])]
        with self._patch(pods):
            result = assert_repro_broken("sandbox-ns", "myapp")
        assert result is True

    def test_running_but_container_not_ready_returns_true(self):
        """Phase=Running but container ready=False → not healthy."""
        pods = [_pod_item("app-0", "Running", [_cs(False)])]
        with self._patch(pods):
            result = assert_repro_broken("sandbox-ns", "myapp")
        assert result is True

    # --- Running / Ready → False (could not reproduce — pod is healthy) ------

    def test_running_ready_pods_return_false(self):
        pods = [_pod_item("app-0", "Running", [_cs(True)])]
        with self._patch(pods):
            result = assert_repro_broken("sandbox-ns", "myapp")
        assert result is False

    def test_multiple_running_ready_pods_return_false(self):
        pods = [
            _pod_item("app-0", "Running", [_cs(True), _cs(True)]),
            _pod_item("app-1", "Running", [_cs(True)]),
        ]
        with self._patch(pods):
            result = assert_repro_broken("sandbox-ns", "myapp")
        assert result is False

    def test_mixed_pods_one_healthy_returns_false(self):
        """If at least one pod is Running+Ready the workload is not broken."""
        pods = [
            _pod_item("app-0", "Running", [_cs(False, "CrashLoopBackOff")]),
            _pod_item("app-1", "Running", [_cs(True)]),
        ]
        with self._patch(pods):
            result = assert_repro_broken("sandbox-ns", "myapp")
        assert result is False

    # --- Empty / missing pod list → True (broken) ----------------------------

    def test_empty_pod_list_returns_true(self):
        with self._patch([]):
            result = assert_repro_broken("sandbox-ns", "myapp")
        assert result is True

    def test_no_pods_at_all_returns_true(self):
        """Equivalent to a fresh namespace where seeding has not yet run."""
        with self._patch([]):
            result = assert_repro_broken("sandbox-ns", "myapp")
        assert result is True

    # --- Non-JSON kubectl output → True (fail-safe) --------------------------

    def test_non_json_output_returns_true(self):
        with patch(self.PATCH_TARGET, return_value="Error from server (NotFound): namespaces not found"):
            result = assert_repro_broken("sandbox-ns", "myapp")
        assert result is True

    def test_empty_string_output_returns_true(self):
        with patch(self.PATCH_TARGET, return_value=""):
            result = assert_repro_broken("sandbox-ns", "myapp")
        # "" is not valid JSON → treated as broken
        assert result is True

    # --- Edge: pod with no containerStatuses (e.g. Init phase) ---------------

    def test_pod_no_container_statuses_returns_true(self):
        """A pod with no containerStatuses cannot be considered Running+Ready."""
        pods = [{"name": "app-0", "namespace": "sandbox-ns", "status": {"phase": "Running", "containerStatuses": []}, "spec_replicas": None, "conditions": []}]
        with self._patch(pods):
            result = assert_repro_broken("sandbox-ns", "myapp")
        assert result is True

    # --- kubectl_get is called with the correct arguments --------------------

    def test_calls_kubectl_get_with_label_selector(self):
        pods = [_pod_item("app-0", "Running", [_cs(True)])]
        with patch(self.PATCH_TARGET, return_value=json.dumps(pods)) as mock_kg:
            assert_repro_broken("my-sandbox", "frontend")
        mock_kg.assert_called_once_with(
            resource="pods",
            namespace="my-sandbox",
            label_selector="app=frontend",
        )


# ── verify_sandbox ────────────────────────────────────────────────────────────

class TestVerifySandbox:
    """Tests for verify_sandbox() with a fully mocked Anthropic client."""

    def _make_tool_use_block(self, tool_name: str, tool_input: dict) -> MagicMock:
        block = MagicMock()
        block.type = "tool_use"
        block.name = tool_name
        block.id = "tu_test_001"
        block.input = tool_input
        return block

    def _make_anthropic_response(self, blocks: list, stop_reason: str = "tool_use") -> MagicMock:
        resp = MagicMock()
        resp.stop_reason = stop_reason
        resp.content = blocks
        return resp

    def test_submit_verification_parsed_correctly(self):
        """LLM immediately calls submit_verification → VerificationResult is populated."""
        submit_block = self._make_tool_use_block("submit_verification", {
            "healthy": True,
            "confidence": 0.92,
            "reason": "All pods Running and Ready",
            "pod_status": "app-0: Running/Ready",
            "metric_status": "",
        })
        mock_response = self._make_anthropic_response([submit_block])
        pre_snapshot = json.dumps([_pod_item("app-0", "Running", [_cs(True)])])

        with patch("ora.tools.kubernetes.kubectl_get", return_value=pre_snapshot), \
             patch("ora.agents.verifier.anthropic.Anthropic") as MockClient:
            MockClient.return_value.messages.create.return_value = mock_response
            result, _ = verify_sandbox("sandbox-ns", "HighCPU", "production")

        assert isinstance(result, VerificationResult)
        assert result.healthy is True
        assert result.confidence == 0.92
        # pod_status should carry the pre-snapshot evidence
        assert "pre:" in result.pod_status

    def test_pod_status_carries_pre_snapshot(self):
        """Even when LLM provides its own pod_status, pre-check snapshot is prepended."""
        submit_block = self._make_tool_use_block("submit_verification", {
            "healthy": True,
            "confidence": 0.85,
            "reason": "Pods running",
            "pod_status": "app-0 Running",
        })
        mock_response = self._make_anthropic_response([submit_block])
        pre_snapshot = '[{"name": "app-0", "status": {"phase": "Running"}}]'

        with patch("ora.tools.kubernetes.kubectl_get", return_value=pre_snapshot), \
             patch("ora.agents.verifier.anthropic.Anthropic") as MockClient:
            MockClient.return_value.messages.create.return_value = mock_response
            result, _ = verify_sandbox("sandbox-ns", "SomeAlert", "prod")

        # pre-check evidence prepended
        assert result.pod_status.startswith("pre:")
        # LLM's own pod_status preserved after separator
        assert "post:" in result.pod_status
        assert "app-0 Running" in result.pod_status

    def test_end_turn_returns_unhealthy_with_snapshot(self):
        """If the LLM ends without calling submit_verification, return unhealthy + snapshot."""
        mock_response = self._make_anthropic_response([], stop_reason="end_turn")
        pre_snapshot = "[]"

        with patch("ora.tools.kubernetes.kubectl_get", return_value=pre_snapshot), \
             patch("ora.agents.verifier.anthropic.Anthropic") as MockClient:
            MockClient.return_value.messages.create.return_value = mock_response
            result, _ = verify_sandbox("sandbox-ns", "Alert", "ns")

        assert result.healthy is False
        assert "pre-check snapshot" in result.pod_status

    def test_max_iterations_returns_unhealthy_with_snapshot(self):
        """Exhausting all iterations returns unhealthy + pre-check snapshot."""
        # Simulate LLM always returning a kubectl_get tool call (never submits)
        kg_block = self._make_tool_use_block("kubectl_get", {"resource": "pods", "namespace": "sandbox-ns"})
        mock_response = self._make_anthropic_response([kg_block], stop_reason="tool_use")
        pre_snapshot = "[]"
        pod_result = "[]"

        with patch("ora.tools.kubernetes.kubectl_get", return_value=pod_result), \
             patch("ora.agents.verifier.anthropic.Anthropic") as MockClient:
            MockClient.return_value.messages.create.return_value = mock_response
            result, _ = verify_sandbox("sandbox-ns", "Alert", "ns")

        assert result.healthy is False
        assert result.reason == "max iterations reached without verdict"
        assert "pre-check snapshot" in result.pod_status
