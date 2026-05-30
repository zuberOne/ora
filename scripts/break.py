#!/usr/bin/env python3
"""
break.py — Reset a test scenario so its alert fires fresh.

Strategy per scenario:
  broken    — scale broken-worker to 0, then back to 2 (triggers fresh ImagePullBackOff)
  crashloop — scale crash-worker to 0, then back to 2 (triggers fresh CrashLoopBackOff)
  cascade   — scale fake-postgres + fake-app to 0, then back to 1 each (triggers fresh cascade)
"""

import argparse
import subprocess
import sys
import time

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


def scale(deployment: str, replicas: int) -> None:
    run(
        KUBECTL + ["scale", "deployment", deployment, f"--replicas={replicas}"],
        f"Scaling {deployment} to {replicas} replica(s)",
    )


def bounce(deployment: str, target_replicas: int = 2) -> None:
    """Scale to 0 then back to target to force a fresh restart."""
    scale(deployment, 0)
    print("     Waiting 3 s for pods to terminate...")
    time.sleep(3)
    scale(deployment, target_replicas)


def break_broken() -> None:
    print("\n[broken] Bouncing broken-worker (ImagePullBackOff scenario)...")
    bounce("broken-worker", target_replicas=2)
    print("[broken] Done — pods will enter ImagePullBackOff shortly.\n")


def break_crashloop() -> None:
    print("\n[crashloop] Bouncing crash-worker (CrashLoopBackOff scenario)...")
    bounce("crash-worker", target_replicas=2)
    print("[crashloop] Done — pods will enter CrashLoopBackOff shortly.\n")


def break_cascade() -> None:
    print("\n[cascade] Bouncing fake-postgres + fake-app (cascade failure scenario)...")
    # Scale everything down first
    scale("fake-app", 0)
    scale("fake-postgres", 0)
    print("     Waiting 3 s for pods to terminate...")
    time.sleep(3)
    # Bring postgres up (broken), then app
    scale("fake-postgres", 1)
    scale("fake-app", 1)
    print("[cascade] Done — fake-postgres will crash, fake-app will fail to connect.\n")


HANDLERS = {
    "broken": break_broken,
    "crashloop": break_crashloop,
    "cascade": break_cascade,
}


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Reset a test scenario so its Prometheus alert fires fresh."
    )
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument(
        "--scenario",
        choices=SCENARIOS,
        metavar="SCENARIO",
        help=f"Which scenario to break: {', '.join(SCENARIOS)}",
    )
    group.add_argument(
        "--all",
        action="store_true",
        help="Cycle through all scenarios in order",
    )
    args = parser.parse_args()

    targets = SCENARIOS if args.all else [args.scenario]

    print(f"=== break.py — namespace: {NAMESPACE} ===")
    for scenario in targets:
        HANDLERS[scenario]()

    print("=== All requested scenarios have been broken. ===")


if __name__ == "__main__":
    main()
