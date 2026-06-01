#!/usr/bin/env python3
"""
Inject a test alert payload into the running Ora server via the webhook.

Usage:
    python scripts/test_run.py                 # BrokenWorkerDown
    python scripts/test_run.py --fake          # fake RabbitMQ alert (no infra needed)
    python scripts/test_run.py --crashloop     # CrashLoopBackOff
    python scripts/test_run.py --cascade       # DB-down cascade
    python scripts/test_run.py --configmap     # DemoAppDown (missing ConfigMap)

Requires the Ora server to be running: python -m ora.server
Reports appear at http://localhost:8023/reports
Remediations appear at http://localhost:8023/remediations
"""
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

ORA_WEBHOOK = "http://localhost:8023/webhook"

FAKE_ALERT = {
    "receiver": "ora",
    "status": "firing",
    "alerts": [
        {
            "status": "firing",
            "labels": {
                "alertname": "HighRabbitMQQueueDepth",
                "severity": "page",
                "namespace": "proving",
                "service": "rabbitmq",
            },
            "annotations": {
                "summary": "RabbitMQ proving queue depth is critically high",
                "description": "Queue depth is 8200, threshold is 1000. Queue has been growing for 12 minutes.",
            },
            "startsAt": "2026-05-29T02:43:00Z",
            "endsAt": "0001-01-01T00:00:00Z",
            "generatorURL": "http://victoriametrics/graph?expr=rabbitmq_queue_messages",
            "fingerprint": "abc123def456",
        }
    ],
    "groupLabels": {"alertname": "HighRabbitMQQueueDepth"},
    "commonLabels": {
        "alertname": "HighRabbitMQQueueDepth",
        "severity": "page",
        "namespace": "proving",
    },
    "commonAnnotations": {"summary": "RabbitMQ proving queue depth is critically high"},
    "externalURL": "http://alertmanager:9093",
    "version": "4",
    "groupKey": '{}:{alertname="HighRabbitMQQueueDepth"}',
}

LIVE_ALERT = {
    "receiver": "ora",
    "status": "firing",
    "alerts": [
        {
            "status": "firing",
            "labels": {
                "alertname": "BrokenWorkerDown",
                "severity": "page",
                "namespace": "ora-test",
                "service": "broken-worker",
                "deployment": "broken-worker",
            },
            "annotations": {
                "summary": "broken-worker deployment has 0 ready replicas",
                "description": (
                    "Deployment broken-worker in namespace ora-test has had 0 ready replicas "
                    "for more than 30 seconds. Pods are likely in ImagePullBackOff. "
                    "Check image: nonexistent-registry.invalid/broken-image:latest"
                ),
            },
            "startsAt": "2026-05-29T08:00:00Z",
            "endsAt": "0001-01-01T00:00:00Z",
            "generatorURL": "http://localhost:9090/graph?expr=kube_deployment_status_replicas_ready",
            "fingerprint": "live001",
        }
    ],
    "groupLabels": {"alertname": "BrokenWorkerDown"},
    "commonLabels": {
        "alertname": "BrokenWorkerDown",
        "severity": "page",
        "namespace": "ora-test",
    },
    "commonAnnotations": {"summary": "broken-worker deployment has 0 ready replicas"},
    "externalURL": "http://alertmanager:9093",
    "version": "4",
    "groupKey": '{}:{alertname="BrokenWorkerDown"}',
}

CRASHLOOP_ALERT = {
    "receiver": "ora",
    "status": "firing",
    "alerts": [
        {
            "status": "firing",
            "labels": {
                "alertname": "CrashWorkerCrashLooping",
                "severity": "page",
                "namespace": "ora-test",
                "service": "crash-worker",
            },
            "annotations": {
                "summary": "crash-worker pods are crash-looping",
                "description": (
                    "Pods in deployment crash-worker (namespace ora-test) have restarted "
                    "more than 3 times. Container exits with code 1 on startup. "
                    "Check logs for the root cause."
                ),
            },
            "startsAt": "2026-05-30T04:00:00Z",
            "endsAt": "0001-01-01T00:00:00Z",
            "generatorURL": "http://localhost:9090/graph?expr=kube_pod_container_status_restarts_total",
            "fingerprint": "crashloop001",
        }
    ],
    "groupLabels": {"alertname": "CrashWorkerCrashLooping"},
    "commonLabels": {
        "alertname": "CrashWorkerCrashLooping",
        "severity": "page",
        "namespace": "ora-test",
    },
    "commonAnnotations": {"summary": "crash-worker pods are crash-looping"},
    "externalURL": "http://alertmanager:9093",
    "version": "4",
    "groupKey": '{}:{alertname="CrashWorkerCrashLooping"}',
}

