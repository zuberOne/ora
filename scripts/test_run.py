#!/usr/bin/env python3
"""
Smoke-test / live test script.

Two modes:
  --fake   Use a hardcoded RabbitMQ alert payload (no real infra needed)
  --live   Use the real BrokenWorkerDown alert firing in minikube/ora-test (default)

Requires ORA_ANTHROPIC_API_KEY to be set (or in .env).
Requires port-forward running for --live:
  kubectl --context minikube port-forward svc/kube-prom-kube-prometheus-prometheus 9090:9090 -n monitoring

Usage:
    cd /home/zuber/Repos/ora
    ORA_ANTHROPIC_API_KEY=sk-ant-... .venv/bin/python scripts/test_run.py
    ORA_ANTHROPIC_API_KEY=sk-ant-... .venv/bin/python scripts/test_run.py --fake
"""
import json
import logging
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s — %(message)s",
)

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
                    "Check pod logs and events for: \"config file not found: /config/settings.yaml\""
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
    # Pick scenario from args: --fake, --crashloop, --cascade, default broken
    scenario = "broken"
    for flag in ("fake", "crashloop", "cascade", "configmap"):
        if f"--{flag}" in sys.argv:
            scenario = flag
            break

    alert, mode = SCENARIOS[scenario]

    from ora.agent import run_triage, save_report

    print("=" * 60)
    print(f"ORA TEST — {mode}")
    print("=" * 60)
    print()

    report, meta = run_triage(alert)
    path = save_report(alert, report, meta)

    print()
    print("=" * 60)
    print("ORA REPORT")
    print("=" * 60)
    print(json.dumps(report, indent=2))
    print()
    print(f"iterations : {meta['iterations']}")
    print(f"tokens     : {meta['input_tokens']:,} in / {meta['output_tokens']:,} out / {meta['cache_read_tokens']:,} cache hit")
    print(f"cost       : ${meta['estimated_cost_usd']:.4f}")
    print(f"saved      → {path}")


if __name__ == "__main__":
    main()
