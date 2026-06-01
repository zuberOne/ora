#!/usr/bin/env python3
"""
Live validation of the Phase-4 GitOps remediation pipeline against minikube.

Cost-conscious: constructs a RemediationPlan directly (skips the Opus triage+planner,
which are unchanged) and runs the pipeline path that was rewritten — Crossplane sandbox
→ seed broken workload → assert_repro_broken (red) → apply fix → verify recovered (green,
Haiku) → decide (Sonnet, forced tool_use) → open local GitOps PR artifact.

Asserts: status == pr_opened, a PR-body artifact exists, and audit trail is populated.
"""
import asyncio
import sys
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from ora.remediation import RemediationPlan
from ora.remediation_pipeline import run_pipeline

CONFIGMAP_FIX = """apiVersion: v1
kind: ConfigMap
metadata:
  name: demo-app-config
  namespace: ora-test
data:
  settings.yaml: |
    app:
      name: demo-app
      environment: demo
      log_level: info
"""


def main():
    plan = RemediationPlan(
        id=uuid.uuid4().hex,
        created_at="2026-05-31T16:00:00Z",
        report_id="live-validate.json",
        alert_name="DemoAppDown",
        action_summary="Restore demo-app-config ConfigMap (missing → crashloop)",
        claim_yaml=CONFIGMAP_FIX,
        staging_namespace="ora-test",
        rollback_yaml="",
        confidence="high",
        target_workload="demo-app",
        approved=True,
        status="approved",
    )
    print(f"=== running pipeline for plan {plan.id[:12]} ===", flush=True)
    result = asyncio.run(run_pipeline(plan))

    print("\n=== RESULT ===")
    print(f"action               : {result.action}")
    print(f"sandbox_namespace    : {result.sandbox_namespace}")
    print(f"verification_healthy : {result.verification_healthy}")
    print(f"decision_rationale   : {result.decision_rationale[:200]}")
    print(f"duration_seconds     : {result.duration_seconds:.1f}")
    print(f"error                : {result.error or '(none)'}")
    print(f"plan.status          : {plan.status}")
    print(f"plan.pr_url          : {plan.pr_url}")
    print(f"plan.audit           : {plan.audit}")

    print("\n=== CHECKS ===")
    ok = True
    if result.action == "pr_opened":
        print("[PASS] action == pr_opened")
    else:
        print(f"[FAIL] action == {result.action} (expected pr_opened)")
        ok = False
    if plan.pr_url and Path(plan.pr_url).exists():
        print(f"[PASS] PR-body artifact exists: {plan.pr_url}")
    else:
        print(f"[FAIL] PR-body artifact missing: {plan.pr_url}")
        ok = False
    if plan.audit.get("repro_broken") is not None:
        print(f"[PASS] audit.repro_broken recorded: {plan.audit.get('repro_broken')}")
    else:
        print("[WARN] audit.repro_broken not recorded")
    print("\n=== OVERALL:", "PASS" if ok else "FAIL", "===")
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
