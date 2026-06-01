import json
import subprocess
import tempfile
import time

from ora.config import settings
from ora.tools.registry import TOOL_HANDLERS


def _run_kubectl(*args: str) -> tuple[str, int]:
    cmd = ["kubectl"]
    if settings.kubectl_context:
        cmd += ["--context", settings.kubectl_context]
    cmd += list(args)
    result = subprocess.run(cmd, capture_output=True, text=True, timeout=15)
    return result.stdout + result.stderr, result.returncode


def list_xrds() -> str:
    out, rc = _run_kubectl("get", "compositeresourcedefinitions", "-o", "json")
    if rc != 0:
        return f"kubectl error: {out.strip()}"
    try:
        data = json.loads(out)
        items = data.get("items", [])
        if not items:
            return "no XRDs found"
        lines = []
        for item in items:
            name = item.get("metadata", {}).get("name", "?")
            spec = item.get("spec", {})
            group = spec.get("group", "?")
            kind = spec.get("names", {}).get("kind", "?")
            conditions = item.get("status", {}).get("conditions", [])
            cond_type = conditions[0].get("type", "?") if conditions else "?"
            lines.append(f"{name} — {group}/{kind} — {cond_type}")
        return "\n".join(lines)
    except (json.JSONDecodeError, KeyError) as e:
        return f"parse error: {e}\n{out[:2000]}"


def get_claim(kind: str, namespace: str, name: str) -> str:
    out, rc = _run_kubectl("get", kind, name, "-n", namespace, "-o", "json")
    if rc != 0:
        err = out.strip()
        if "not found" in err.lower():
            return f"claim {kind}/{name} not found in {namespace}"
        return f"kubectl error: {err}"
    try:
        data = json.loads(out)
        trimmed = {
            "spec": data.get("spec", {}),
            "status": data.get("status", {}),
        }
        result = json.dumps(trimmed, indent=2)
        if len(result) > 4000:
            result = result[:4000] + "\n[truncated]"
        return result
    except (json.JSONDecodeError, KeyError) as e:
        return f"parse error: {e}\n{out[:2000]}"


TOOL_HANDLERS["list_xrds"] = list_xrds
TOOL_HANDLERS["get_claim"] = get_claim


def create_sandbox(name: str, ttl_minutes: int = 30) -> str:
    yaml_content = f"""apiVersion: ora.dev/v1alpha1
kind: SandboxEnvironment
metadata:
  name: {name}
  namespace: default
spec:
  sandboxName: {name}
  ttlMinutes: {ttl_minutes}
  resourceQuota: small
  targetNamespace: ora-test
"""
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", suffix=".yaml", delete=False
        ) as tmp:
            tmp.write(yaml_content)
            tmpfile = tmp.name

        out, rc = _run_kubectl("apply", "-f", tmpfile)
        if rc != 0:
            return f"kubectl apply error: {out.strip()}"

        sandbox_ns = f"{name}-sandbox"
        deadline = time.time() + 120
        while time.time() < deadline:
            ns_out, ns_rc = _run_kubectl(
                "get", "namespace", sandbox_ns, "--ignore-not-found"
            )
            if ns_rc == 0 and sandbox_ns in ns_out:
                return sandbox_ns
            time.sleep(5)
        return f"timeout waiting for namespace {sandbox_ns} to be created"
    except Exception as e:
        return f"error creating sandbox: {e}"


