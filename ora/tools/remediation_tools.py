import json
import subprocess
import tempfile
import time
from datetime import datetime, timezone, timedelta

import yaml

from ora.config import settings
from ora.tools.registry import TOOL_HANDLERS


def _run_kubectl(*args: str) -> tuple[str, int]:
    cmd = ["kubectl"]
    if settings.kubectl_context:
        cmd += ["--context", settings.kubectl_context]
    cmd += list(args)
    result = subprocess.run(cmd, capture_output=True, text=True, timeout=15)
    return result.stdout + result.stderr, result.returncode


# Kinds that are cluster-scoped and must never be namespace-rewritten.
_CLUSTER_SCOPED_KINDS = frozenset({
    "Namespace",
    "ClusterRole",
    "ClusterRoleBinding",
    "PersistentVolume",
    "CustomResourceDefinition",
})


def create_sandbox(name: str, ttl_minutes: int = 30) -> str:
    now = datetime.now(timezone.utc)
    expires = now + timedelta(minutes=ttl_minutes)
    created_at = now.strftime("%Y-%m-%dT%H:%M:%SZ")
    expires_at = expires.strftime("%Y-%m-%dT%H:%M:%SZ")
    ns_name = f"{name}-sandbox"

    docs = [
        {
            "apiVersion": "v1",
            "kind": "Namespace",
            "metadata": {
                "name": ns_name,
                "labels": {
                    "ora.dev/sandbox": "true",
                    "ora.dev/managed-by": "ora",
                },
                "annotations": {
                    "ora.dev/expires-at": expires_at,
                    "ora.dev/created-at": created_at,
                },
            },
        },
        {
            "apiVersion": "v1",
            "kind": "ResourceQuota",
            "metadata": {
                "name": "ora-sandbox-quota",
                "namespace": ns_name,
            },
            "spec": {
                "hard": {
                    "requests.cpu": "2",
                    "requests.memory": "2Gi",
                    "limits.cpu": "4",
                    "limits.memory": "4Gi",
                    "pods": "10",
                },
            },
        },
        {
            "apiVersion": "v1",
            "kind": "LimitRange",
            "metadata": {
                "name": "ora-sandbox-limits",
                "namespace": ns_name,
            },
            "spec": {
                "limits": [
                    {
                        "type": "Container",
                        "default": {
                            "cpu": "500m",
                            "memory": "512Mi",
                        },
                        "defaultRequest": {
                            "cpu": "100m",
                            "memory": "128Mi",
                        },
                    }
                ],
            },
        },
        {
            # Grant the ora SA write access INSIDE this sandbox only: bind the
            # ora-sandbox-writer ClusterRole (deploy/rbac/ora-remediator.yaml)
            # into the new namespace. Dies with the namespace. Under a
            # cluster-admin dev kubeconfig this is a harmless no-op grant; under
            # the restricted ora SA it is what makes seed/apply possible at all.
            "apiVersion": "rbac.authorization.k8s.io/v1",
            "kind": "RoleBinding",
            "metadata": {
                "name": "ora-sandbox-writer",
                "namespace": ns_name,
                "labels": {
                    "ora.dev/managed-by": "ora",
                },
            },
            "subjects": [
                {
                    "kind": "ServiceAccount",
                    "name": "ora",
                    "namespace": "ora-system",
                }
            ],
            "roleRef": {
                "kind": "ClusterRole",
                "name": "ora-sandbox-writer",
                "apiGroup": "rbac.authorization.k8s.io",
            },
        },
    ]

    try:
        yaml_content = yaml.safe_dump_all(docs, default_flow_style=False)
        with tempfile.NamedTemporaryFile(
            mode="w", suffix=".yaml", delete=False
        ) as tmp:
            tmp.write(yaml_content)
            tmpfile = tmp.name

        out, rc = _run_kubectl("apply", "-f", tmpfile)
        if rc != 0:
            return f"kubectl apply error: {out.strip()}"

        ns_out, ns_rc = _run_kubectl("get", "namespace", ns_name)
        if ns_rc == 0 and ns_name in ns_out:
            return ns_name
        return f"namespace {ns_name} not found after apply: {ns_out.strip()}"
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
    # Accept either bare plan name or the full "{name}-sandbox" form.
    ns_name = name if name.endswith("-sandbox") else f"{name}-sandbox"
    try:
        out, rc = _run_kubectl("get", "namespace", ns_name, "-o", "json")
        if rc != 0:
            return f"kubectl error: {out.strip()}"

        data = json.loads(out)
        labels = data.get("metadata", {}).get("labels", {})
        if labels.get("ora.dev/sandbox") != "true":
            return (
                f"safety check failed: namespace {ns_name} does not carry label "
                "ora.dev/sandbox=true; refusing delete"
            )

        del_out, del_rc = _run_kubectl("delete", "namespace", ns_name)
        if del_rc != 0:
            return f"kubectl delete error: {del_out.strip()}"
        return "destroyed"
    except Exception as e:
        return f"error destroying sandbox: {e}"


def apply_to_sandbox(yaml_str: str, namespace: str, dry_run: bool = True) -> str:
    try:
        docs = list(yaml.safe_load_all(yaml_str))
        out_docs = []
        for doc in docs:
            if not isinstance(doc, dict):
                # Non-dict documents (None, plain strings) pass through unchanged.
                out_docs.append(doc)
                continue
            kind = doc.get("kind", "")
            if kind in _CLUSTER_SCOPED_KINDS:
                return (
                    f"error: refusing to apply cluster-scoped kind '{kind}' to a sandbox "
                    "namespace; remove it from the manifest or apply it separately"
                )
            # Ensure metadata exists and stamp the target namespace.
            if "metadata" not in doc or doc["metadata"] is None:
                doc["metadata"] = {}
            doc["metadata"]["namespace"] = namespace
            out_docs.append(doc)

        rewritten = yaml.safe_dump_all(out_docs, default_flow_style=False)

        with tempfile.NamedTemporaryFile(
            mode="w", suffix=".yaml", delete=False
        ) as tmp:
            tmp.write(rewritten)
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