CASCADE_ALERT = {
    "receiver": "ora",
    "status": "firing",
    "alerts": [
        {
            "status": "firing",
            "labels": {
                "alertname": "FakePostgresDown",
                "severity": "page",
                "namespace": "ora-test",
                "service": "fake-postgres",
                "tier": "database",
            },
            "annotations": {
                "summary": "fake-postgres has 0 ready replicas",
                "description": (
                    "The fake-postgres deployment in ora-test has had 0 ready replicas "
                    "for more than 30 seconds. Downstream services depending on this "
                    "database may be affected."
                ),
            },
            "startsAt": "2026-05-30T04:10:00Z",
            "endsAt": "0001-01-01T00:00:00Z",
            "generatorURL": "http://localhost:9090/graph?expr=kube_deployment_status_replicas_ready",
            "fingerprint": "cascade001",
        },
        {
            "status": "firing",
            "labels": {
                "alertname": "FakeAppCrashLooping",
                "severity": "page",
                "namespace": "ora-test",
                "service": "fake-app",
                "tier": "application",
            },
            "annotations": {
                "summary": "fake-app pods are crash-looping",
                "description": (
                    "Pods in deployment fake-app (namespace ora-test) have restarted "
                    "more than 3 times. The app may be failing to connect to its "
                    "database dependency."
                ),
            },
            "startsAt": "2026-05-30T04:10:30Z",
            "endsAt": "0001-01-01T00:00:00Z",
            "generatorURL": "http://localhost:9090/graph?expr=kube_pod_container_status_restarts_total",
            "fingerprint": "cascade002",
        },
    ],
    "groupLabels": {"namespace": "ora-test"},
    "commonLabels": {
        "severity": "page",
        "namespace": "ora-test",
    },
    "commonAnnotations": {},
    "externalURL": "http://alertmanager:9093",
    "version": "4",
    "groupKey": '{}:{namespace="ora-test"}',
}

CONFIGMAP_ALERT = {
    "receiver": "ora",
    "status": "firing",
    "alerts": [
        {
            "status": "firing",
            "labels": {
                "alertname": "DemoAppDown",
                "severity": "page",
                "namespace": "ora-test",
                "deployment": "demo-app",
            },
            "annotations": {
                "summary": "demo-app has 0 ready replicas",
                "description": (
                    "Deployment demo-app in namespace ora-test has had 0 ready replicas for 30 seconds. "
                    "Pods are crash-looping with exit code 1. "
                    "Most likely cause: ConfigMap demo-app-config was deleted or is missing. "
                    'Check pod logs and events for: "config file not found: /config/settings.yaml"'
                ),
            },
            "startsAt": "2026-05-31T10:00:00Z",
            "endsAt": "0001-01-01T00:00:00Z",
            "generatorURL": "http://localhost:9090/graph?expr=kube_deployment_status_replicas_ready",
            "fingerprint": "configmap001",
        }
    ],
    "groupLabels": {"alertname": "DemoAppDown"},
    "commonLabels": {
        "alertname": "DemoAppDown",
        "severity": "page",
        "namespace": "ora-test",
    },
    "commonAnnotations": {"summary": "demo-app has 0 ready replicas"},
    "externalURL": "http://alertmanager:9093",
    "version": "4",
    "groupKey": '{}:{alertname="DemoAppDown"}',
}

SCENARIOS = {
    "broken":    (LIVE_ALERT,      "LIVE — BrokenWorkerDown (ImagePullBackOff)"),
    "fake":      (FAKE_ALERT,      "FAKE — HighRabbitMQQueueDepth (no infra needed)"),
    "crashloop": (CRASHLOOP_ALERT, "LIVE — CrashWorkerCrashLooping (exit 1 + logs)"),
    "cascade":   (CASCADE_ALERT,   "LIVE — FakePostgresDown + FakeAppCrashLooping (dependency cascade)"),
    "configmap": (CONFIGMAP_ALERT, "LIVE — DemoAppDown (missing ConfigMap demo-app-config)"),
}


def main():
    import httpx

    scenario = "broken"
    for flag in ("fake", "crashloop", "cascade", "configmap"):
        if f"--{flag}" in sys.argv:
            scenario = flag
            break

    alert, mode = SCENARIOS[scenario]

    print("=" * 60)
    print(f"ORA TEST — {mode}")
    print(f"Posting to {ORA_WEBHOOK}")
    print("=" * 60)

    try:
        r = httpx.post(ORA_WEBHOOK, json=alert, timeout=10)
        r.raise_for_status()
    except httpx.ConnectError:
        print(f"\nERROR: Could not connect to Ora at {ORA_WEBHOOK}")
        print("Is the server running?  python -m ora.server")
        sys.exit(1)

    print(f"\nWebhook accepted ({r.status_code}). Ora is investigating in the background.")
    print("\nWatch progress:")
    print("  Reports      → http://localhost:8023/reports")
    print("  Remediations → http://localhost:8023/remediations")
    print("  Server logs  → the terminal running python -m ora.server")
    print()
    print("Triage takes ~30s. Remediation plan appears automatically if confidence=high.")


if __name__ == "__main__":
    main()
