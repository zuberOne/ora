from pathlib import Path
from ora.config import settings
from ora.tools.registry import TOOL_HANDLERS

_MAX_BYTES = 32_000  # ~8k tokens; stay within context budget


def _resolve_base_dir() -> Path | None:
    """Return the best local repo root: infra_repo_dir if set, else gitops_repo_dir."""
    d = settings.infra_repo_dir or settings.gitops_repo_dir
    return Path(d).resolve() if d else None


def read_repo_file(path: str) -> str:
    """Read a file from the infrastructure or local Ora repo."""
    base = _resolve_base_dir()
    if base is None:
        return "infra_repo_dir not configured (set ORA_INFRA_REPO_DIR)"
    target = (base / path).resolve()

    # Guard against path traversal
    if not str(target).startswith(str(base)):
        return f"path traversal rejected: {path}"

    if not target.exists():
        return f"file not found: {path}"

    if target.is_dir():
        entries = sorted(str(p.relative_to(base)) for p in target.iterdir())
        return "directory listing:\n" + "\n".join(entries)

    content = target.read_bytes()
    if len(content) > _MAX_BYTES:
        return target.read_text(errors="replace")[:_MAX_BYTES] + f"\n\n[truncated — file is {len(content)} bytes]"
    return target.read_text(errors="replace")


TOOL_HANDLERS["read_repo_file"] = read_repo_file
