from pathlib import Path
from ora.config import settings
from ora.tools.registry import TOOL_HANDLERS

_MAX_BYTES = 32_000  # ~8k tokens; stay within context budget


def _parse_frontmatter(text: str) -> dict[str, str]:
    """Extract name and description from YAML frontmatter (between first two --- lines)."""
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        return {}
    result = {}
    for line in lines[1:]:
        if line.strip() == "---":
            break
        if ":" in line:
            key, _, value = line.partition(":")
            result[key.strip()] = value.strip()
    return result


def _iter_skills() -> list[tuple[str, str, Path]]:
    """Return list of (name, description, path) for all discovered SKILL.md files."""
    skills = []
    for raw_dir in settings.skills_dirs:
        base = Path(raw_dir).resolve()
        if not base.exists():
            continue
        for skill_path in base.rglob("SKILL.md"):
            text = skill_path.read_text(errors="replace")
            fm = _parse_frontmatter(text)
            name = fm.get("name") or skill_path.parent.name
            description = fm.get("description", "")
            skills.append((name, description, skill_path))
    return skills


def list_skills() -> str:
    """Return a catalog of available skills (name + description from frontmatter)."""
    if not settings.skills_dirs:
        return (
            "No skills directories configured. "
            "Set ORA_SKILLS_DIRS to a comma-separated list of repo roots or "
            ".claude/skills directories containing SKILL.md files."
        )

    skills = _iter_skills()
    if not skills:
        return (
            "No SKILL.md files found under the configured skills directories. "
            "Check ORA_SKILLS_DIRS points at directories containing SKILL.md files."
        )

    lines = [f"- {name}: {description}" for name, description, _ in skills]
    return "\n".join(lines)


def read_skill(name: str) -> str:
    """Return the full SKILL.md body for the skill whose frontmatter name (or parent dir) matches `name`."""
    resolved_dirs = [Path(d).resolve() for d in settings.skills_dirs]

    skills = _iter_skills()
    for skill_name, _desc, skill_path in skills:
        if skill_name.lower() != name.lower():
            continue

        # Guard against path traversal: file must live under one of the configured dirs
        resolved_path = skill_path.resolve()
        if not any(
            str(resolved_path).startswith(str(base))
            for base in resolved_dirs
        ):
            return f"path traversal rejected for skill: {name}"

        content = skill_path.read_bytes()
        text = skill_path.read_text(errors="replace")
        if len(content) > _MAX_BYTES:
            return text[:_MAX_BYTES] + f"\n\n[truncated — file is {len(content)} bytes]"
        return text

    # Miss: return catalog so the agent can retry
    return f"Skill '{name}' not found.\n\n" + list_skills()


TOOL_HANDLERS["list_skills"] = list_skills
TOOL_HANDLERS["read_skill"] = read_skill
