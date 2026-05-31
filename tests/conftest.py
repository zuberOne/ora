import pytest
import json
from unittest.mock import patch, MagicMock
from pathlib import Path

SAMPLE_ALERT = {
    "receiver": "ora",
    "status": "firing",
    "alerts": [
        {
            "status": "firing",
            "labels": {
                "alertname": "TestAlert",
                "namespace": "ora-test",
                "severity": "page",
            },
            "annotations": {"summary": "test", "description": "test alert"},
            "startsAt": "2026-01-01T00:00:00Z",
            "endsAt": "0001-01-01T00:00:00Z",
            "fingerprint": "test001",
        }
    ],
    "groupLabels": {"alertname": "TestAlert"},
    "commonLabels": {
        "alertname": "TestAlert",
        "severity": "page",
        "namespace": "ora-test",
    },
    "commonAnnotations": {},
    "externalURL": "http://alertmanager:9093",
    "version": "4",
    "groupKey": '{}:{alertname="TestAlert"}',
}


@pytest.fixture
def sample_alert():
    return SAMPLE_ALERT.copy()


@pytest.fixture
def sample_report():
    return {
        "probable_cause": "Test failure",
        "confidence": "high",
        "evidence": [
            {
                "observation": "test",
                "source": "kubectl_get",
                "details": "details",
            }
        ],
        "suggested_actions": ["1. Fix it"],
        "runbook_references": [],
        "key_log_lines": [],
    }
