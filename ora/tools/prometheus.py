import httpx
from ora.config import settings
from ora.tools.registry import TOOL_HANDLERS


def query_prometheus(query: str, duration: str = "15m") -> dict:
    """Execute an instant PromQL query, return trimmed vector data."""
    with httpx.Client(timeout=10) as c:
        r = c.get(
            f"{settings.prometheus_url}/api/v1/query",
            params={"query": query},
        )
        r.raise_for_status()
        data = r.json()

    # Trim to top 20 series for token efficiency
    if data.get("data", {}).get("resultType") == "vector":
        data["data"]["result"] = data["data"]["result"][:20]
    return data


TOOL_HANDLERS["query_prometheus"] = query_prometheus
