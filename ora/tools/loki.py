from datetime import datetime, timedelta, timezone

import httpx

from ora.config import settings
from ora.http_util import http_get
from ora.redaction import redact_logs
from ora.tools.registry import TOOL_HANDLERS

_MAX_STREAMS = 5
_MAX_CHARS = 16_000


def _parse_duration(duration: str) -> timedelta:
    unit = duration[-1].lower()
    val = int(duration[:-1])
    if unit == "m":
        return timedelta(minutes=val)
    if unit == "h":
        return timedelta(hours=val)
    if unit == "d":
        return timedelta(days=val)
    return timedelta(hours=1)


def query_loki(logql: str, duration: str = "15m", limit: int = 50) -> str:
    now = datetime.now(timezone.utc)
    start = now - _parse_duration(duration)

    try:
        r = http_get(
            f"{settings.loki_url}/loki/api/v1/query_range",
            params={
                "query": logql,
                "start": int(start.timestamp() * 1e9),
                "end": int(now.timestamp() * 1e9),
                "limit": limit,
                "direction": "backward",
            },
        )
        r.raise_for_status()
        data = r.json()
    except httpx.ConnectError:
        return f"loki unreachable at {settings.loki_url}"
    except httpx.HTTPStatusError as e:
        return f"loki error {e.response.status_code}: {e.response.text[:500]}"

    results = data.get("data", {}).get("result", [])
    if not results:
        return f"no log lines found for query: {logql}"

    # Redaction boundary, applied PER STREAM: a single query can return both
    # allowlisted (psql/rabbit) and non-allowlisted streams. Each stream's body is
    # passed through redact_logs with its own labels so only allowlisted log bodies
    # leave the cluster; everything else is reduced to counts.
    blocks: list[str] = []
    remaining = limit
    for stream in results[:_MAX_STREAMS]:
        if remaining <= 0:
            break
        labels = stream.get("stream", {})
        label_str = ",".join(f'{k}="{v}"' for k, v in labels.items())
        source = labels.get("pod") or labels.get("instance") or ""
        workload = labels.get("app") or labels.get("container") or labels.get("job") or ""
        ns = labels.get("namespace", "")
        raw_lines = [line for _ts, line in stream.get("values", [])[:remaining]]
        remaining -= len(raw_lines)
        redacted = redact_logs(
            source=source, namespace=ns, workload=workload, text="\n".join(raw_lines)
        )
        blocks.append(f"[{label_str}]\n{redacted}")

    output = "\n\n".join(blocks)
    if len(output) > _MAX_CHARS:
        output = output[:_MAX_CHARS] + f"\n[truncated — {len(output) - _MAX_CHARS} chars omitted]"
    return output


TOOL_HANDLERS["query_loki"] = query_loki
