"""Tests for ora/tools/skills.py"""
import pytest
from pathlib import Path


def _write_skill(directory: Path, frontmatter: str, body: str = "# Body\ncontent") -> Path:
    """Helper: write a SKILL.md under directory/."""
    directory.mkdir(parents=True, exist_ok=True)
    skill_file = directory / "SKILL.md"
    skill_file.write_text(frontmatter + "\n" + body)
    return skill_file


# ── fixtures ──────────────────────────────────────────────────────────────────

@pytest.fixture()
def skills_root(tmp_path):
    """Create two SKILL.md files; one with a frontmatter name, one without."""
    # Skill 1: explicit frontmatter name
    pg_dir = tmp_path / "postgres-failover"
    _write_skill(
        pg_dir,
        "---\nname: postgres-failover\ndescription: How to handle a psql primary failover\n---",
        "# Postgres Failover\nStep 1: check replication lag.",
    )

    # Skill 2: no frontmatter name — falls back to parent-dir name "deploy-rollback"
    rb_dir = tmp_path / "deploy-rollback"
    _write_skill(
        rb_dir,
        "---\ndescription: Roll back a broken deployment\n---",
        "# Deploy Rollback\nStep 1: run kubectl rollout undo.",
    )

    return tmp_path


@pytest.fixture(autouse=True)
def patch_skills_dirs(monkeypatch, request):
    """Monkeypatch skills_dirs unless the test marks itself as 'empty_dirs'."""
    import ora.config
    if request.node.get_closest_marker("empty_dirs"):
        monkeypatch.setattr(ora.config.settings, "skills_dirs", [])
    # Other fixtures set it themselves via a separate monkeypatch call


# ── tests ──────────────────────────────────────────────────────────────────────

def test_list_skills_returns_both(monkeypatch, skills_root):
    import ora.config
    monkeypatch.setattr(ora.config.settings, "skills_dirs", [str(skills_root)])

    from ora.tools.skills import list_skills
    result = list_skills()

    assert "postgres-failover" in result
    assert "How to handle a psql primary failover" in result
    assert "deploy-rollback" in result
    assert "Roll back a broken deployment" in result


def test_read_skill_by_frontmatter_name(monkeypatch, skills_root):
    import ora.config
    monkeypatch.setattr(ora.config.settings, "skills_dirs", [str(skills_root)])

    from ora.tools.skills import read_skill
    result = read_skill("postgres-failover")

    assert "Postgres Failover" in result
    assert "check replication lag" in result


def test_read_skill_fallback_to_parent_dir_name(monkeypatch, skills_root):
    """Skill without a frontmatter name should be found via its parent directory name."""
    import ora.config
    monkeypatch.setattr(ora.config.settings, "skills_dirs", [str(skills_root)])

    from ora.tools.skills import read_skill
    result = read_skill("deploy-rollback")

    assert "Deploy Rollback" in result
    assert "kubectl rollout undo" in result


def test_read_skill_miss_returns_catalog(monkeypatch, skills_root):
    """Missing skill should return catalog so agent can self-correct."""
    import ora.config
    monkeypatch.setattr(ora.config.settings, "skills_dirs", [str(skills_root)])

    from ora.tools.skills import read_skill
    result = read_skill("nonexistent-skill")

    assert "not found" in result.lower()
    # Catalog should be appended
    assert "postgres-failover" in result


@pytest.mark.empty_dirs()
def test_empty_skills_dirs_mentions_env_var():
    """When skills_dirs is empty, the message should mention ORA_SKILLS_DIRS."""
    from ora.tools.skills import list_skills
    result = list_skills()

    assert "ORA_SKILLS_DIRS" in result
    assert "not configured" in result.lower() or "No skills" in result


def test_registry_tools_include_list_and_read_skill():
    """Both new tools must appear in registry.TOOLS."""
    from ora.tools.registry import TOOLS
    names = {t["name"] for t in TOOLS}
    assert "list_skills" in names
    assert "read_skill" in names


def test_tool_handlers_include_list_and_read_skill():
    """Both new tools must be registered in TOOL_HANDLERS after importing skills module."""
    from ora.tools import skills  # noqa: F401 — ensures side-effects run
    from ora.tools.registry import TOOL_HANDLERS
    assert "list_skills" in TOOL_HANDLERS
    assert "read_skill" in TOOL_HANDLERS
