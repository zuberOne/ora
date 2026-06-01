"""Tests for ora/gitops.py — local-only GitOps artifact generation.

No network, no git, no live Anthropic calls.
All I/O is redirected to pytest tmp_path fixtures.
"""
import sys
import threading
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

import pytest

from ora.remediation import RemediationPlan


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _make_plan(
    plan_id: str | None = None,
    target_workload: str = "demo-app",
    alert_name: str = "DemoAppDown",
    claim_yaml: str = "apiVersion: v1\nkind: ConfigMap\nmetadata:\n  name: demo-app-config\ndata:\n  key: value\n",
    confidence: str = "high",
    notes: str = "Root cause confirmed: missing ConfigMap.",
    audit: dict | None = None,
    status: str = "pending",
) -> RemediationPlan:
    if plan_id is None:
        plan_id = uuid.uuid4().hex
    return RemediationPlan(
        id=plan_id,
        created_at="2026-05-31T10:00:00Z",
        report_id="report-001.json",
        alert_name=alert_name,
        action_summary="1. Identified missing ConfigMap demo-app-config\n2. Recreate the ConfigMap with correct values\n3. Verify pods become Running",
        claim_yaml=claim_yaml,
        staging_namespace="ora-test",
        rollback_yaml="# delete ConfigMap demo-app-config",
        confidence=confidence,
        target_workload=target_workload,
        approved=False,
        status=status,
        notes=notes,
        pr_url="",
        audit=audit or {
            "repro_broken": True,
            "verification": {"reason": "pods not ready", "confidence": 0.9},
            "sandbox_namespace": "ora-test-sandbox",
        },
    )


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

@pytest.fixture(autouse=True)
def patch_settings(tmp_path, monkeypatch):
    """Redirect all gitops paths to tmp_path so tests are fully isolated."""
    repo_dir = tmp_path / "gitops_repo"
    artifacts_dir = tmp_path / "gitops_artifacts"
    manifests_dir = repo_dir / "demo_deploy" / "scenarios" / "manifests"
    manifests_dir.mkdir(parents=True, exist_ok=True)
    artifacts_dir.mkdir(parents=True, exist_ok=True)

    import ora.config as cfg
    monkeypatch.setattr(cfg.settings, "gitops_repo_dir", str(repo_dir))
    monkeypatch.setattr(cfg.settings, "gitops_target_path", "demo_deploy/scenarios/manifests")
    monkeypatch.setattr(cfg.settings, "gitops_branch_prefix", "ora/remediation-")
    monkeypatch.setattr(cfg.settings, "gitops_artifacts_dir", str(artifacts_dir))
    monkeypatch.setattr(cfg.settings, "github_pr_enabled", False)
    monkeypatch.setattr(cfg.settings, "github_token", "FAKE_SECRET_TOKEN_DO_NOT_LOG")

    # Reload the gitops module so it picks up the patched settings object
    import importlib
    import ora.gitops
    importlib.reload(ora.gitops)

    return {
        "repo_dir": repo_dir,
        "artifacts_dir": artifacts_dir,
        "manifests_dir": manifests_dir,
    }


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------

class TestTargetFileWritten:
    def test_target_file_contains_claim_yaml(self, patch_settings):
        from ora.gitops import open_remediation_pr
        plan = _make_plan()
        result = open_remediation_pr(plan)

        assert result != "", "Expected non-empty return path"

        # Find the written manifest
        manifests_dir: Path = patch_settings["manifests_dir"]
        yaml_files = list(manifests_dir.glob("*.yaml"))
        assert len(yaml_files) == 1, f"Expected exactly one manifest, got: {yaml_files}"

        written = yaml_files[0].read_text()
        assert written == plan.claim_yaml

    def test_target_filename_derived_from_workload(self, patch_settings):
        from ora.gitops import open_remediation_pr
        plan = _make_plan(target_workload="my-service")
        open_remediation_pr(plan)

        manifests_dir: Path = patch_settings["manifests_dir"]
        yaml_files = list(manifests_dir.glob("*.yaml"))
        assert any("my-service" in f.name for f in yaml_files)

    def test_target_filename_falls_back_to_alert_name(self, patch_settings):
        from ora.gitops import open_remediation_pr
        plan = _make_plan(target_workload="", alert_name="HighMemoryAlert")
        open_remediation_pr(plan)

        manifests_dir: Path = patch_settings["manifests_dir"]
        yaml_files = list(manifests_dir.glob("*.yaml"))
        assert any("highmemoryalert" in f.name.lower() for f in yaml_files)


