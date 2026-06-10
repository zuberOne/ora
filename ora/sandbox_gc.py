"""Garbage-collect expired Ora sandbox namespaces.

Ora is external to the cluster, so this TTL check survives cluster degradation
(unlike an in-cluster controller). The orchestrator wires gc_expired_sandboxes()
into the APScheduler tick; this module only contains the pure logic.
"""
import json
import logging
from datetime import datetime, timezone

from ora.tools.remediation_tools import _run_kubectl, destroy_sandbox

logger = logging.getLogger(__name__)


def gc_expired_sandboxes() -> str:
    """Delete namespaces labelled ``ora.dev/sandbox=true`` whose expiry has passed.

    Returns a one-line human-readable summary, e.g.::

        checked 3 sandboxes, deleted 1 expired (ora-abc123-sandbox)

    Never deletes a namespace if the expiry annotation is absent or malformed —
    a parse failure is logged and the namespace is skipped.
    """
    out, rc = _run_kubectl(
        "get", "namespaces", "-l", "ora.dev/sandbox=true", "-o", "json"
    )
    if rc != 0:
        return f"gc error: kubectl get namespaces failed: {out.strip()[:500]}"

    try:
        data = json.loads(out)
    except json.JSONDecodeError as exc:
        return f"gc error: failed to parse kubectl output: {exc}"

    items = data.get("items", [])
    checked = len(items)
    deleted: list[str] = []
    now = datetime.now(timezone.utc)

    for ns_obj in items:
        ns_name = ns_obj.get("metadata", {}).get("name", "<unknown>")
        annotations = ns_obj.get("metadata", {}).get("annotations") or {}
        expires_at_str = annotations.get("ora.dev/expires-at")

        if not expires_at_str:
            logger.warning(
                "gc: namespace %s has no ora.dev/expires-at annotation, skipping",
                ns_name,
            )
            continue

        try:
            # Python 3.11+ accepts the trailing Z directly; replace it for
            # compatibility with any back-ports that run tests.
            expires_at = datetime.fromisoformat(
                expires_at_str.replace("Z", "+00:00")
            )
        except ValueError as exc:
            logger.warning(
                "gc: namespace %s has malformed ora.dev/expires-at %r: %s, skipping",
                ns_name,
                expires_at_str,
                exc,
            )
            continue

        if now <= expires_at:
            logger.debug("gc: namespace %s not yet expired (expires %s)", ns_name, expires_at_str)
            continue

        logger.info("gc: namespace %s expired at %s, deleting", ns_name, expires_at_str)
        result = destroy_sandbox(ns_name)
        if result == "destroyed":
            deleted.append(ns_name)
        else:
            logger.error("gc: failed to delete %s: %s", ns_name, result)

    deleted_count = len(deleted)
    if deleted:
        deleted_str = ", ".join(deleted)
        return f"checked {checked} sandboxes, deleted {deleted_count} expired ({deleted_str})"
    return f"checked {checked} sandboxes, deleted 0 expired"
