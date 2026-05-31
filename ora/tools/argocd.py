from datetime import datetime, timedelta, timezone

import httpx

from ora.config import settings
from ora.tools.registry import TOOL_HANDLERS


def _parse_since_dt(since: str) -> datetime:
    if since[-1].lower() in ("h", "m", "d") and since[:-1].isdigit():
        unit = since[-1].lower()
        val = int(since[:-1])
        delta = {"h": timedelta(hours=val), "m": timedelta(minutes=val), "d": timedelta(days=val)}[unit]
        return datetime.now(timezone.utc) - delta
    return datetime.fromisoformat(since.replace("Z", "+00:00"))


def recent_deploys(app: str, since: str = "24h") -> str:
    if not settings.argocd_token:
        return "argocd_token not configured — set ORA_ARGOCD_TOKEN"

    since_dt = _parse_since_dt(since)

    try:
        with httpx.Client(timeout=10, verify=False) as c:
            r = c.get(
                f"{settings.argocd_url}/api/v1/applications/{app}",
                headers={"Authorization": f"Bearer {settings.argocd_token}"},
            )
            if r.status_code == 404:
                return f"ArgoCD app '{app}' not found"
            r.raise_for_status()
            app_data = r.json()
    except httpx.ConnectError:
        return f"ArgoCD unreachable at {settings.argocd_url}"
    except httpx.HTTPStatusError as e:
        return f"argocd error {e.response.status_code}: {e.response.text[:300]}"

    history = app_data.get("status", {}).get("history", [])
    if not history:
        return f"no sync history for app '{app}'"

    lines: list[str] = []
    for sync in reversed(history):
        deployed_at_str = sync.get("deployedAt", "")
        try:
            deployed_at = datetime.fromisoformat(deployed_at_str.replace("Z", "+00:00"))
        except ValueError:
            continue
        if deployed_at < since_dt:
            continue
        revision = sync.get("revision", "")[:7]
        path = sync.get("source", {}).get("path", "")
        lines.append(f"{deployed_at_str} rev={revision} path={path}")

    if not lines:
        return f"no deploys for '{app}' since {since}"
    return "\n".join(lines)


TOOL_HANDLERS["recent_deploys"] = recent_deploys