class TestPRBodyArtifact:
    def test_artifact_created_and_path_returned(self, patch_settings):
        from ora.gitops import open_remediation_pr
        plan = _make_plan()
        result = open_remediation_pr(plan)

        artifact = Path(result)
        assert artifact.exists(), f"Artifact file does not exist: {artifact}"
        assert artifact.suffix == ".md"

    def test_artifact_in_correct_dir(self, patch_settings):
        from ora.gitops import open_remediation_pr
        plan = _make_plan()
        result = open_remediation_pr(plan)

        artifacts_dir: Path = patch_settings["artifacts_dir"]
        assert Path(result).parent == artifacts_dir

    def test_artifact_contains_branch_name(self, patch_settings):
        from ora.gitops import open_remediation_pr
        plan = _make_plan(plan_id="abcdef1234567890")
        result = open_remediation_pr(plan)

        body = Path(result).read_text()
        expected_branch = "ora/remediation-" + plan.id[:8]
        assert expected_branch in body, f"Branch name '{expected_branch}' not found in PR body"

    def test_artifact_contains_diff(self, patch_settings):
        from ora.gitops import open_remediation_pr
        plan = _make_plan()
        result = open_remediation_pr(plan)

        body = Path(result).read_text()
        # diff block must appear (even if "no changes" label for identical content)
        assert "```diff" in body

    def test_artifact_contains_action_summary(self, patch_settings):
        from ora.gitops import open_remediation_pr
        plan = _make_plan()
        result = open_remediation_pr(plan)

        body = Path(result).read_text()
        assert plan.action_summary.strip()[:30] in body

    def test_artifact_contains_alert_name(self, patch_settings):
        from ora.gitops import open_remediation_pr
        plan = _make_plan(alert_name="PodCrashLoopBackOff")
        result = open_remediation_pr(plan)

        body = Path(result).read_text()
        assert "PodCrashLoopBackOff" in body

    def test_artifact_contains_audit_evidence(self, patch_settings):
        from ora.gitops import open_remediation_pr
        plan = _make_plan(audit={
            "repro_broken": True,
            "verification": {"reason": "pods not ready", "confidence": 0.9},
        })
        result = open_remediation_pr(plan)

        body = Path(result).read_text()
        assert "repro_broken" in body
        assert "pods not ready" in body

    def test_artifact_contains_notes(self, patch_settings):
        from ora.gitops import open_remediation_pr
        plan = _make_plan(notes="Root cause: missing config. No side effects expected.")
        result = open_remediation_pr(plan)

        body = Path(result).read_text()
        assert "Root cause: missing config" in body


class TestDiffBehavior:
    def test_diff_shows_change_when_file_exists(self, patch_settings):
        """When the target file already exists, the diff must show the delta."""
        from ora.gitops import open_remediation_pr, _target_file

        plan = _make_plan()
        target = _target_file(plan)
        target.parent.mkdir(parents=True, exist_ok=True)

        old_yaml = "apiVersion: v1\nkind: ConfigMap\nmetadata:\n  name: demo-app-config\ndata:\n  key: OLD\n"
        target.write_text(old_yaml)

        result = open_remediation_pr(plan)
        body = Path(result).read_text()

        # Unified diff lines: removed OLD line, added value line
        assert "-  key: OLD" in body or "OLD" in body
        assert "value" in body  # new value from claim_yaml

    def test_diff_empty_for_new_file(self, patch_settings):
        """When no prior file exists the diff should still appear in the body."""
        from ora.gitops import open_remediation_pr
        plan = _make_plan()
        result = open_remediation_pr(plan)

        body = Path(result).read_text()
        assert "```diff" in body


