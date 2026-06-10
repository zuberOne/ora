"""
VerifierAgent — uses Haiku to classify whether a sandbox remediation succeeded.
Cheap: ~$0.004 per call. Max 2 tool calls.

Also exposes assert_repro_broken() — a pure kubectl check (no Anthropic call) that
confirms a workload is actually in a BROKEN state before a fix is applied, closing the
circular-verification hole where seed+fix are constructed to succeed trivially.
"""
from dataclasses import dataclass
import json, logging
import anthropic
from ora.config import settings
from ora.caching import mark_rolling_cache
from ora.redaction import scrub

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
        "cache_control": {"type": "ephemeral"},
    },
]

def assert_repro_broken(sandbox_namespace: str, workload: str) -> bool:
    """Check whether *workload* in *sandbox_namespace* is in a BROKEN state.

    Uses kubectl_get (pods, namespace-scoped) — no Anthropic call, purely deterministic.

    Returns True  → workload is confirmed broken (zero Ready pods, pods in
                     CrashLoopBackOff / Error / ImagePullBackOff, or no pods at all).
    Returns False → workload already looks healthy (Running + Ready pods found),
                    meaning we could NOT reproduce the failure and a later "pass"
                    would prove nothing.

    Robustness:
    - Empty / missing pod list → broken (True).
    - Non-JSON kubectl output  → broken (True, logged as warning).
    - Any individual pod whose container state is CrashLoopBackOff, OOMKilled, Error,
      ImagePullBackOff, or whose "ready" flag is False counts as broken.
    - A pod is only considered healthy when its phase is Running AND all containers
      report ready=True.
    """
    from ora.tools.kubernetes import kubectl_get  # local import keeps module importable without k8s

    raw = kubectl_get(resource="pods", namespace=sandbox_namespace, label_selector=f"app={workload}")
    log.debug("assert_repro_broken raw kubectl output (ns=%s workload=%s): %s", sandbox_namespace, workload, raw[:400])

    try:
        pods = json.loads(raw)
    except json.JSONDecodeError:
        log.warning("assert_repro_broken: non-JSON kubectl output for %s/%s — treating as broken", sandbox_namespace, workload)
        return True

    if not pods:  # empty list → no pods → broken
        log.info("assert_repro_broken: no pods found for %s/%s — treating as broken", sandbox_namespace, workload)
        return True

    _BROKEN_REASONS = {"CrashLoopBackOff", "OOMKilled", "Error", "ImagePullBackOff",
                       "ErrImagePull", "CreateContainerError", "RunContainerError"}

    healthy_pods = 0
    for pod in pods:
        status = pod.get("status", {})
        phase = status.get("phase", "")
        container_statuses = status.get("containerStatuses", [])

        # Check explicit broken container states
        for cs in container_statuses:
            waiting = (cs.get("state") or {}).get("waiting") or {}
            terminated = (cs.get("state") or {}).get("terminated") or {}
            reason = waiting.get("reason", "") or terminated.get("reason", "")
            if reason in _BROKEN_REASONS:
                log.debug("assert_repro_broken: pod %s has broken container reason=%s", pod.get("name"), reason)
                # At least one container broken → whole pod is broken, keep looking for healthy ones
                break

        # A pod is healthy only when Running phase + all containers ready
        if phase == "Running" and container_statuses:
            all_ready = all(bool(cs.get("ready", False)) for cs in container_statuses)
            if all_ready:
                healthy_pods += 1

    is_broken = healthy_pods == 0
    log.info("assert_repro_broken: %s/%s healthy_pods=%d → broken=%s", sandbox_namespace, workload, healthy_pods, is_broken)
    return is_broken


