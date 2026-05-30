from pathlib import Path
from ora.config import settings
from ora.tools.registry import TOOL_HANDLERS


def read_runbook(name: str) -> str:
    """Read a runbook markdown file by name (without .md extension). Searches recursively."""
    runbooks_dir = Path(settings.runbooks_dir)

    candidates = list(runbooks_dir.rglob(f"{name}.md"))
    if not candidates:
        available = [str(p.relative_to(runbooks_dir).with_suffix("")) for p in runbooks_dir.rglob("*.md")]
        return (
            f"Runbook '{name}' not found. "
            f"Available runbooks: {', '.join(sorted(available)) or 'none'}"
        )
    return candidates[0].read_text()


TOOL_HANDLERS["read_runbook"] = read_runbook