class TestSecretHandling:
    def test_secret_yaml_gets_warning_in_pr_body(self, patch_settings):
        from ora.gitops import open_remediation_pr
        secret_yaml = (
            "apiVersion: v1\n"
            "kind: Secret\n"
            "metadata:\n"
            "  name: my-secret\n"
            "stringData:\n"
            "  password: hunter2\n"
        )
        plan = _make_plan(claim_yaml=secret_yaml)
        result = open_remediation_pr(plan)

        body = Path(result).read_text()
        assert "WARNING" in body
        assert "Secret" in body

    def test_token_never_in_artifact(self, patch_settings):
        from ora.gitops import open_remediation_pr
        plan = _make_plan()
        result = open_remediation_pr(plan)

        body = Path(result).read_text()
        assert "FAKE_SECRET_TOKEN_DO_NOT_LOG" not in body
        assert "FAKE_SECRET_TOKEN_DO_NOT_LOG" not in result


class TestReturnValues:
    def test_returns_nonempty_string_on_success(self, patch_settings):
        from ora.gitops import open_remediation_pr
        plan = _make_plan()
        result = open_remediation_pr(plan)
        assert isinstance(result, str)
        assert result != ""

    def test_returns_absolute_path(self, patch_settings):
        from ora.gitops import open_remediation_pr
        plan = _make_plan()
        result = open_remediation_pr(plan)
        assert Path(result).is_absolute()


class TestIdempotencyAndConcurrency:
    def test_sequential_calls_do_not_corrupt(self, patch_settings):
        """Calling open_remediation_pr twice in sequence leaves the last write intact."""
        from ora.gitops import open_remediation_pr

        plan1 = _make_plan(plan_id="aaaa" + "0" * 28, target_workload="svc-one",
                           claim_yaml="apiVersion: v1\nkind: ConfigMap\nmetadata:\n  name: one\n")
        plan2 = _make_plan(plan_id="bbbb" + "0" * 28, target_workload="svc-one",
                           claim_yaml="apiVersion: v1\nkind: ConfigMap\nmetadata:\n  name: two\n")

        r1 = open_remediation_pr(plan1)
        r2 = open_remediation_pr(plan2)

        assert r1 != "" and r2 != ""

        # The target file should contain plan2's content (last writer wins)
        from ora.gitops import _target_file
        content = _target_file(plan2).read_text()
        assert "name: two" in content

        # Both artifact files should exist
        assert Path(r1).exists()
        assert Path(r2).exists()

    def test_concurrent_calls_do_not_corrupt(self, patch_settings):
        """Two threads calling open_remediation_pr simultaneously must not corrupt."""
        from ora.gitops import open_remediation_pr

        results: list[str] = []
        errors: list[Exception] = []

        plans = [
            _make_plan(
                plan_id=uuid.uuid4().hex,
                target_workload="shared-svc",
                claim_yaml=f"apiVersion: v1\nkind: ConfigMap\nmetadata:\n  name: cfg-{i}\n",
            )
            for i in range(4)
        ]

        def worker(plan: RemediationPlan) -> None:
            try:
                r = open_remediation_pr(plan)
                results.append(r)
            except Exception as exc:
                errors.append(exc)

        threads = [threading.Thread(target=worker, args=(p,)) for p in plans]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        assert errors == [], f"Concurrent workers raised exceptions: {errors}"
        assert len(results) == 4
        assert all(r != "" for r in results), "Some workers returned empty string"

        # All artifact files should exist
        for r in results:
            assert Path(r).exists(), f"Artifact missing: {r}"

    def test_lock_file_created(self, patch_settings):
        from ora.gitops import open_remediation_pr
        plan = _make_plan()
        open_remediation_pr(plan)

        artifacts_dir: Path = patch_settings["artifacts_dir"]
        assert (artifacts_dir / ".lock").exists()


class TestParentDirCreation:
    def test_creates_missing_parent_dirs(self, patch_settings, monkeypatch):
        """The function must create missing parent dirs without error."""
        import ora.config as cfg

        # Point target path to a sub-path that doesn't exist yet
        monkeypatch.setattr(cfg.settings, "gitops_target_path", "new/deep/nested/path")

        import importlib, ora.gitops
        importlib.reload(ora.gitops)
        from ora.gitops import open_remediation_pr

        plan = _make_plan()
        result = open_remediation_pr(plan)
        assert result != ""

        repo_dir: Path = patch_settings["repo_dir"]
        nested_dir = repo_dir / "new" / "deep" / "nested" / "path"
        assert nested_dir.exists()
