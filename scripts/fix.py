#!/usr/bin/env python3
"""
fix.py — Patch a test scenario so its alert clears.

Fixes applied per scenario:
  broken    — patch broken-worker image to busybox:1.36 (valid image, pulls cleanly)
  crashloop — patch crash-worker command to ["sh", "-c", "echo ok; sleep 3600"]
  cascade   — patch fake-postgres command to ["sh", "-c", "echo postgres ready; sleep 3600"]
              (fake-app will reconnect successfully once postgres stays up)
"""

import argparse
import json
import subprocess
import sys

NAMESPACE = "ora-test"
KUBECTL = ["kubectl", "--context", "minikube", "-n", NAMESPACE]

SCENARIOS = ["broken", "crashloop", "cascade"]


def run(cmd: list[str], description: str) -> subprocess.CompletedProcess:
    print(f"  >> {description}")
    print(f"     {' '.join(cmd)}")
    result = subprocess.run(cmd, capture_output=True, text=True)
    if result.returncode != 0:
        print(f"  ERROR: {result.stderr.strip()}", file=sys.stderr)
        sys.exit(1)
    if result.stdout.strip():
        print(f"     {result.stdout.strip()}")
    return result


def patch_json(resource: str, patch: dict) -> None:
    """Apply a strategic-merge patch to a resource."""
    run(
        KUBECTL + ["patch", resource, "--type=strategic", f"--patch={json.dumps(patch)}"],
        f"Patching {resource}",
    )


def rollout_status(deployment: str) -> None:
    """Wait for a rollout to complete (best-effort, non-fatal)."""
    print(f"  >> Waiting for rollout: {deployment}")
    result = subprocess.run(
        KUBECTL + ["rollout", "status", f"deployment/{deployment}", "--timeout=60s"],
        capture_output=True,
        text=True,
    )
    if result.returncode == 0:
        print(f"     {result.stdout.strip()}")
    else:
        # Non-fatal — just report; the fix may still be in progress.
        print(f"     (rollout not yet complete — {result.stderr.strip()})")


def fix_broken() -> None:
    print("\n[broken] Fixing broken-worker — patching image to busybox:1.36...")
    patch = {
        "spec": {
            "template": {
                "spec": {
                    "containers": [
                        {
                            "name": "broken-worker",
                            "image": "busybox:1.36",
                            "command": ["sh", "-c", "echo worker ok; sleep 3600"],
                        }
                    ]
                }
            }
        }
    }
    patch_json("deployment/broken-worker", patch)
    rollout_status("broken-worker")
    print("[broken] Fix applied — ImagePullBackOff should clear.\n")


def fix_crashloop() -> None:
    print("\n[crashloop] Fixing crash-worker — patching command so it no longer exits 1...")
    patch = {
        "spec": {
            "template": {
                "spec": {
                    "containers": [
                        {
                            "name": "crash-worker",
                            "command": ["sh", "-c", "echo ok; sleep 3600"],
                        }
                    ]
                }
            }
        }
    }
    patch_json("deployment/crash-worker", patch)
    rollout_status("crash-worker")
    print("[crashloop] Fix applied — CrashLoopBackOff should clear.\n")


def fix_cascade() -> None:
    print("\n[cascade] Fixing fake-postgres — patching command so it stays up...")
    patch = {
        "spec": {
            "template": {
                "spec": {
                    "containers": [
                        {
                            "name": "fake-postgres",
                            "command": ["sh", "-c", "echo postgres ready; sleep 3600"],
                        }
                    ]
                }
            }
        }
    }
    patch_json("deployment/fake-postgres", patch)
    rollout_status("fake-postgres")
    print("[cascade] fake-postgres is healthy — fake-app should recover automatically.\n")


HANDLERS = {
    "broken": fix_broken,
    "crashloop": fix_crashloop,
    "cascade": fix_cascade,
}


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Patch a test scenario so its Prometheus alert clears."
    )
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument(
        "--scenario",
        choices=SCENARIOS,
        metavar="SCENARIO",
        help=f"Which scenario to fix: {', '.join(SCENARIOS)}",
    )
    group.add_argument(
        "--all",
        action="store_true",
        help="Fix all scenarios in order",
    )
    args = parser.parse_args()

    targets = SCENARIOS if args.all else [args.scenario]

    print(f"=== fix.py — namespace: {NAMESPACE} ===")
    for scenario in targets:
        HANDLERS[scenario]()

    print("=== All requested scenarios have been fixed. ===")


if __name__ == "__main__":
    main()
