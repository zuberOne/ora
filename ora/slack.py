import json
import logging

import httpx

from ora.config import settings

log = logging.getLogger(__name__)

# Maps pipeline stage identifiers to Slack emoji and human-readable labels.
_STAGE_EMOJI: dict[str, str] = {
    "sandbox_ready":        ":package:",
    "applied":              ":arrow_up:",
    "verified":             ":white_check_mark:",
    "verification_failed":  ":x:",
    "decision":             ":scales:",
    "artifact_ready":       ":page_facing_up:",
    "escalated":            ":rotating_light:",
    "approved":             ":white_check_mark:",
    "blocked_shadow_mode":  ":no_entry:",
}

_STAGE_LABEL: dict[str, str] = {
    "sandbox_ready":        "Sandbox ready",
    "applied":              "Applied to sandbox",
    "verified":             "Verified healthy",
    "verification_failed":  "Verification failed",
    "decision":             "Decision made",
    "artifact_ready":       "Artifact ready",
    "escalated":            "Escalated",
    "approved":             "Approved",
    "blocked_shadow_mode":  "Blocked (shadow mode)",
}


def _report_link(report_id: str) -> str | None:
    """Return a deep-link URL to /reports/{report_id} when public_base_url is configured."""
    if settings.public_base_url:
        return f"{settings.public_base_url.rstrip('/')}/reports/{report_id}"
    return None


def post_to_slack(
    alert_payload: dict,
    report: dict,
    report_id: str | None = None,
) -> None:
    """Post a triage report (or resolved-alert notice) to Slack.

    Args:
        alert_payload: The raw Alertmanager webhook payload.
        report:        The triage result dict from triage_with_routing.
        report_id:     Optional filename of the saved report (e.g. "2024-01-01T00-00-00_MyAlert.json").
                       When supplied together with settings.public_base_url, a deep-link block is
                       appended so on-callers can jump straight to the UI.
    """
    alert_name = (
        alert_payload.get("commonLabels", {}).get("alertname", "Unknown Alert")
    )
    status = alert_payload.get("status", "firing")

    if "error" in report:
        text = f":warning: Ora failed for *{alert_name}*: `{report['error']}`"
        _send({"text": text})
        return

    # ── Resolved alert: compact single-section message ─────────────────────
    if status == "resolved":
        link = _report_link(report_id) if report_id else None
        text = f":white_check_mark: RESOLVED: {alert_name}"
        if link:
            text += f"\n<{link}|View full report>"
        _send({"text": text})
        return

    # ── Firing triage blocks ───────────────────────────────────────────────
    status_upper = status.upper()
    confidence = report.get("confidence", "low")
    confidence_emoji = {
        "high":   ":large_green_circle:",
        "medium": ":large_yellow_circle:",
        "low":    ":red_circle:",
    }.get(confidence, ":white_circle:")

    evidence_lines = "\n".join(
        f"• {e['observation']} ({e['source']})"
        for e in report.get("evidence", [])
    )
    actions_lines = "\n".join(
        f"{i+1}. {a}" for i, a in enumerate(report.get("suggested_actions", []))
    )
    runbooks = ", ".join(report.get("runbook_references", [])) or "none"

    blocks: list[dict] = [
        {
            "type": "header",
            "text": {"type": "plain_text", "text": f"🚨 {status_upper}: {alert_name}"},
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

    link = _report_link(report_id) if report_id else None
    if link:
        blocks.append({
            "type": "context",
            "elements": [{"type": "mrkdwn", "text": f"<{link}|View full report>"}],
        })

    _send({"blocks": blocks})


def post_pipeline_update(
    plan_id: str,
    stage: str,
    detail: str = "",
    report_id: str | None = None,
) -> None:
    """Post a compact pipeline-lifecycle notification to Slack.

    Args:
        plan_id:   The remediation plan ID.
        stage:     One of the known pipeline stage keys (see _STAGE_EMOJI).
                   Unknown values fall back to :information_source: + the raw string.
        detail:    Optional one-line detail appended below the stage heading.
        report_id: Optional report filename for a deep-link context element.
    """
    emoji = _STAGE_EMOJI.get(stage, ":information_source:")
    label = _STAGE_LABEL.get(stage, stage)

    text = f"*Remediation {plan_id}* — {emoji} {label}"
    if detail:
        text += f"\n{detail}"

    blocks: list[dict] = [
        {
            "type": "section",
            "text": {"type": "mrkdwn", "text": text},
        }
    ]

    link = _report_link(report_id) if report_id else None
    if link:
        blocks.append({
            "type": "context",
            "elements": [{"type": "mrkdwn", "text": f"<{link}|View full report>"}],
        })

    _send({"blocks": blocks})


def _send(payload: dict) -> None:
    if not settings.slack_webhook_url:
        log.info("SLACK (stdout fallback):\n%s", json.dumps(payload, indent=2))
        return
    try:
        r = httpx.post(settings.slack_webhook_url, json=payload, timeout=5)
        r.raise_for_status()
    except Exception:
        log.exception("Failed to post to Slack")
