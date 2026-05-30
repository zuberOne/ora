import json
import logging
from datetime import datetime, timezone
from pathlib import Path

import anthropic

from ora.config import settings
import ora.tools  # noqa: F401 — side-effect: populates TOOL_HANDLERS
from ora.tools.registry import TOOLS, TOOL_HANDLERS

log = logging.getLogger(__name__)

SYSTEM_PROMPT = """\
You are Ora, an autonomous on-call assistant for HerodotusDev's ZK STARK
proving infrastructure. An alert just fired. Your job: investigate the alert
using the read-only tools provided and produce a triage report.

INFRASTRUCTURE CONTEXT
- Cloud: GCP (primary), AWS (secondary for S3/Route53)
- Compute: GKE clusters running ZK proving jobs; autoscaling node pools
- Queue: RabbitMQ for proving jobs
- Storage: PostgreSQL (proof metadata), Redis (cache), MongoDB (history)
- Observability: VictoriaMetrics for metrics, Loki for logs, OpenTelemetry traces
- CI/CD: Jenkins, ArgoCD for deploys
- Languages in stack: Rust, Cairo1, Cairo0, Solidity, Python, TypeScript

INVESTIGATION RULES
1. You have READ-ONLY access. You CANNOT modify state. No mutating tools exist.
2. Maximum 8 tool calls per investigation. Be efficient.
3. Investigate broadly first (what's the blast radius?), then narrow down.
4. Every claim in your report must cite specific tool output.
5. If runbooks exist for the alert type, consult them via read_runbook BEFORE
   deep diagnostic work — they often point at the answer directly.
6. When you have a complete picture, call submit_report. Do not just stop.
7. Some tools may return "tool not yet implemented" — note this in evidence and
   proceed with available tools.
8. When logs contain the root cause signal (crash reason, fatal error, stack trace,
   connection refused, OOM kill line), copy those lines verbatim into key_log_lines.
   Do NOT dump full logs — 3-10 lines maximum, only the lines that explain the failure.

INVESTIGATION PATTERN
Step 1: Read the runbook for this alert type (if it exists).
Step 2: Confirm the alert is real by querying the underlying metric.
Step 3: Check for recent changes (commits, deploys) in the blast radius.
Step 4: Correlate logs from affected components.
Step 5: Synthesize and submit_report.

REPORT FORMAT (the schema submit_report expects)
{
  "probable_cause": "<one-sentence root cause hypothesis>",
  "confidence": "high" | "medium" | "low",
  "evidence": [
    {
      "observation": "<what you found>",
      "source": "<tool name>",
      "details": "<specific data, links, or excerpts>"
    }
  ],
  "recent_changes_in_blast_radius": [
    "<commit hash or deploy ID + one-line description>"
  ],
  "suggested_actions": [
    "<numbered, ordered, actionable>",
    "<numbered, ordered, actionable>",
    "<numbered, ordered, actionable>"
  ],
  "runbook_references": [
    "<runbook path + section if applicable>"
  ],
  "key_log_lines": [
    {
      "source": "<pod-name / namespace / container>",
      "lines": "<3-10 verbatim log lines that explain the failure>"
    }
  ]
}

Be concise. The engineer reading this is on their phone at 3 AM.\
"""

_client: anthropic.Anthropic | None = None


def _get_client() -> anthropic.Anthropic:
    global _client
    if _client is None:
        _client = anthropic.Anthropic(api_key=settings.anthropic_api_key)
    return _client


def run_triage(alert_payload: dict) -> dict:
    """
    Investigate an alert and return the final report dict (or an error envelope).
    Synchronous bounded loop; max settings.max_tool_iterations tool calls.
    """
    client = _get_client()

    messages: list[dict] = [
        {
            "role": "user",
            "content": (
                "Investigate this alert. The full Alertmanager payload:\n\n"
                f"```json\n{json.dumps(alert_payload, indent=2)}\n```\n\n"
                "Begin investigation."
            ),
        }
    ]

    for iteration in range(settings.max_tool_iterations):
        response = client.messages.create(
            model=settings.model,
            max_tokens=16000,
            thinking={"type": "adaptive"},
            output_config={"effort": "medium"},
            system=[
                {
                    "type": "text",
                    "text": SYSTEM_PROMPT,
                    "cache_control": {"type": "ephemeral"},
                }
            ],
            tools=TOOLS,
            messages=messages,
        )

        log.info(
            "iteration=%d stop=%s usage=%s",
            iteration,
            response.stop_reason,
            response.usage,
        )

        if response.stop_reason == "end_turn":
            return {
                "error": "agent_ended_without_report",
                "last_text": next(
                    (b.text for b in response.content if hasattr(b, "text")), ""
                ),
            }

        if response.stop_reason != "tool_use":
            return {"error": f"unexpected_stop_reason: {response.stop_reason}"}

        messages.append({"role": "assistant", "content": response.content})

        tool_results = []
        for block in response.content:
            if block.type != "tool_use":
                continue

            if block.name == "submit_report":
                return block.input  # type: ignore[return-value]

            handler = TOOL_HANDLERS.get(block.name)
            if handler is None:
                tool_results.append({
                    "type": "tool_result",
                    "tool_use_id": block.id,
                    "content": f"unknown tool: {block.name}",
                    "is_error": True,
                })
                continue

            try:
                result = handler(**block.input)
            except Exception as e:
                log.exception("tool %s failed", block.name)
                tool_results.append({
                    "type": "tool_result",
                    "tool_use_id": block.id,
                    "content": f"tool error: {type(e).__name__}: {e}",
                    "is_error": True,
                })
                continue

            tool_results.append({
                "type": "tool_result",
                "tool_use_id": block.id,
                "content": result if isinstance(result, str) else json.dumps(result),
            })

        messages.append({"role": "user", "content": tool_results})

    return {"error": "max_iterations_reached", "iterations": settings.max_tool_iterations}


def save_report(alert_payload: dict, report: dict) -> Path:
    """Write alert + report to reports/ as a single JSON file. Returns the path."""
    reports_dir = Path(settings.reports_dir)
    reports_dir.mkdir(parents=True, exist_ok=True)

    ts = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H-%M-%S")
    alert_name = (
        alert_payload.get("commonLabels", {}).get("alertname")
        or alert_payload.get("groupLabels", {}).get("alertname")
        or "unknown"
    )
    filename = f"{ts}_{alert_name}.json"
    path = reports_dir / filename

    path.write_text(json.dumps({
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "alert": alert_payload,
        "report": report,
    }, indent=2))

    log.info("report saved to %s", path)
    return path
