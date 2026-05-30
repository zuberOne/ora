#!/usr/bin/env python3
"""
cleanup.py — Delete test workloads created for ora demo scenarios.

Removes Deployments, Services, and PrometheusRules from ora-test.
Does NOT delete the namespace itself.

Usage:
    python3 scripts/cleanup.py --scenario broken|crashloop|cascade
    python3 scripts/cleanup.py --all
"""
import subprocess
import sys

NAMESPACE = "ora-test"
BASE = ["kubectl", "--context", "minikube", "-n", NAMESPACE]

SCENARIOS = {
    "broken": {
        "deployments": ["broken-worker"],
        "services": [],
        "prometheusrules": ["ora-test-alerts"],
    },
    "crashloop": {
        "deployments": ["crash-worker"],
        "services": [],
        "prometheusrules": ["ora-test-crashloop-alerts"],
    },
    "cascade": {
        "deployments": ["fake-postgres", "fake-app"],
        "services": ["fake-postgres"],
        "prometheusrules": ["ora-test-cascade-alerts"],
    },
}


def run(cmd: list[str]) -> None:
    print("  >>", " ".join(cmd))
    result = subprocess.run(cmd, capture_output=True, text=True)
    if result.returncode != 0 and "not found" not in result.stderr:
        print("    ", result.stderr.strip())
    elif result.stdout.strip():
        print("    ", result.stdout.strip())


def cleanup(scenario: str) -> None:
    cfg = SCENARIOS[scenario]
    print(f"\n[{scenario}] Cleaning up...")

    for name in cfg["deployments"]:
        run(BASE + ["delete", "deployment", name, "--ignore-not-found"])

    for name in cfg["services"]:
        run(BASE + ["delete", "service", name, "--ignore-not-found"])

    for name in cfg["prometheusrules"]:
        run(BASE + ["delete", "prometheusrule", name, "--ignore-not-found"])

    print(f"[{scenario}] Done.")


def main() -> None:
    args = sys.argv[1:]
    if not args or ("--scenario" not in args and "--all" not in args):
        print(__doc__)
        sys.exit(1)

    if "--all" in args and "--scenario" in args:
        print("Error: --all and --scenario are mutually exclusive.")
        sys.exit(1)

    print(f"=== cleanup.py — namespace: {NAMESPACE} ===")

    if "--all" in args:
        for scenario in SCENARIOS:
            cleanup(scenario)
    else:
        idx = args.index("--scenario")
        if idx + 1 >= len(args):
            print("Error: --scenario requires a value.")
            sys.exit(1)
        scenario = args[idx + 1]
        if scenario not in SCENARIOS:
            print(f"Error: unknown scenario '{scenario}'. Choose from: {', '.join(SCENARIOS)}")
            sys.exit(1)
        cleanup(scenario)

    print("\n=== Cleanup complete. ===")


if __name__ == "__main__":
    main()
