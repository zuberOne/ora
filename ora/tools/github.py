from datetime import datetime, timedelta, timezone

import httpx

from ora.config import settings
from ora.tools.registry import TOOL_HANDLERS


def _parse_since(since: str) -> str:
    """Return ISO 8601 timestamp. Accepts absolute ISO or relative like '2h', '24h'."""
    if since[-1].lower() in ("h", "m", "d") and since[:-1].isdigit():
        unit = since[-1].lower()
        val = int(since[:-1])
        delta = {"h": timedelta(hours=val), "m": timedelta(minutes=val), "d": timedelta(days=val)}[unit]
        return (datetime.now(timezone.utc) - delta).isoformat()
    return since  # already ISO


def recent_commits(repo: str, since: str, branch: str = "main") -> str:
    if not settings.github_token:
        return "github_token not configured — set ORA_GITHUB_TOKEN"
    if not settings.github_org:
        return "github_org not configured — set ORA_GITHUB_ORG"

    since_iso = _parse_since(since)
    url = f"https://api.github.com/repos/{settings.github_org}/{repo}/commits"

    try:
        with httpx.Client(timeout=10) as c:
            r = c.get(
                url,
                headers={
                    "Authorization": f"token {settings.github_token}",
                    "Accept": "application/vnd.github.v3+json",
                },
                params={"sha": branch, "since": since_iso, "per_page": 20},
            )
            if r.status_code == 404:
                return f"repo '{settings.github_org}/{repo}' not found or token has no access"
            r.raise_for_status()
            commits = r.json()
    except httpx.ConnectError:
        return "github.com unreachable"
    except httpx.HTTPStatusError as e:
        return f"github error {e.response.status_code}: {e.response.text[:300]}"

    if not commits:
        return f"no commits to {repo}/{branch} since {since_iso}"

    lines: list[str] = []
    for c in commits[:15]:
        sha = c["sha"][:7]
        author = c["commit"]["author"].get("name", "unknown")
        date = c["commit"]["author"].get("date", "")[:10]
        subject = c["commit"]["message"].splitlines()[0][:100]
        lines.append(f"{sha} {date} {author}: {subject}")

    return "\n".join(lines)


TOOL_HANDLERS["recent_commits"] = recent_commits
