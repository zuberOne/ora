"""Tests verifying TOOL_HANDLERS and TOOLS registry consistency."""
import pytest


# Importing ora.tools triggers __init__.py which imports all submodules,
# populating TOOL_HANDLERS as a side effect.
import ora.tools  # noqa: F401

from ora.tools.registry import TOOL_HANDLERS, TOOLS


# ---------------------------------------------------------------------------
# Expected handlers
# ---------------------------------------------------------------------------

EXPECTED_HANDLERS = [
    # kubernetes.py
    "kubectl_get",
    "kubectl_describe",
    "kubectl_logs",
    # prometheus.py
    "query_prometheus",
    # loki.py
    "query_loki",
    # github.py
    "recent_commits",
    # argocd.py
    "recent_deploys",
    # runbook.py
    "read_runbook",
    # repo.py
    "read_repo_file",
    # validator.py
    "get_validator_performance",
    "get_ssv_cluster_status",
    "check_operator_health",
    # remediation_tools.py (Phase 1)
    "list_xrds",
    "get_claim",
    # remediation_tools.py (Phase 2B)
    "create_sandbox",
    "destroy_sandbox",
    "apply_to_sandbox",
    "wait_for_ready",
]


class TestToolHandlersRegistered:
    def test_minimum_handler_count(self):
        """TOOL_HANDLERS should have at least 14 entries."""
        assert len(TOOL_HANDLERS) >= 14

    @pytest.mark.parametrize("name", EXPECTED_HANDLERS)
    def test_handler_registered(self, name):
        """Each expected handler should be present in TOOL_HANDLERS."""
        assert name in TOOL_HANDLERS, f"Handler '{name}' not registered in TOOL_HANDLERS"

    @pytest.mark.parametrize("name", EXPECTED_HANDLERS)
    def test_handler_is_callable(self, name):
        """Each registered handler must be callable."""
        if name in TOOL_HANDLERS:
            assert callable(TOOL_HANDLERS[name]), f"Handler '{name}' is not callable"


class TestToolsSchemas:
    """Verify TOOLS list has schemas for handlers (except submit_report is special)."""

    def _tool_names(self):
        return {t["name"] for t in TOOLS}

    def test_tools_list_non_empty(self):
        assert len(TOOLS) >= 14

    def test_phase2b_schemas_present(self):
        names = self._tool_names()
        for tool_name in ["create_sandbox", "destroy_sandbox", "apply_to_sandbox", "wait_for_ready"]:
            assert tool_name in names, f"Schema for '{tool_name}' missing from TOOLS"

    def test_submit_report_schema_present(self):
        names = self._tool_names()
        assert "submit_report" in names

    def test_each_tool_has_name_and_schema(self):
        for tool in TOOLS:
            assert "name" in tool, f"Tool missing 'name': {tool}"
            assert "input_schema" in tool, f"Tool '{tool.get('name')}' missing 'input_schema'"

    def test_create_sandbox_schema_correct(self):
        tool = next(t for t in TOOLS if t["name"] == "create_sandbox")
        props = tool["input_schema"]["properties"]
        assert "name" in props
        assert "ttl_minutes" in props
        assert props["ttl_minutes"].get("default") == 30
        assert "name" in tool["input_schema"]["required"]

    def test_destroy_sandbox_schema_correct(self):
        tool = next(t for t in TOOLS if t["name"] == "destroy_sandbox")
        props = tool["input_schema"]["properties"]
        assert "name" in props
        assert "name" in tool["input_schema"]["required"]

    def test_apply_to_sandbox_schema_correct(self):
        tool = next(t for t in TOOLS if t["name"] == "apply_to_sandbox")
        props = tool["input_schema"]["properties"]
        assert "yaml_str" in props
        assert "namespace" in props
        assert "dry_run" in props
        assert props["dry_run"].get("default") is True
        required = tool["input_schema"]["required"]
        assert "yaml_str" in required
        assert "namespace" in required

    def test_wait_for_ready_schema_correct(self):
        tool = next(t for t in TOOLS if t["name"] == "wait_for_ready")
        props = tool["input_schema"]["properties"]
        assert "deployment" in props
        assert "namespace" in props
        assert "timeout_seconds" in props
        assert props["timeout_seconds"].get("default") == 300
        required = tool["input_schema"]["required"]
        assert "deployment" in required
        assert "namespace" in required

    def test_handlers_have_matching_schema(self):
        """Every handler (except submit_report) should have a matching TOOLS schema."""
        tool_names = self._tool_names()
        for handler_name in TOOL_HANDLERS:
            if handler_name == "submit_report":
                continue
            assert handler_name in tool_names, (
                f"Handler '{handler_name}' has no matching schema in TOOLS"
            )
