import json
import logging
import uuid
from dataclasses import dataclass, field, asdict
from datetime import datetime, timezone
from pathlib import Path

import anthropic

from ora.config import settings
from ora.caching import mark_rolling_cache
from ora.redaction import scrub
import ora.tools  # noqa: F401 — side-effect: populates TOOL_HANDLERS
from ora.tools.registry import TOOL_HANDLERS

log = logging.getLogger(__name__)

# Sonnet 4.6 per-million rates (planner runs on Sonnet; see agent.py note on
# why a flat approximation is used).
_COST_PER_M = {"input": 3.0, "output": 15.0, "cache_read": 0.30, "cache_write": 3.75}

def _compute_cost(u: dict) -> float:
    return round((
        u.get("input_tokens", 0) * _COST_PER_M["input"]
        + u.get("output_tokens", 0) * _COST_PER_M["output"]
        + u.get("cache_read_tokens", 0) * _COST_PER_M["cache_read"]
        + u.get("cache_write_tokens", 0) * _COST_PER_M["cache_write"]
    ) / 1_000_000, 6)

_REMEDIATION_SYSTEM_PROMPT = """\
You are Ora's remediation planner for Kubernetes infrastructure. A triage
report has already confirmed a high-confidence root cause. Your job: propose the
minimal Kubernetes manifest change that fixes it.

RULES
1. READ-ONLY investigation. Use kubectl_get and kubectl_describe to understand the
   current state. Use get_app_source + read_repo_file to inspect IaC. Maximum 6 tool
   calls total — you MUST call submit_remediation_plan before running out.
2. Propose a single, minimal claim YAML patch — only fields that must change.
3. Include rollback YAML (the original values to revert if needed).
4. Set staging_namespace to the EXACT namespace from the alert payload (e.g. "ora-test").
   Never invent a namespace like "ora-staging" — use only what is in the alert.
5. When ready, call submit_remediation_plan with the structured plan.
6. If you cannot determine a safe, minimal fix, call submit_remediation_plan with
   confidence=low and explain in action_summary.
7. Never propose kubectl apply, exec, delete, or any destructive operation.
8. NEVER include spec.selector in any Deployment or StatefulSet YAML — this field
   is immutable after creation and will cause apply to fail.
9. For crashloop caused by missing config (ConfigMap/Secret), the fix is ONLY the
   missing ConfigMap or Secret — not a Deployment patch. The Deployment already
   references it; just create the missing resource.
10. claim_yaml must be the minimal Kubernetes manifest(s) that resolve the root cause.
    Prefer standalone resources (ConfigMap, Secret) over Deployment patches.
11. Set target_workload to the name of the failing Deployment (e.g. the Deployment
    named in the alert). The pipeline seeds this workload into the sandbox and applies
    your fix on top, so it can confirm pods actually become Running.
12. Format action_summary for human readability: write it as short newline-separated
    lines or a numbered list (one step per line, each ending with an actual newline),
    NOT one long run-on paragraph. Lead with a one-line summary of the root cause,
    then the concrete steps.\
"""

_PLANNER_TOOLS = [
    {
        "name": "kubectl_get",
        "description": "Get Kubernetes resources as JSON (read-only).",
        "input_schema": {
            "type": "object",
            "properties": {
                "resource": {"type": "string", "description": "Resource type, e.g. deployment, configmap, pod"},
                "namespace": {"type": "string"},
                "name": {"type": "string", "description": "Optional specific name"},
            },
            "required": ["resource", "namespace"],
        },
    },
    {
        "name": "kubectl_describe",
        "description": "Describe a Kubernetes resource (read-only).",
        "input_schema": {
            "type": "object",
            "properties": {
                "resource": {"type": "string"},
                "namespace": {"type": "string"},
                "name": {"type": "string"},
            },
            "required": ["resource", "namespace", "name"],
        },
    },
    {
        "name": "read_repo_file",
        "description": "Read a file or list a directory from the infrastructure k8s repo.",
        "input_schema": {
            "type": "object",
            "properties": {
                "path": {"type": "string"},
            },
            "required": ["path"],
        },
    },
    {
        "name": "submit_remediation_plan",
        "description": (
            "Submit the final remediation plan. Call exactly once when ready."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "action_summary": {"type": "string"},
                "claim_yaml": {"type": "string"},
                "staging_namespace": {"type": "string"},
                "rollback_yaml": {"type": "string"},
                "confidence": {"type": "string", "enum": ["high", "medium", "low"]},
                "target_workload": {
                    "type": "string",
                    "description": "Name of the failing Deployment that should be seeded into the sandbox to validate the fix (e.g. 'demo-app'). Leave empty if the fix is not validated against a specific workload.",
                },
            },
            "required": [
                "action_summary",
                "claim_yaml",
                "staging_namespace",
                "rollback_yaml",
                "confidence",
            ],
        },
        # Cache control on the last tool keeps the whole planner tool list cached.
        "cache_control": {"type": "ephemeral"},
    },
]

_client: anthropic.Anthropic | None = None


def _get_client() -> anthropic.Anthropic:
    global _client
    if _client is None:
        _client = anthropic.Anthropic(api_key=settings.anthropic_api_key)
    return _client


@dataclass
class RemediationPlan:
    id: str
    created_at: str
    report_id: str
    alert_name: str
    action_summary: str
    claim_yaml: str
    staging_namespace: str
    rollback_yaml: str
    confidence: str
    target_workload: str = ""   # Deployment name to seed into the sandbox (e.g. "demo-app")
    approved: bool = False
    status: str = "pending"
    notes: str = ""
    pr_url: str = ""            # local PR-body artifact path (GitOps Phase 4)
    audit: dict = field(default_factory=dict)  # structured audit trail
    cost: dict = field(default_factory=dict)   # token usage + USD cost per agent phase


