"""SMTP email notifications — channel-parallel twin of ora/slack.py.

Plain-text mail only: trivial to audit, renders everywhere. Report content is
already scrubbed upstream (save_report / API egress), so nothing here adds a
new redaction surface. Disabled until both ORA_SMTP_HOST and ORA_EMAIL_TO are
set; transport errors are swallowed so a notification can never break the
pipeline.
"""

import logging
import smtplib
from email.message import EmailMessage

from ora.config import settings
from ora.slack import _STAGE_LABEL, _report_link

log = logging.getLogger(__name__)


def email_report(
    alert_payload: dict,
    report: dict,
    report_id: str | None = None,
) -> None:
    """Email a triage report (or resolved-alert notice). Mirrors post_to_slack."""
    alert_name = (
        alert_payload.get("commonLabels", {}).get("alertname", "Unknown Alert")
    )
    status = alert_payload.get("status", "firing")

    if "error" in report:
        _send(
            f"[ora] ERROR: {alert_name}",
            f"Ora failed for {alert_name}: {report['error']}",
        )
        return

    link = _report_link(report_id) if report_id else None

    if status == "resolved":
        body = f"RESOLVED: {alert_name}"
        if link:
            body += f"\n\nFull report: {link}"
        _send(f"[ora] RESOLVED: {alert_name}", body)
        return

    confidence = report.get("confidence", "low")
    evidence = "\n".join(
        f"  - {e['observation']} ({e['source']})"
        for e in report.get("evidence", [])
    ) or "  none recorded"
    actions = "\n".join(
        f"  {i + 1}. {a}" for i, a in enumerate(report.get("suggested_actions", []))
    ) or "  none"
    runbooks = ", ".join(report.get("runbook_references", [])) or "none"

    lines = [
        f"{status.upper()}: {alert_name}",
        "",
        f"Probable cause ({confidence} confidence):",
        f"  {report.get('probable_cause', 'Unknown')}",
        "",
        "Evidence:",
        evidence,
    ]
    recent = report.get("recent_changes_in_blast_radius", [])
    if recent:
        lines += ["", "Recent changes in blast radius:"]
        lines += [f"  - {c}" for c in recent]
    lines += ["", "Suggested actions:", actions, "", f"Runbooks: {runbooks}"]
    if link:
        lines += ["", f"Full report: {link}"]

    _send(
        f"[ora] {status.upper()}: {alert_name} ({confidence} confidence)",
        "\n".join(lines),
    )


def email_pipeline_update(
    plan_id: str,
    stage: str,
    detail: str = "",
    report_id: str | None = None,
) -> None:
    """Email a compact pipeline-lifecycle notification. Mirrors post_pipeline_update."""
    label = _STAGE_LABEL.get(stage, stage)
    body = f"Remediation {plan_id} — {label}"
    if detail:
        body += f"\n{detail}"
    link = _report_link(report_id) if report_id else None
    if link:
        body += f"\n\nFull report: {link}"
    _send(f"[ora] Remediation {plan_id}: {label}", body)


def _send(subject: str, body: str) -> None:
    if not (settings.smtp_host and settings.email_to):
        log.info("EMAIL (stdout fallback): %s\n%s", subject, body)
        return
    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = settings.email_from or f"ora@{settings.smtp_host}"
    msg["To"] = ", ".join(settings.email_to)
    msg.set_content(body)
    try:
        with smtplib.SMTP(
            settings.smtp_host, settings.smtp_port, timeout=settings.http_timeout_seconds
        ) as smtp:
            if settings.smtp_starttls:
                smtp.starttls()
            if settings.smtp_username:
                smtp.login(settings.smtp_username, settings.smtp_password)
            smtp.send_message(msg)
    except Exception:
        log.exception("Failed to send email")
