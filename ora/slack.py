import json
import logging

import httpx

from ora.config import settings

log = logging.getLogger(__name__)


def post_to_slack(alert_payload: dict, report: dict) -> None:
    alert_name = (
        alert_payload.get("commonLabels", {}).get("alertname", "Unknown Alert")
    )
    status = alert_payload.get("status", "firing").upper()

    if "error" in report:
        text = f":warning: Ora failed for *{alert_name}*: `{report['error']}`"
        _send({"text": text})
        return

    confidence = report.get("confidence", "low")
    confidence_emoji = {"high": ":large_green_circle:", "medium": ":large_yellow_circle:", "low": ":red_circle:"}.get(confidence, ":white_circle:")

    evidence_lines = "\n".join(
        f"• {e['observation']} ({e['source']})"
        for e in report.get("evidence", [])
    )
    actions_lines = "\n".join(
        f"{i+1}. {a}" for i, a in enumerate(report.get("suggested_actions", []))
    )
    runbooks = ", ".join(report.get("runbook_references", [])) or "none"

    blocks = [
        {
            "type": "header",
            "text": {"type": "plain_text", "text": f"🚨 {status}: {alert_name}"},
        },
        {
            "type": "section",
            "text": {
                "type": "mrkdwn",
                "text": (
                    f"*Probable cause* {confidence_emoji} ({confidence} confidence):\n"
                    f"{report.get('probable_cause', 'Unknown')}"
                ),
            },
        },
        {
            "type": "section",
            "text": {"type": "mrkdwn", "text": f"*Evidence*\n{evidence_lines or 'None recorded'}"},
        },
        {
            "type": "section",
            "text": {"type": "mrkdwn", "text": f"*Suggested actions*\n{actions_lines or 'None'}"},
        },
        {
            "type": "context",
            "elements": [{"type": "mrkdwn", "text": f"*Runbooks*: {runbooks}"}],
        },
    ]

    recent = report.get("recent_changes_in_blast_radius", [])
    if recent:
        changes_text = "\n".join(f"• {c}" for c in recent)
        blocks.insert(3, {
            "type": "section",
            "text": {"type": "mrkdwn", "text": f"*Recent changes in blast radius*\n{changes_text}"},
        })

    if not settings.slack_webhook_url:
        log.info("SLACK (stdout fallback):\n%s", json.dumps({"blocks": blocks}, indent=2))
        return

    try:
        r = httpx.post(settings.slack_webhook_url, json={"blocks": blocks}, timeout=5)
        r.raise_for_status()
    except Exception:
        log.exception("Failed to post to Slack")


def _send(payload: dict) -> None:
    if not settings.slack_webhook_url:
        log.info("SLACK (stdout fallback):\n%s", json.dumps(payload, indent=2))
        return
    try:
        r = httpx.post(settings.slack_webhook_url, json=payload, timeout=5)
        r.raise_for_status()
    except Exception:
        log.exception("Failed to post to Slack")