def _remediations_dir() -> Path:
    p = Path(settings.reports_dir) / "remediations"
    p.mkdir(parents=True, exist_ok=True)
    return p


def save_remediation(plan: RemediationPlan) -> Path:
    path = _remediations_dir() / f"{plan.id}.json"
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(asdict(plan), indent=2))
    tmp.replace(path)  # atomic on Linux — reader never sees a partial file
    return path


def load_remediation(plan_id: str) -> RemediationPlan | None:
    path = _remediations_dir() / f"{plan_id}.json"
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text())
        return RemediationPlan(**data)
    except Exception:
        log.exception("failed to load remediation %s", plan_id)
        return None


def list_remediations() -> list[RemediationPlan]:
    plans = []
    for f in _remediations_dir().glob("*.json"):
        try:
            data = json.loads(f.read_text())
            plans.append(RemediationPlan(**data))
        except Exception:
            log.warning("skipping malformed remediation file %s", f.name)
    plans.sort(key=lambda p: p.created_at, reverse=True)
    return plans


def run_remediation_planner(report: dict, alert_payload: dict) -> RemediationPlan | None:
    if not settings.remediation_enabled:
        return None
    if report.get("confidence") != "high":
        return None

    alert_name = (
        alert_payload.get("commonLabels", {}).get("alertname")
        or alert_payload.get("groupLabels", {}).get("alertname")
        or "unknown"
    )

    client = _get_client()
    _planner_tokens = {"input_tokens": 0, "output_tokens": 0,
                       "cache_read_tokens": 0, "cache_write_tokens": 0}

    def _accum(usage):
        _planner_tokens["input_tokens"] += getattr(usage, "input_tokens", 0)
        _planner_tokens["output_tokens"] += getattr(usage, "output_tokens", 0)
        _planner_tokens["cache_read_tokens"] += getattr(usage, "cache_read_input_tokens", 0)
        _planner_tokens["cache_write_tokens"] += getattr(usage, "cache_creation_input_tokens", 0)

    messages: list[dict] = [
        {
            "role": "user",
            # Scrub: the alert payload is operator-controlled free text and the
            # report can embed tool evidence — both pass the secret gate here.
            "content": scrub(
                "Triage report (high confidence):\n\n"
                f"```json\n{json.dumps(report, indent=2)}\n```\n\n"
                "Alert payload:\n\n"
                f"```json\n{json.dumps(alert_payload, indent=2)}\n```\n\n"
                "Propose a remediation plan."
            ),
        }
    ]

    # Up to MAX_INVESTIGATION free tool-using turns, then one final turn that
    # FORCES submit_remediation_plan so the planner always returns a plan instead
    # of burning its whole budget on investigation and ending with nothing.
    MAX_INVESTIGATION = 6

    try:
        for iteration in range(MAX_INVESTIGATION + 1):
            mark_rolling_cache(messages)
            force_submit = iteration == MAX_INVESTIGATION
            response = client.messages.create(
                model=settings.model,
                max_tokens=4096,
                system=[
                    {
                        "type": "text",
                        "text": _REMEDIATION_SYSTEM_PROMPT,
                        "cache_control": {"type": "ephemeral"},
                    }
                ],
                tools=_PLANNER_TOOLS,
                tool_choice=(
                    {"type": "tool", "name": "submit_remediation_plan"}
                    if force_submit
                    else {"type": "auto"}
                ),
                messages=messages,
            )

            _accum(response.usage)
            log.info(
                "remediation planner iteration=%d stop=%s",
                iteration,
                response.stop_reason,
            )

            if response.stop_reason == "end_turn":
                log.warning("remediation planner ended without calling submit_remediation_plan")
                return None

            if response.stop_reason != "tool_use":
                log.warning("remediation planner unexpected stop_reason: %s", response.stop_reason)
                return None

            messages.append({"role": "assistant", "content": response.content})

            tool_results = []
            plan_input: dict | None = None

            for block in response.content:
                if block.type != "tool_use":
                    continue

                if block.name == "submit_remediation_plan":
                    plan_input = block.input  # type: ignore[assignment]
                    break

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
                    log.exception("remediation tool %s failed", block.name)
                    tool_results.append({
                        "type": "tool_result",
                        "tool_use_id": block.id,
                        # Scrub: exception text can echo a URL with embedded creds.
                        "content": scrub(f"tool error: {type(e).__name__}: {e}"),
                        "is_error": True,
                    })
                    continue

                tool_results.append({
                    "type": "tool_result",
                    "tool_use_id": block.id,
                    # Egress chokepoint: planner tool results (kubectl dumps, repo
                    # files) must pass the secret scrub before reaching the API.
                    "content": scrub(result if isinstance(result, str) else json.dumps(result)),
                })

            if plan_input is not None:
                plan = RemediationPlan(
                    id=uuid.uuid4().hex,
                    created_at=datetime.now(timezone.utc).isoformat(),
                    report_id="",
                    alert_name=alert_name,
                    action_summary=plan_input.get("action_summary", ""),
                    claim_yaml=plan_input.get("claim_yaml", ""),
                    staging_namespace=plan_input.get("staging_namespace", ""),
                    rollback_yaml=plan_input.get("rollback_yaml", ""),
                    confidence=plan_input.get("confidence", "low"),
                    target_workload=plan_input.get("target_workload", ""),
                    cost={
                        "planner": {**_planner_tokens,
                                    "usd": _compute_cost(_planner_tokens)},
                    },
                )
                return plan

            if tool_results:
                messages.append({"role": "user", "content": tool_results})

        log.warning("remediation planner hit max iterations without submit_remediation_plan")
        return None

    except Exception:
        log.exception("remediation planner failed")
        return None
