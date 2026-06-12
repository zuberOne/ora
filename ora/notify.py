"""Notification fan-out.

Call sites notify once; every configured channel (Slack webhook, SMTP email)
receives the message and unconfigured channels no-op. Each backend swallows
its own transport errors, so notifying can never break the pipeline.
"""

from ora.mailer import email_pipeline_update, email_report
from ora.slack import post_pipeline_update, post_to_slack


def notify_report(
    alert_payload: dict,
    report: dict,
    report_id: str | None = None,
) -> None:
    post_to_slack(alert_payload, report, report_id)
    email_report(alert_payload, report, report_id)


def notify_pipeline_update(
    plan_id: str,
    stage: str,
    detail: str = "",
    report_id: str | None = None,
) -> None:
    post_pipeline_update(plan_id, stage, detail=detail, report_id=report_id)
    email_pipeline_update(plan_id, stage, detail=detail, report_id=report_id)
