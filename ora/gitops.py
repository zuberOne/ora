"""
Local-only GitOps remediation artifact generator.

Design
------
This module provides ``open_remediation_pr(plan) -> str``, which produces
reviewable artifacts on disk without touching git, gh, or any network:

1. Writes ``plan.claim_yaml`` to a target file under
   ``settings.gitops_repo_dir / settings.gitops_target_path``.
2. Computes a unified diff (stdlib ``difflib``) vs the previous file content.
3. Writes a PR-body markdown artifact to
   ``settings.gitops_artifacts_dir / remediation-<plan.id[:8]>.md``.
4. Returns the absolute path to that markdown file.

``settings.github_pr_enabled`` is the future hook for real GitHub PR
creation (via gh CLI or API).  Under the current harness all network and git
commands are blocked, so that flag is accepted in the interface but does NOT
change the code path — local-artifact generation always runs.

Concurrency
-----------
All file writes are serialised by an ``fcntl.flock`` exclusive lock on
``settings.gitops_artifacts_dir/.lock``.  This prevents a lost-update hazard
when two concurrent remediation pipelines target the same repo directory.

Secret safety
-------------
``settings.github_token`` is never logged or written to any artifact.
If ``plan.claim_yaml`` contains ``kind: Secret`` the PR body includes a
WARNING so reviewers know a Secret manifest is being templated.
"""

import difflib
import fcntl
import logging
import os
import re
import textwrap
from contextlib import contextmanager
from pathlib import Path
from typing import TYPE_CHECKING

from ora.config import settings

if TYPE_CHECKING:
    from ora.remediation import RemediationPlan

log = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------


def _artifacts_dir() -> Path:
    p = Path(settings.gitops_artifacts_dir)
    p.mkdir(parents=True, exist_ok=True)
    return p


def _target_file(plan: "RemediationPlan") -> Path:
    """Return the absolute target manifest path for *plan*.

    Name is derived from *target_workload* (preferred) or *alert_name*.
    Spaces / slashes are replaced with hyphens; result is lower-cased.
    """
    base = plan.target_workload or plan.alert_name or plan.id[:8]
    # Sanitise: keep only word chars and hyphens
    safe = re.sub(r"[^\w-]", "-", base).strip("-").lower()
    filename = f"{safe}-remediation.yaml"
    target_dir = Path(settings.gitops_repo_dir) / settings.gitops_target_path
    return target_dir / filename


@contextmanager
def _repo_lock():
    """Exclusive flock on the gitops artifacts lock file.

    Ensures that concurrent ``open_remediation_pr`` calls serialise their
    writes and avoid a lost-update hazard when two remediations target the
    same working tree.
    """
    lock_path = _artifacts_dir() / ".lock"
    lock_fh = open(lock_path, "w")
    try:
        fcntl.flock(lock_fh, fcntl.LOCK_EX)
        yield
    finally:
        fcntl.flock(lock_fh, fcntl.LOCK_UN)
        lock_fh.close()


def _compute_diff(old_content: str, new_content: str, filepath: str) -> str:
    """Return a unified diff string between *old_content* and *new_content*."""
    old_lines = old_content.splitlines(keepends=True)
    new_lines = new_content.splitlines(keepends=True)
    diff_lines = list(
        difflib.unified_diff(
            old_lines,
            new_lines,
            fromfile=f"a/{filepath}",
            tofile=f"b/{filepath}",
        )
    )
    return "".join(diff_lines) if diff_lines else "(no changes — content identical)"


def _render_audit(audit: dict) -> str:
    """Render the audit dict as a human-readable markdown section."""
    if not audit:
        return "_No audit evidence recorded._"

    lines: list[str] = []
    for key, value in audit.items():
        # Pretty-print nested dicts as indented YAML-like blocks
        if isinstance(value, dict):
            lines.append(f"**{key}:**")
            for k2, v2 in value.items():
                lines.append(f"  - `{k2}`: {v2}")
        elif isinstance(value, list):
            lines.append(f"**{key}:** {', '.join(str(v) for v in value)}")
        else:
            lines.append(f"**{key}:** {value}")
    return "\n".join(lines)