def verify_sandbox(sandbox_namespace: str, alert_name: str, original_namespace: str) -> tuple["VerificationResult", dict]:
    """Run VerifierAgent against sandbox_namespace. Returns VerificationResult.

    Captures concrete pre/post pod evidence into pod_status and reason so the audit
    trail shows the actual pod state observed, not just a summary string.
    """
    from ora.tools.kubernetes import kubectl_get
    from ora.tools.prometheus import query_prometheus as qp

    # --- Pre-check: snapshot current pod state for audit evidence ---
    # Scrubbed at source: the snapshot is embedded in model prompts below.
    pre_pod_snapshot = scrub(kubectl_get(resource="pods", namespace=sandbox_namespace))
    log.info("verify_sandbox pre-check pods in %s: %s", sandbox_namespace, pre_pod_snapshot[:200])

    client = anthropic.Anthropic(api_key=settings.anthropic_api_key)
    _usage = {"input_tokens": 0, "output_tokens": 0, "cache_read_tokens": 0, "cache_write_tokens": 0}

    def _accum(u):
        _usage["input_tokens"] += getattr(u, "input_tokens", 0)
        _usage["output_tokens"] += getattr(u, "output_tokens", 0)
        _usage["cache_read_tokens"] += getattr(u, "cache_read_input_tokens", 0)
        _usage["cache_write_tokens"] += getattr(u, "cache_creation_input_tokens", 0)

    messages = [{"role": "user", "content": (
        f"First check pods in sandbox namespace '{sandbox_namespace}' using kubectl_get. "
        f"Healthy means pods are Running and Ready there. "
        f"If there are zero pods in '{sandbox_namespace}', return healthy=false — "
        f"no pods means the fix was not applied or the workload is not running. "
        f"Do NOT base healthy=true on the production alert being absent; "
        f"the sandbox must show positive evidence of health (Running/Ready pods). "
        f"Original alert for context: {alert_name} from namespace {original_namespace}. "
        f"Call submit_verification when done. Include the pod names and their phases/ready "
        f"status in the pod_status field so the audit trail is concrete."
    )}]

    for _ in range(3):  # max 3 iterations (2 tool calls + submit)
        mark_rolling_cache(messages)
        response = client.messages.create(
            model=settings.verifier_model,
            max_tokens=1024,
            system=[{"type": "text", "text": _VERIFIER_SYSTEM, "cache_control": {"type": "ephemeral"}}],
            tools=_VERIFIER_TOOLS,
            messages=messages,
        )
        _accum(response.usage)
        log.info("verifier iteration stop=%s", response.stop_reason)

        if response.stop_reason == "end_turn":
            return VerificationResult(
                healthy=False,
                confidence=0.3,
                reason="verifier ended without verdict",
                pod_status=f"pre-check snapshot: {pre_pod_snapshot[:500]}",
            ), _usage

        messages.append({"role": "assistant", "content": response.content})
        tool_results = []

        for block in response.content:
            if block.type != "tool_use":
                continue
            if block.name == "submit_verification":
                # Build result from LLM verdict, then enrich pod_status with pre-check
                # evidence if the LLM did not populate it with concrete data.
                result_kwargs = {k: block.input[k] for k in VerificationResult.__dataclass_fields__ if k in block.input}
                result = VerificationResult(**result_kwargs)
                # Prepend pre-check snapshot to pod_status so the audit trail always has
                # concrete evidence regardless of what the LLM summarised.
                if result.pod_status:
                    result.pod_status = f"pre:{pre_pod_snapshot[:300]} | post:{result.pod_status}"
                else:
                    result.pod_status = f"pre:{pre_pod_snapshot[:300]}"
                # Ensure reason references concrete pod evidence
                if result.healthy and "Running" not in result.reason and "Ready" not in result.reason:
                    result.reason = f"{result.reason} [pods observed: {pre_pod_snapshot[:200]}]"
                return result, _usage

            # Tool failures must not kill the pipeline: with observability degraded
            # (Prometheus/Loki down) the verifier should still reach a verdict from
            # whatever evidence it has — feed the error back instead of raising.
            try:
                if block.name == "kubectl_get":
                    result = kubectl_get(**block.input)
                elif block.name == "query_prometheus":
                    result = qp(**block.input)
                else:
                    result = f"unknown tool: {block.name}"
            except Exception as e:
                result = f"tool error: {type(e).__name__}: {e}"

            # Egress chokepoint: scrub secrets before the result reaches the API
            # (kubectl pod JSON can carry env values).
            tool_results.append({"type": "tool_result", "tool_use_id": block.id, "content": scrub(result if isinstance(result, str) else json.dumps(result))})

        messages.append({"role": "user", "content": tool_results})

    return VerificationResult(
        healthy=False,
        confidence=0.1,
        reason="max iterations reached without verdict",
        pod_status=f"pre-check snapshot: {pre_pod_snapshot[:500]}",
    ), _usage
