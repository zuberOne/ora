"""
DecisionAgent — uses Sonnet to decide promote/rollback/escalate.
Forced tool_use pattern with submit_decision. ~$0.02 per call.
"""
from dataclasses import dataclass
import logging
import anthropic
from ora.config import settings
from ora.agents.verifier import VerificationResult
from ora.redaction import scrub

log = logging.getLogger(__name__)

@dataclass
class DecisionResult:
    action: str   # "promote" | "rollback" | "escalate"
    rationale: str
    confidence: float = 1.0

_DECISION_SYSTEM = """\
You are the final safety gate before an infrastructure change is promoted to production.
Given a remediation plan and its sandbox verification result, decide:

- "promote": verification passed with high confidence, change is safe to apply to production
- "rollback": verification failed or low confidence, destroy sandbox and alert engineer
- "escalate": ambiguous result, keep sandbox alive for human inspection

Be conservative. When in doubt, escalate.
Call submit_decision with your decision, rationale, and confidence (0.0-1.0).
"""

_DECISION_TOOLS = [
    {
        "name": "submit_decision",
        "description": "Submit the decision and end the evaluation.",
        "input_schema": {
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["promote", "rollback", "escalate"]},
                "rationale": {"type": "string"},
                "confidence": {"type": "number"},
            },
            "required": ["action", "rationale", "confidence"],
        },
    },
]

def decide(plan_summary: str, verification: VerificationResult) -> tuple[DecisionResult, dict]:
    """Run DecisionAgent. Returns (DecisionResult, usage_dict)."""
    client = anthropic.Anthropic(api_key=settings.anthropic_api_key)
    _usage = {"input_tokens": 0, "output_tokens": 0, "cache_read_tokens": 0, "cache_write_tokens": 0}

    prompt = (
        f"Remediation plan: {plan_summary}\n\n"
        f"Verification result:\n"
        f"  healthy: {verification.healthy}\n"
        f"  confidence: {verification.confidence:.2f}\n"
        f"  reason: {verification.reason}\n"
        f"  pod_status: {verification.pod_status}\n"
        f"  metric_status: {verification.metric_status}\n\n"
        f"What is your decision?"
    )
    # pod_status embeds kubectl output — scrub before egress.
    prompt = scrub(prompt)

    try:
        response = client.messages.create(
            model=settings.decision_model,
            max_tokens=512,
            system=_DECISION_SYSTEM,
            tools=_DECISION_TOOLS,
            tool_choice={"type": "tool", "name": "submit_decision"},
            messages=[{"role": "user", "content": prompt}],
        )

        _usage["input_tokens"] += getattr(response.usage, "input_tokens", 0)
        _usage["output_tokens"] += getattr(response.usage, "output_tokens", 0)
        _usage["cache_read_tokens"] += getattr(response.usage, "cache_read_input_tokens", 0)
        _usage["cache_write_tokens"] += getattr(response.usage, "cache_creation_input_tokens", 0)

        # Look for submit_decision tool_use block
        for block in response.content:
            if block.type == "tool_use" and block.name == "submit_decision":
                action = block.input.get("action", "escalate")
                rationale = block.input.get("rationale", "")

                # Validate action is one of the allowed values
                if action not in ("promote", "rollback", "escalate"):
                    action = "escalate"

                # Clamp confidence to [0.0, 1.0]
                try:
                    confidence = float(block.input.get("confidence", 0.5))
                    confidence = max(0.0, min(1.0, confidence))
                except (ValueError, TypeError):
                    confidence = 0.5

                return DecisionResult(
                    action=action,
                    rationale=rationale,
                    confidence=confidence,
                ), _usage

        # No tool_use block found
        log.warning("decision agent response has no tool_use block")
        return DecisionResult(action="escalate", rationale="no tool_use block in response", confidence=0.0), _usage

    except Exception as e:
        log.warning("decision agent failed: %s", e)
        return DecisionResult(action="escalate", rationale=f"error: {str(e)[:200]}", confidence=0.0), _usage
