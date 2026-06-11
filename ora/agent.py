import json
import logging
import time
from datetime import datetime, timezone
from pathlib import Path

import anthropic

from ora.config import settings
from ora.caching import mark_rolling_cache
from ora.redaction import scrub
import ora.tools  # noqa: F401 — side-effect: populates TOOL_HANDLERS
from ora.tools.registry import TOOLS, TOOL_HANDLERS

log = logging.getLogger(__name__)

SYSTEM_PROMPT = """\
You are Ora, an autonomous on-call assistant for Ethereum ecosystem's company infrastructure. An alert just fired. Your job: investigate the alert
using the read-only tools provided and produce a triage report.

SCOPE — INFRASTRUCTURE ONLY
You handle INFRASTRUCTURE and PLATFORM incidents, NOT application business logic:
- In scope: Kubernetes objects, Deployment/StatefulSet/DaemonSet rollouts
  (CrashLoopBackOff, ImagePullBackOff, OOMKill, Pending/unschedulable), node health
  (NotReady, disk/memory pressure, capacity), storage (PVC/PV), networking
  (Service/Ingress/Endpoints/DNS), and the *infrastructure* health of stateful
  services like PostgreSQL and RabbitMQ (pod restarts, replication, resource limits).
- Out of scope: debugging application code / business logic. If the root cause is an
  application bug rather than an infra/platform fault, say so plainly and stop — do not
  speculate about application internals.
- Note: you will only ever see full log bodies for psql/rabbit sources; other workloads'
  logs are redacted to counts by design. Lean on metrics, k8s state, and events for those.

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
5. Consult institutional knowledge FIRST, before deep diagnostic work — it often
   points straight at the answer. Call list_skills to see the Agent Skills published
   in the infra/cicd repos and read_skill to load a relevant one; also use read_runbook
   for the local runbooks. Skills outrank the static context above when they conflict.
6. When you have a complete picture, call submit_report. Do not just stop.
7. Some tools may return "tool not yet implemented" — note this in evidence and
   proceed with available tools.
8. When logs contain the root cause signal (crash reason, fatal error, stack trace,
   connection refused, OOM kill line), copy those lines verbatim into key_log_lines.
   Do NOT dump full logs — 3-10 lines maximum, only the lines that explain the failure.

INVESTIGATION PATTERN
Step 1: Consult skills/runbooks for this alert type (list_skills, read_skill, read_runbook).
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


# Sonnet 4.6 per-million rates — Sonnet dominates the hot path (triage/planner/
# decision). Approximation: under-counts Opus escalations ($5/$25), over-counts
# the Haiku stages ($1/$5); usage dicts are aggregated across stages so a flat
# rate is the honest option short of per-stage accounting.
_COST_PER_M = {
    "input": 3.0,
    "output": 15.0,
    "cache_read": 0.30,
    "cache_write": 3.75,
}


def _compute_cost(u: dict) -> float:
    cost = (
        u["input_tokens"] * _COST_PER_M["input"]
        + u["output_tokens"] * _COST_PER_M["output"]
        + u["cache_read_tokens"] * _COST_PER_M["cache_read"]
        + u["cache_write_tokens"] * _COST_PER_M["cache_write"]
    ) / 1_000_000
    return round(cost, 4)


def run_triage(alert_payload: dict, model: str | None = None) -> tuple[dict, dict]:
    """
    Investigate an alert and return (report_dict, meta_dict).
    meta_dict contains iteration count, token usage, and estimated cost.

    ``model`` defaults to settings.triage_model (Sonnet). The routing wrapper
    re-invokes with settings.escalation_model (Opus) when confidence is low.
    """
    client = _get_client()
    model = model or settings.triage_model

    usage_totals: dict = {
        "input_tokens": 0,
        "output_tokens": 0,
        "cache_read_tokens": 0,
        "cache_write_tokens": 0,
    }
    tool_trace: list[dict] = []

    def _accumulate(u: object) -> None:
        usage_totals["input_tokens"] += getattr(u, "input_tokens", 0)
        usage_totals["output_tokens"] += getattr(u, "output_tokens", 0)
        usage_totals["cache_read_tokens"] += getattr(u, "cache_read_input_tokens", 0)
        usage_totals["cache_write_tokens"] += getattr(u, "cache_creation_input_tokens", 0)

    def _meta(iterations: int) -> dict:
        return {
            "iterations": iterations,
            **usage_totals,
            "estimated_cost_usd": _compute_cost(usage_totals),
            "tool_trace": tool_trace,
        }

    messages: list[dict] = [
        {
            "role": "user",
            # Scrub: Alertmanager annotations are operator-controlled free text
            # and can embed connection strings or tokens (same gate the
            # classifier applies).
            "content": scrub(
                "Investigate this alert. The full Alertmanager payload:\n\n"
                f"```json\n{json.dumps(alert_payload, indent=2)}\n```\n\n"
                "Begin investigation."
            ),
        }
    ]

    for iteration in range(settings.max_tool_iterations):
        # Roll the conversation cache breakpoint to the latest turn so prior
        # tool outputs (logs, kubectl dumps) are read from cache, not reprocessed.
        mark_rolling_cache(messages)
        response = client.messages.create(
            model=model,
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

        _accumulate(response.usage)
        log.info(
            "iteration=%d stop=%s usage=%s",
            iteration,
            response.stop_reason,
            response.usage,
        )

        if response.stop_reason == "end_turn":
            return (
                {
                    "error": "agent_ended_without_report",
                    "last_text": next(
                        (b.text for b in response.content if hasattr(b, "text")), ""
                    ),
                },
                _meta(iteration + 1),
            )

        if response.stop_reason != "tool_use":
            return {"error": f"unexpected_stop_reason: {response.stop_reason}"}, _meta(iteration + 1)

        messages.append({"role": "assistant", "content": response.content})

        tool_results = []
        for block in response.content:
            if block.type != "tool_use":
                continue

            if block.name == "submit_report":
                return block.input, _meta(iteration + 1)  # type: ignore[return-value]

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
                t0 = time.perf_counter()
                result = handler(**block.input)
                dt_ms = round((time.perf_counter() - t0) * 1000)
                tool_trace.append({
                    "tool": block.name,
                    "ms": dt_ms,
                    "chars": len(result) if isinstance(result, str) else len(json.dumps(result)),
                })
            except Exception as e:
                dt_ms = round((time.perf_counter() - t0) * 1000)
                tool_trace.append({"tool": block.name, "ms": dt_ms, "chars": 0, "error": True})
                log.exception("tool %s failed", block.name)
                tool_results.append({
                    "type": "tool_result",
                    "tool_use_id": block.id,
                    # Scrub: exception text (e.g. httpx errors) can echo a URL
                    # with embedded credentials.
                    "content": scrub(f"tool error: {type(e).__name__}: {e}"),
                    "is_error": True,
                })
                continue

            # Egress chokepoint: scrub secrets from EVERY tool result before it
            # reaches the model. The log tools already apply the allowlist; this
            # catches secrets surfaced by non-log tools (describe, get, repo files).
            content = result if isinstance(result, str) else json.dumps(result)
            tool_results.append({
                "type": "tool_result",
                "tool_use_id": block.id,
                "content": scrub(content),
            })

        messages.append({"role": "user", "content": tool_results})

    return {"error": "max_iterations_reached"}, _meta(settings.max_tool_iterations)


def triage_with_routing(alert_payload: dict) -> tuple[dict, dict]:
    """Cost-tuned triage front door: Haiku classifier → Sonnet triage → Opus escalation.

    1. (optional) A cheap Haiku classifier decides severity + whether this alert is
       worth triaging at all. Noise is dropped without burning a Sonnet investigation.
    2. Sonnet runs the full investigation (settings.triage_model).
    3. If the resulting confidence is in settings.triage_escalation_confidences, the
       investigation is re-run once with Opus (settings.escalation_model) for a
       stronger second opinion.

    Returns (report, meta). The meta carries a ``routing`` sub-dict describing what
    happened (classification, escalation) and aggregates cost across stages.
    """
    routing: dict = {"classified": False, "escalated": False}
    agg_cost = 0.0

    # 1. Classify (fail-open: classifier never silently drops a real alert).
    if settings.classifier_enabled:
        try:
            from ora.agents.classifier import classify

            classification, c_meta = classify(alert_payload)
            agg_cost += c_meta.get("cost_usd", 0.0)
            routing["classified"] = True
            routing["classification"] = {
                "severity": classification.severity,
                "category": classification.category,
                "should_triage": classification.should_triage,
                "rationale": classification.rationale,
            }
            if not classification.should_triage:
                routing["dropped_as_noise"] = True
                report = {
                    "probable_cause": f"Classified as non-actionable noise: {classification.rationale}",
                    "confidence": "low",
                    "evidence": [],
                    "recent_changes_in_blast_radius": [],
                    "suggested_actions": ["No action — alert classified as noise by Ora's pre-triage classifier."],
                    "runbook_references": [],
                    "key_log_lines": [],
                    "classified_as_noise": True,
                }
                return report, {"routing": routing, "estimated_cost_usd": round(agg_cost, 4)}
        except Exception:
            log.exception("classifier failed; proceeding to full triage")

    # 2. Sonnet triage.
    report, meta = run_triage(alert_payload, model=settings.triage_model)
    meta["model_used"] = settings.triage_model
    agg_cost += meta.get("estimated_cost_usd", 0.0)

    # 3. Escalate to Opus on low confidence.
    confidence = (report.get("confidence") or "").lower()
    if (
        confidence in [c.lower() for c in settings.triage_escalation_confidences]
        and settings.escalation_model != settings.triage_model
    ):
        log.info("triage confidence=%s → escalating to %s", confidence, settings.escalation_model)
        esc_report, esc_meta = run_triage(alert_payload, model=settings.escalation_model)
        esc_meta["model_used"] = settings.escalation_model
        agg_cost += esc_meta.get("estimated_cost_usd", 0.0)
        routing["escalated"] = True
        routing["sonnet_confidence"] = confidence
        # Prefer the escalated report; keep both metas for the audit trail.
        report, meta = esc_report, esc_meta
        meta["sonnet_meta"] = {k: v for k, v in (meta.get("sonnet_meta") or {}).items()}

    meta["routing"] = routing
    meta["estimated_cost_usd"] = round(agg_cost, 4)
    return report, meta


def save_report(alert_payload: dict, report: dict, meta: dict | None = None) -> Path:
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

    # Scrub the alert payload before writing to disk: annotations are
    # operator-controlled free text and may embed credentials or tokens.
    scrubbed_alert = json.loads(scrub(json.dumps(alert_payload)))
    payload: dict = {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "alert": scrubbed_alert,
        "report": report,
    }
    if meta is not None:
        payload["meta"] = meta

    path.write_text(json.dumps(payload, indent=2))

    log.info("report saved to %s", path)
    return path