def _build_pr_body(
    plan: "RemediationPlan",
    branch_name: str,
    target_path: Path,
    diff_text: str,
) -> str:
    """Build the full PR-body markdown string."""
    secret_warning = ""
    if re.search(r"^\s*kind\s*:\s*Secret\b", plan.claim_yaml, re.MULTILINE):
        secret_warning = (
            "\n> **WARNING: This manifest contains a `kind: Secret`.**  "
            "Ensure the values are appropriately managed (e.g. sealed-secrets, "
            "external-secrets) before merging into a production branch.\n"
        )

    audit_section = _render_audit(plan.audit)

    # Indent action_summary to guarantee it renders as a blockquote / code block
    action_summary_block = textwrap.indent(plan.action_summary.strip(), "    ")

    body = f"""\
# Remediation PR — {plan.alert_name}

| Field | Value |
|---|---|
| Plan ID | `{plan.id}` |
| Alert | `{plan.alert_name}` |
| Target workload | `{plan.target_workload or "—"}` |
| Proposed branch | `{branch_name}` |
| Target file | `{target_path}` |
| Confidence | `{plan.confidence}` |
| Status | `{plan.status}` |

{secret_warning}
## Action Summary

```
{action_summary_block}
```

## Decision Rationale

{plan.notes or "_No additional notes._"}

## Proposed Change (unified diff)

```diff
{diff_text}
```

## Sandbox / Audit Evidence

{audit_section}

---
*Generated by Ora local-only GitOps — no git or network operations were performed.*
*To create a real PR, enable `ORA_GITHUB_PR_ENABLED=true` (future hook; harness currently blocks network).*
"""
    return body


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


def open_remediation_pr(plan: "RemediationPlan") -> str:
    """Produce local GitOps remediation artifacts for *plan*.

    Steps
    -----
    1. Derive a target manifest path from *plan.target_workload* / *plan.alert_name*.
    2. Read the existing file (empty string if absent) to produce a unified diff.
    3. Write *plan.claim_yaml* to the target path (creates parent dirs).
    4. Compute a branch name: ``gitops_branch_prefix + plan.id[:8]``.
    5. Write a PR-body markdown to ``gitops_artifacts_dir/remediation-<id[:8]>.md``
       containing: title, branch name, target path, diff, action summary,
       decision rationale, and audit evidence.
    6. Return the absolute path to the PR-body markdown (assigned to plan.pr_url
       by the caller).  Returns ``""`` on any failure.

    All writes are serialised by an exclusive ``fcntl.flock`` on
    ``gitops_artifacts_dir/.lock`` to prevent lost-update races.

    ``settings.github_pr_enabled`` is accepted but not acted upon — the harness
    blocks all git / gh / network commands, so the local-artifact path always runs.
    """
    try:
        target_path = _target_file(plan)
        branch_name = settings.gitops_branch_prefix + plan.id[:8]

        # Read existing content before acquiring the lock (read-only, safe)
        old_content: str
        if target_path.exists():
            try:
                old_content = target_path.read_text(encoding="utf-8")
            except OSError:
                old_content = ""
        else:
            old_content = ""

        new_content = plan.claim_yaml

        # Relative path for the diff header (nicer display)
        try:
            rel_path = str(target_path.relative_to(settings.gitops_repo_dir))
        except ValueError:
            rel_path = str(target_path)

        diff_text = _compute_diff(old_content, new_content, rel_path)

        pr_body = _build_pr_body(plan, branch_name, target_path, diff_text)

        artifacts_dir = _artifacts_dir()
        artifact_filename = f"remediation-{plan.id[:8]}.md"
        artifact_path = artifacts_dir / artifact_filename

        with _repo_lock():
            # Write the manifest fix
            target_path.parent.mkdir(parents=True, exist_ok=True)
            target_path.write_text(new_content, encoding="utf-8")
            log.info(
                "gitops: wrote manifest to %s (%d bytes)",
                target_path,
                len(new_content),
            )

            # Write the PR-body artifact
            artifact_path.write_text(pr_body, encoding="utf-8")
            log.info("gitops: wrote PR-body artifact to %s", artifact_path)

        return str(artifact_path)

    except Exception:
        # Log without leaking secrets: we specifically do NOT log plan.claim_yaml
        # or settings.github_token here.
        log.exception(
            "gitops: open_remediation_pr failed for plan %s alert=%s",
            plan.id,
            plan.alert_name,
        )
        return ""
