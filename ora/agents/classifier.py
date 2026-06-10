"""
ClassifierAgent — uses Haiku to pre-triage alert payloads before the main triage loop.
Cheap: ~$0.001 per call. Forced tool_use pattern with submit_classification.
Fails OPEN: any parse/API error defaults to should_triage=True so real alerts are never dropped.
"""
from dataclasses import dataclass
import logging
import anthropic
from ora.config import settings
from ora.redaction import scrub

log = logging.getLogger(__name__)

@dataclass
class Classification:
    severity: str       # "critical" | "high" | "medium" | "low" | "noise"
    category: str       # short infra category, e.g. "rollout", "node", "storage", "network", "psql", "rabbit", "other"
    should_triage: bool  # False if it's clearly noise/non-actionable
    rationale: str

_CLASSIFIER_SYSTEM = """\
You are a fast triage classifier for INFRASTRUCTURE alerts only (Kubernetes, deployments, \
nodes, storage, networking, psql/rabbit infra health). You do NOT handle application \
business-logic issues. Given an Alertmanager payload, classify severity, infra category, \
and whether it warrants full triage.\
"""

_CLASSIFIER_TOOLS = [
    {
        "name": "submit_classification",
        "description": "Submit the classification and end the evaluation.",
        "input_schema": {
            "type": "object",
            "properties": {
                "severity": {
                    "type": "string",
                    "enum": ["critical", "high", "medium", "low", "noise"],
                },
                "category": {"type": "string"},
                "should_triage": {"type": "boolean"},
                "rationale": {"type": "string"},
            },
            "required": ["severity", "category", "should_triage", "rationale"],
        },
    },
]

# Haiku 4.5 pricing (per million tokens)
_COST_PER_M = {
    "input": 1.0,
    "output": 5.0,
    "cache_read": 0.1,
    "cache_write": 1.25,
}

_FAIL_OPEN = Classification(
    severity="high",
    category="other",
    should_triage=True,
    rationale="classifier failed; defaulting to triage",
)


def classify(alert_payload: dict) -> tuple[Classification, dict]:
    """Run ClassifierAgent on an Alertmanager payload. Returns (Classification, usage_dict).

    Fails open: any API or parse error returns a default Classification with
    should_triage=True so real alerts are never silently dropped.
    """
    client = anthropic.Anthropic(api_key=settings.anthropic_api_key)
    _usage = {"input_tokens": 0, "output_tokens": 0, "cache_read_tokens": 0, "cache_write_tokens": 0}

    try:
        response = client.messages.create(
            model=settings.classifier_model,
            max_tokens=512,
            system=_CLASSIFIER_SYSTEM,
            tools=_CLASSIFIER_TOOLS,
            tool_choice={"type": "tool", "name": "submit_classification"},
            # Scrub: Alertmanager annotations are operator-controlled free text
            # and can embed connection strings or tokens.
            messages=[{"role": "user", "content": scrub(f"Classify this alert payload:\n{alert_payload}")}],
        )

        _usage["input_tokens"] += getattr(response.usage, "input_tokens", 0)
        _usage["output_tokens"] += getattr(response.usage, "output_tokens", 0)
        _usage["cache_read_tokens"] += getattr(response.usage, "cache_read_input_tokens", 0)
        _usage["cache_write_tokens"] += getattr(response.usage, "cache_creation_input_tokens", 0)

        # Compute cost
        _usage["cost_usd"] = (
            _usage["input_tokens"] * _COST_PER_M["input"] / 1_000_000
            + _usage["output_tokens"] * _COST_PER_M["output"] / 1_000_000
            + _usage["cache_read_tokens"] * _COST_PER_M["cache_read"] / 1_000_000
            + _usage["cache_write_tokens"] * _COST_PER_M["cache_write"] / 1_000_000
        )

        for block in response.content:
            if block.type == "tool_use" and block.name == "submit_classification":
                severity = block.input.get("severity", "high")
                if severity not in ("critical", "high", "medium", "low", "noise"):
                    severity = "high"

                return Classification(
                    severity=severity,
                    category=block.input.get("category", "other"),
                    should_triage=bool(block.input.get("should_triage", True)),
                    rationale=block.input.get("rationale", ""),
                ), _usage

        # No tool_use block found — fail open
        log.warning("classifier response has no submit_classification tool_use block")
        return _FAIL_OPEN, _usage

    except Exception as e:
        log.warning("classifier failed: %s", e)
        return _FAIL_OPEN, _usage
