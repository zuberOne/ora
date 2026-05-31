"""
VerifierAgent — uses Haiku to classify whether a sandbox remediation succeeded.
Cheap: ~$0.004 per call. Max 2 tool calls.
"""
from dataclasses import dataclass
import json, logging
import anthropic
from ora.config import settings

log = logging.getLogger(__name__)

@dataclass
class VerificationResult:
    healthy: bool
    confidence: float   # 0.0 - 1.0
    reason: str
    pod_status: str = ""
    metric_status: str = ""

_VERIFIER_SYSTEM = """\
You are a Kubernetes health verifier. A remediation was applied to a sandbox namespace.
Determine if it succeeded by checking whether pods are actually Running and Ready in
the sandbox namespace.

PRIMARY check (required): call kubectl_get with resource="pods" and the sandbox namespace.
- If there are zero pods in the sandbox namespace, return healthy=false immediately.
  No pods means the fix was not applied or the workload is not running.
- If pods exist but none are Running/Ready, return healthy=false.
- Only if pods ARE Running and Ready should you consider the alert metric as secondary
  confirmation.

SECONDARY check (optional): if pods are healthy, you may call query_prometheus to see
whether the alert condition has also cleared. A still-firing alert lowers confidence but
should not override clear pod evidence of health.

Call submit_verification with your final verdict.

Be conservative: if unsure, return healthy=false.
"""

_VERIFIER_TOOLS = [
    {
        "name": "kubectl_get",
        "description": "Get Kubernetes resources.",
        "input_schema": {"type": "object", "properties": {"resource": {"type": "string"}, "namespace": {"type": "string"}}, "required": ["resource"]},
    },
    {
        "name": "query_prometheus",
        "description": "Run a PromQL query.",
        "input_schema": {"type": "object", "properties": {"query": {"type": "string"}, "duration": {"type": "string", "default": "5m"}}, "required": ["query"]},
    },
    {
        "name": "submit_verification",
        "description": "Submit the verification result and end the check.",
        "input_schema": {
            "type": "object",
            "properties": {
                "healthy": {"type": "boolean"},
                "confidence": {"type": "number"},
                "reason": {"type": "string"},
                "pod_status": {"type": "string"},
                "metric_status": {"type": "string"},
            },
            "required": ["healthy", "confidence", "reason"],
        },
    },
]

def verify_sandbox(sandbox_namespace: str, alert_name: str, original_namespace: str) -> VerificationResult:
    """Run VerifierAgent against sandbox_namespace. Returns VerificationResult."""
    from ora.tools.kubernetes import kubectl_get
    from ora.tools.prometheus import query_prometheus as qp

    client = anthropic.Anthropic(api_key=settings.anthropic_api_key)

    messages = [{"role": "user", "content": (
        f"First check pods in sandbox namespace '{sandbox_namespace}' using kubectl_get. "
        f"Healthy means pods are Running and Ready there. "
        f"If there are zero pods in '{sandbox_namespace}', return healthy=false — "
        f"no pods means the fix was not applied or the workload is not running. "
        f"Do NOT base healthy=true on the production alert being absent; "
        f"the sandbox must show positive evidence of health (Running/Ready pods). "
        f"Original alert for context: {alert_name} from namespace {original_namespace}. "
        f"Call submit_verification when done."
    )}]

    for _ in range(3):  # max 3 iterations (2 tool calls + submit)
        response = client.messages.create(
            model="claude-haiku-4-5-20251001",
            max_tokens=1024,
            system=_VERIFIER_SYSTEM,
            tools=_VERIFIER_TOOLS,
            messages=messages,
        )
        log.info("verifier iteration stop=%s", response.stop_reason)

        if response.stop_reason == "end_turn":
            return VerificationResult(healthy=False, confidence=0.3, reason="verifier ended without verdict")

        messages.append({"role": "assistant", "content": response.content})
        tool_results = []

        for block in response.content:
            if block.type != "tool_use":
                continue
            if block.name == "submit_verification":
                return VerificationResult(**{k: block.input[k] for k in VerificationResult.__dataclass_fields__ if k in block.input})

            if block.name == "kubectl_get":
                result = kubectl_get(**block.input)
            elif block.name == "query_prometheus":
                result = qp(**block.input)
            else:
                result = f"unknown tool: {block.name}"

            tool_results.append({"type": "tool_result", "tool_use_id": block.id, "content": result if isinstance(result, str) else json.dumps(result)})

        messages.append({"role": "user", "content": tool_results})

    return VerificationResult(healthy=False, confidence=0.1, reason="max iterations reached without verdict")