def seed_sandbox(workload: str, source_namespace: str, sandbox_namespace: str) -> str:
    """Copy a failing Deployment from source_namespace into the sandbox so the fix
    can be validated against a real workload. Strips cluster-specific metadata and
    the immutable status; keeps spec intact (selector is fine on a fresh create)."""
    try:
        out, rc = _run_kubectl(
            "get", "deployment", workload, "-n", source_namespace, "-o", "json"
        )
        if rc != 0:
            return f"seed: could not read deployment {workload} in {source_namespace}: {out.strip()[:300]}"

        dep = json.loads(out)
        # strip everything cluster/namespace-specific
        dep["metadata"]["namespace"] = sandbox_namespace
        for f in ("resourceVersion", "uid", "creationTimestamp", "generation", "managedFields"):
            dep["metadata"].pop(f, None)
        annotations = dep["metadata"].get("annotations", {})
        for a in list(annotations):
            if a.startswith("kubectl.kubernetes.io/") or a.startswith("argocd.argoproj.io/") or a.startswith("deployment.kubernetes.io/"):
                annotations.pop(a, None)
        dep.pop("status", None)

        with tempfile.NamedTemporaryFile(mode="w", suffix=".json", delete=False) as tmp:
            tmp.write(json.dumps(dep))
            tmpfile = tmp.name

        ap_out, ap_rc = _run_kubectl("apply", "-f", tmpfile, "-n", sandbox_namespace)
        if ap_rc != 0:
            return f"seed: apply failed: {ap_out.strip()[:300]}"
        return f"seeded {workload} into {sandbox_namespace}"
    except Exception as e:
        return f"error seeding sandbox: {e}"


def destroy_sandbox(name: str) -> str:
    try:
        out, rc = _run_kubectl(
            "delete", "sandboxenvironment", name, "--ignore-not-found"
        )
        if rc != 0:
            return f"kubectl delete error: {out.strip()}"
        return "destroyed"
    except Exception as e:
        return f"error destroying sandbox: {e}"


def apply_to_sandbox(yaml_str: str, namespace: str, dry_run: bool = True) -> str:
    try:
        # rewrite any hardcoded namespace in the YAML to the sandbox namespace
        import re
        yaml_str = re.sub(
            r"(^\s*namespace:\s*)(\S+)",
            lambda m: m.group(1) + namespace,
            yaml_str,
            flags=re.MULTILINE,
        )
        with tempfile.NamedTemporaryFile(
            mode="w", suffix=".yaml", delete=False
        ) as tmp:
            tmp.write(yaml_str)
            tmpfile = tmp.name

        cmd = ["kubectl"]
        if settings.kubectl_context:
            cmd += ["--context", settings.kubectl_context]
        # --server-side --force-conflicts handles partial manifests correctly:
        # no selector required, and image patches merge into existing Deployments.
        # Client-side apply fails with "field is immutable" when the fix omits
        # spec.selector, silently leaving the broken image unchanged.
        cmd += ["apply", "--server-side", "--force-conflicts", "-f", tmpfile, "-n", namespace]
        if dry_run:
            cmd += ["--dry-run=server"]

        result = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
        combined = (result.stdout + result.stderr).strip()
        if result.returncode != 0:
            return f"error (rc={result.returncode}): {combined[:2000]}"
        return combined[:2000]
    except Exception as e:
        return f"error applying to sandbox: {e}"


def wait_for_ready(
    deployment: str, namespace: str, timeout_seconds: int = 300
) -> str:
    deadline = time.time() + timeout_seconds
    while time.time() < deadline:
        try:
            out, rc = _run_kubectl(
                "get", "deployment", deployment, "-n", namespace, "-o", "json"
            )
            if rc != 0:
                return f"kubectl error: {out.strip()}"
            data = json.loads(out)
            status = data.get("status", {})
            replicas = status.get("replicas", 0)
            ready_replicas = status.get("readyReplicas", 0)
            if replicas > 0 and ready_replicas >= replicas:
                return "ready"
        except Exception as e:
            return f"error checking deployment: {e}"
        time.sleep(10)
    return "timeout"


TOOL_HANDLERS["create_sandbox"] = create_sandbox
TOOL_HANDLERS["destroy_sandbox"] = destroy_sandbox
TOOL_HANDLERS["apply_to_sandbox"] = apply_to_sandbox
TOOL_HANDLERS["wait_for_ready"] = wait_for_ready
