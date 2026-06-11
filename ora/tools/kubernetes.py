import json
import subprocess
from ora.config import settings
from ora.redaction import redact_logs, scrub
from ora.tools.registry import TOOL_HANDLERS


def _run(*args: str, max_bytes: int = 32_000) -> str:
    cmd = ["kubectl"]
    if settings.kubectl_context:
        cmd += ["--context", settings.kubectl_context]
    cmd += list(args)
    result = subprocess.run(
        cmd, capture_output=True, text=True, timeout=settings.kubectl_timeout_seconds
    )
    out = result.stdout + result.stderr
    if len(out) > max_bytes:
        out = out[:max_bytes] + f"\n[truncated — {len(out) - max_bytes} bytes omitted]"
    return out.strip() or "(empty output)"


def kubectl_get(
    resource: str,
    namespace: str | None = None,
    name: str | None = None,
    label_selector: str | None = None,
) -> str:
    args = ["get", resource, "-o", "json"]
    if namespace:
        args += ["-n", namespace]
    else:
        args += ["--all-namespaces"]
    if name:
        args.append(name)
    if label_selector:
        args += ["-l", label_selector]
    raw = _run(*args)
    # Parse and trim to keep token count manageable
    try:
        data = json.loads(raw)
        items = data.get("items", [data])
        trimmed = []
        for item in items[:25]:
            trimmed.append({
                "name": item.get("metadata", {}).get("name"),
                "namespace": item.get("metadata", {}).get("namespace"),
                "status": item.get("status", {}),
                "spec_replicas": item.get("spec", {}).get("replicas"),
                "conditions": item.get("status", {}).get("conditions", [])[:5],
            })
        return json.dumps(trimmed, indent=2)
    except (json.JSONDecodeError, KeyError):
        return raw


def kubectl_describe(resource: str, namespace: str, name: str) -> str:
    # scrub() inline: describe output can embed env vars, event messages, or
    # echoed container args that carry credentials.
    return scrub(_run("describe", resource, name, "-n", namespace))


def kubectl_logs(pod: str, namespace: str, container: str | None = None, tail: int = 100) -> str:
    args = ["logs", pod, "-n", namespace, f"--tail={tail}"]
    if container:
        args += ["-c", container]
    raw = _run(*args)
    # Redaction boundary: only allowlisted sources (psql/rabbit) leave the cluster
    # with their log bodies intact; everything else is redacted to counts only.
    return redact_logs(source=pod, namespace=namespace, workload=container or pod, text=raw)


TOOL_HANDLERS["kubectl_get"] = kubectl_get
TOOL_HANDLERS["kubectl_describe"] = kubectl_describe
TOOL_HANDLERS["kubectl_logs"] = kubectl_logs
