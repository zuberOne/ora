"""
DecisionAgent — uses Sonnet to decide promote/rollback/escalate.
Zero tool calls, pure reasoning. ~$0.02 per call.
"""
from dataclasses import dataclass
import json, logging
import anthropic
from ora.config import settings
from ora.agents.verifier import VerificationResult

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

Reply with a JSON object: {"action": "promote|rollback|escalate", "rationale": "...", "confidence": 0.0-1.0}
Be conservative. When in doubt, escalate.
"""

def decide(plan_summary: str, verification: VerificationResult) -> DecisionResult:
    """Run DecisionAgent. Returns DecisionResult."""
    client = anthropic.Anthropic(api_key=settings.anthropic_api_key)

    prompt = (
        f"Remediation plan: {plan_summary}\n\n"
        f"Verification result:\n"
        f"  healthy: {verification.healthy}\n"
        f"  confidence: {verification.confidence:.2f}\n"
        f"  reason: {verification.reason}\n"
        f"  pod_status: {verification.pod_status}\n"
        f"  metric_status: {verification.metric_status}\n\n"
        f"What is your decision? Reply with JSON only."
    )

    response = client.messages.create(
        model="claude-sonnet-4-6",
        max_tokens=512,
        system=_DECISION_SYSTEM,
        messages=[{"role": "user", "content": prompt}],
    )

    text = response.content[0].text.strip()
    # strip markdown code fences if model wrapped the JSON
    if text.startswith("```"):
        text = text.split("```")[1]
        if text.startswith("json"):
            text = text[4:]
        text = text.strip()
    try:
        data = json.loads(text)
        return DecisionResult(
            action=data.get("action", "escalate"),
            rationale=data.get("rationale", ""),
            confidence=float(data.get("confidence", 0.5)),
        )
    except (json.JSONDecodeError, KeyError) as e:
        log.warning("decision agent returned invalid JSON: %s", e)
        return DecisionResult(action="escalate", rationale=f"parse error: {text[:200]}", confidence=0.0)
