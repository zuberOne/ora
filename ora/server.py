import json
import logging
from datetime import datetime, timezone
from pathlib import Path

from contextlib import asynccontextmanager

import uvicorn
from fastapi import FastAPI, BackgroundTasks, Form, HTTPException
from fastapi.responses import HTMLResponse, RedirectResponse
from pydantic import BaseModel

from ora.agent import run_triage, save_report
from ora.alertmanager import AlertmanagerWebhook
from ora.config import settings
from ora.remediation import run_remediation_planner, save_remediation
from ora.remediation_pipeline import run_pipeline
from ora.slack import post_to_slack
from ora.sweeper import start_sweeper


@asynccontextmanager
async def lifespan(app: FastAPI):
    start_sweeper(app)
    yield


app = FastAPI(title="Ora", version="0.1.0", lifespan=lifespan)
log = logging.getLogger(__name__)

_dedup_cache: dict[str, datetime] = {}


class FeedbackRequest(BaseModel):
    accurate: bool
    note: str = ""


@app.get("/healthz")
async def healthz():
    return {"status": "ok"}


@app.post("/webhook")
async def webhook(payload: AlertmanagerWebhook, bg: BackgroundTasks):
    if payload.status != "firing":
        return {"ack": "ignored_resolved"}

    fingerprints = [a.fingerprint for a in payload.alerts]
    now = datetime.now(timezone.utc)
    window_seconds = settings.dedup_window_minutes * 60
    if fingerprints and all(
        fp in _dedup_cache and (now - _dedup_cache[fp]).total_seconds() < window_seconds
        for fp in fingerprints
    ):
        log.debug("deduplicated alert group %s", fingerprints)
        return {"ack": "deduplicated", "reason": "seen within window"}

    for fp in fingerprints:
        _dedup_cache[fp] = now

    bg.add_task(_handle, payload.model_dump())
    return {"ack": "queued", "alert_count": len(payload.alerts)}


_CONFIDENCE_COLOR = {
    "high": "#22c55e",    # green
    "medium": "#eab308",  # yellow
    "low": "#ef4444",     # red
}

_ASCII_LOGO = """
  ██████╗ ██████╗  █████╗
 ██╔═══██╗██╔══██╗██╔══██╗
 ██║   ██║██████╔╝███████║
 ██║   ██║██╔══██╗██╔══██║
 ╚██████╔╝██║  ██║██║  ██║
  ╚═════╝ ╚═╝  ╚═╝╚═╝  ╚═╝
  autonomous on-call agent"""

_BASE_STYLE = """
    body {
        background: #0f0f0f;
        color: #d4d4d4;
        font-family: 'Courier New', Courier, monospace;
        margin: 0;
        padding: 24px 32px;
        line-height: 1.6;
    }
    a { color: #60a5fa; text-decoration: none; }
    a:hover { text-decoration: underline; }
    h1 { color: #f5f5f5; font-size: 1.4rem; margin-bottom: 1.5rem; border-bottom: 1px solid #333; padding-bottom: 0.5rem; }
    h2 { color: #a3a3a3; font-size: 1rem; margin: 1.6rem 0 0.5rem; text-transform: uppercase; letter-spacing: 0.05em; }
    .badge {
        display: inline-block;
        padding: 2px 10px;
        border-radius: 4px;
        font-size: 0.75rem;
        font-weight: bold;
        color: #0f0f0f;
    }
    .card {
        background: #1a1a1a;
        border: 1px solid #2a2a2a;
        border-radius: 6px;
        padding: 16px 20px;
        margin-bottom: 12px;
    }
    pre {
        background: #111;
        border: 1px solid #2a2a2a;
        border-radius: 4px;
        padding: 12px;
        overflow-x: auto;
        white-space: pre-wrap;
        word-break: break-all;
        font-size: 0.85rem;
        color: #a3e635;
        margin: 0;
    }
    table { width: 100%; border-collapse: collapse; }
    th { text-align: left; color: #737373; font-weight: normal; padding: 6px 12px; border-bottom: 1px solid #2a2a2a; }
    td { padding: 10px 12px; border-bottom: 1px solid #1f1f1f; vertical-align: top; }
    tr:hover td { background: #1e1e1e; }
    .ts { color: #737373; font-size: 0.85rem; }
    .cause { max-width: 560px; }
    ul { margin: 0.4rem 0 0 1.2rem; padding: 0; }
    li { margin-bottom: 0.3rem; }
    .back { margin-bottom: 1.2rem; display: inline-block; font-size: 0.85rem; }
    .label { color: #737373; font-size: 0.8rem; margin-bottom: 2px; }
    .logo {
        color: #6366f1;
        font-size: 0.75rem;
        line-height: 1.2;
        white-space: pre;
        margin-bottom: 1.5rem;
        display: block;
    }
    .toolbar { display: flex; align-items: center; justify-content: space-between; margin-bottom: 1.2rem; border-bottom: 1px solid #333; padding-bottom: 0.8rem; }
    .toolbar h1 { margin: 0; border: none; padding: 0; }
    .btn-clear {
        background: transparent;
        border: 1px solid #7f1d1d;
        color: #ef4444;
        padding: 4px 14px;
        border-radius: 4px;
        cursor: pointer;
        font-family: inherit;
        font-size: 0.8rem;
        letter-spacing: 0.05em;
    }
    .btn-clear:hover { background: #7f1d1d22; }
    .feedback-btn {
        background: transparent;
        border: 1px solid #2a2a2a;
        color: #d4d4d4;
        padding: 5px 16px;
        border-radius: 4px;
        cursor: pointer;
        font-family: inherit;
        font-size: 0.85rem;
        margin-right: 8px;
    }
    .feedback-btn.accurate { border-color: #22c55e; color: #22c55e; }
    .feedback-btn.accurate:hover { background: #22c55e22; }
    .feedback-btn.inaccurate { border-color: #ef4444; color: #ef4444; }
    .feedback-btn.inaccurate:hover { background: #ef444422; }
    .feedback-note {
        background: #111;
        border: 1px solid #2a2a2a;
        border-radius: 4px;
        color: #d4d4d4;
        font-family: inherit;
        font-size: 0.85rem;
        padding: 6px 10px;
        width: 100%;
        box-sizing: border-box;
        margin-top: 10px;
    }
    .feedback-note:focus { outline: none; border-color: #60a5fa; }
"""


def _confidence_badge(confidence: str) -> str:
    color = _CONFIDENCE_COLOR.get(confidence.lower(), "#737373")
    return f'<span class="badge" style="background:{color}">{confidence.upper()}</span>'


def _escape(text: str) -> str:
    return (
        text.replace("&", "&amp;")
            .replace("<", "&lt;")
            .replace(">", "&gt;")
            .replace('"', "&quot;")
    )


def _meta_bar(meta: dict) -> str:
    if not meta:
        return ""
    iterations = meta.get("iterations", "?")
    inp = meta.get("input_tokens", 0)
    out = meta.get("output_tokens", 0)
    cache = meta.get("cache_read_tokens", 0)
    cost = meta.get("estimated_cost_usd", 0.0)
    return (
        f'<span class="ts" style="margin-left:1rem">'
        f'{iterations} iterations &middot; '
        f'{inp:,} in / {out:,} out / {cache:,} cache &middot; '
        f'${cost:.4f}'
        f'</span>'
    )


def _alert_name(data: dict) -> str:
    try:
        return data["alert"]["alerts"][0]["labels"].get(
            "alertname",
            data["alert"].get("groupLabels", {}).get("alertname", "Unknown"),
        )
    except (KeyError, IndexError):
        return "Unknown"


def _feedback_section(filename: str, feedback: dict | None) -> str:
    """Return the HTML block for the human-feedback section on the detail page."""
    fname_escaped = _escape(filename)
    action = f"/reports/{fname_escaped}/feedback"

    if feedback is not None:
        accurate = feedback.get("accurate")
        note = _escape(feedback.get("note", ""))
        at = _escape(feedback.get("at", ""))
        if accurate is True:
            verdict_html = '<span style="color:#22c55e;font-size:1.1rem">&#10003; Accurate</span>'
        else:
            verdict_html = '<span style="color:#ef4444;font-size:1.1rem">&#10007; Inaccurate</span>'
        note_html = f'<p style="margin:0.5rem 0 0;color:#a3a3a3">{note}</p>' if note else ""
        at_html = f'<span class="ts" style="margin-left:1rem">{at}</span>' if at else ""
        change_form = f"""
    <div id="feedback-change" style="margin-top:12px;display:none">
      <form method="post" action="{action}">
        <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap">
          <button type="submit" name="accurate" value="true" class="feedback-btn accurate">&#10003; Accurate</button>
          <button type="submit" name="accurate" value="false" class="feedback-btn inaccurate">&#10007; Inaccurate</button>
        </div>
        <input class="feedback-note" type="text" name="note" placeholder="Optional note..." value="{note}">
      </form>
    </div>
    <div id="feedback-recorded" style="margin-top:4px">
      {verdict_html}{at_html}
      {note_html}
      <span style="margin-left:1rem">
        <a href="#" onclick="document.getElementById('feedback-change').style.display='block';
                             document.getElementById('feedback-recorded').style.display='none';
                             return false" style="font-size:0.8rem">Change</a>
      </span>
    </div>"""
        return f'<h2>Was this report accurate?</h2>\n<div class="card">{change_form}</div>'

    # No feedback yet — show the voting form
    form_html = f"""
    <form method="post" action="{action}">
      <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap">
        <button type="submit" name="accurate" value="true" class="feedback-btn accurate">&#10003; Accurate</button>
        <button type="submit" name="accurate" value="false" class="feedback-btn inaccurate">&#10007; Inaccurate</button>
      </div>
      <input class="feedback-note" type="text" name="note" placeholder="Optional note...">
    </form>"""
    return f'<h2>Was this report accurate?</h2>\n<div class="card">{form_html}</div>'


@app.get("/reports", response_class=HTMLResponse)
async def list_reports() -> HTMLResponse:
    reports_dir = Path(settings.reports_dir)
    files = sorted(reports_dir.glob("*.json"), reverse=True)

    rows = []
    for f in files:
        try:
            data = json.loads(f.read_text())
        except Exception:
            continue
        ts = data.get("timestamp", "")
        alert_name = _alert_name(data)
        report = data.get("report", {})
        meta = data.get("meta", {})
        confidence = report.get("confidence", "")
        cause = _escape(report.get("probable_cause", ""))
        cost_str = f'${meta["estimated_cost_usd"]:.4f}' if meta.get("estimated_cost_usd") is not None else "—"
        iters_str = str(meta.get("iterations", "—"))
        feedback = data.get("feedback")
        if feedback is None:
            verdict_html = '<span style="color:#555">—</span>'
        elif feedback.get("accurate") is True:
            verdict_html = '<span style="color:#22c55e" title="Accurate">&#10003;</span>'
        else:
            verdict_html = '<span style="color:#ef4444" title="Inaccurate">&#10007;</span>'
        rows.append(
            f"""<tr>
              <td class="ts">{_escape(ts)}</td>
              <td><a href="/reports/{_escape(f.name)}">{_escape(alert_name)}</a></td>
              <td>{_confidence_badge(confidence)}</td>
              <td class="cause">{cause}</td>
              <td class="ts" style="white-space:nowrap">{iters_str} iter / {cost_str}</td>
              <td style="text-align:center;font-size:1.1rem">{verdict_html}</td>
            </tr>"""
        )

    rows_html = "\n".join(rows) if rows else '<tr><td colspan="6" style="color:#555;padding:20px">No reports found.</td></tr>'

    count = len(rows)
    html = f"""<!DOCTYPE html>
<html lang="en">
<head><meta charset="utf-8"><title>Ora — Reports</title>
<style>{_BASE_STYLE}</style>
</head>
<body>
<span class="logo">{_ASCII_LOGO}</span>
<div class="toolbar">
  <h1>Triage Reports <span style="color:#555;font-size:0.9rem">({count})</span></h1>
  <form method="post" action="/reports/clear" onsubmit="return confirm('Delete all {count} report(s)?')">
    <button class="btn-clear" type="submit">[ CLEAR ALL ]</button>
  </form>
</div>
<table>
  <thead><tr>
    <th>Timestamp</th><th>Alert</th><th>Confidence</th><th>Probable Cause</th><th>Cost</th><th>Verdict</th>
  </tr></thead>
  <tbody>{rows_html}</tbody>
</table>
</body></html>"""
    return HTMLResponse(content=html)


@app.post("/reports/clear")
async def clear_reports():
    reports_dir = Path(settings.reports_dir)
    deleted = 0
    for f in reports_dir.glob("*.json"):
        f.unlink()
        deleted += 1
    log.info("cleared %d report(s)", deleted)
    return RedirectResponse(url="/reports", status_code=303)


_STATUS_COLOR = {
    "pending": "#eab308",
    "approved": "#22c55e",
    "rejected": "#ef4444",
}


@app.get("/remediations", response_class=HTMLResponse)
async def list_remediations_ui() -> HTMLResponse:
    from ora.remediation import list_remediations
    plans = list_remediations()

    rows = []
    for p in plans:
        ts = _escape(p.created_at)
        alert = _escape(p.alert_name)
        action = _escape(p.action_summary)
        status_color = _STATUS_COLOR.get(p.status, "#737373")
        status_badge = f'<span class="badge" style="background:{status_color}">{p.status.upper()}</span>'
        rows.append(
            f"""<tr>
              <td class="ts">{ts}</td>
              <td><a href="/remediations/{_escape(p.id)}">{alert}</a></td>
              <td class="cause">{action}</td>
              <td>{_confidence_badge(p.confidence)}</td>
              <td>{status_badge}</td>
            </tr>"""
        )

    rows_html = (
        "\n".join(rows)
        if rows
        else '<tr><td colspan="5" style="color:#555;padding:20px">No remediation plans found.</td></tr>'
    )
    count = len(rows)

    html = f"""<!DOCTYPE html>
<html lang="en">
<head><meta charset="utf-8"><title>Ora — Remediations</title>
<style>{_BASE_STYLE}</style>
</head>
<body>
<span class="logo">{_ASCII_LOGO}</span>
<div class="toolbar">
  <h1>Remediation Plans <span style="color:#555;font-size:0.9rem">({count})</span></h1>
</div>
<table>
  <thead><tr>
    <th>Timestamp</th><th>Alert</th><th>Action</th><th>Confidence</th><th>Status</th>
  </tr></thead>
  <tbody>{rows_html}</tbody>
</table>
</body></html>"""
    return HTMLResponse(content=html)


@app.get("/remediations/{plan_id}", response_class=HTMLResponse)
async def get_remediation_ui(plan_id: str) -> HTMLResponse:
    if "/" in plan_id or "\\" in plan_id or plan_id.startswith("."):
        raise HTTPException(status_code=400, detail="Invalid plan id")

    from ora.remediation import load_remediation
    plan = load_remediation(plan_id)
    if plan is None:
        raise HTTPException(status_code=404, detail="Remediation plan not found")

    status_color = _STATUS_COLOR.get(plan.status, "#737373")
    status_badge = f'<span class="badge" style="background:{status_color}">{plan.status.upper()}</span>'

    action_buttons = ""
    if plan.status == "pending":
        action_buttons = f"""
<div style="margin-top:1rem;display:flex;gap:12px">
  <form method="post" action="/remediations/{_escape(plan_id)}/approve">
    <button class="feedback-btn accurate" type="submit">&#10003; Approve</button>
  </form>
  <form method="post" action="/remediations/{_escape(plan_id)}/reject">
    <button class="feedback-btn inaccurate" type="submit">&#10007; Reject</button>
  </form>
</div>"""

    html = f"""<!DOCTYPE html>
<html lang="en">
<head><meta charset="utf-8"><title>Ora — Remediation {_escape(plan_id[:8])}</title>
<style>{_BASE_STYLE}</style>
</head>
<body>
<a class="back" href="/remediations">← All remediations</a>
<h1>{_escape(plan.alert_name)}</h1>
<div style="margin-bottom:1rem">
  <span class="ts">{_escape(plan.created_at)}</span>&nbsp;&nbsp;
  {_confidence_badge(plan.confidence)}&nbsp;&nbsp;{status_badge}
</div>

<h2>Action Summary</h2>
<div class="card">{_escape(plan.action_summary)}</div>

<h2>Staging Namespace</h2>
<div class="card">{_escape(plan.staging_namespace)}</div>

<h2>Claim YAML</h2>
<div class="card"><pre>{_escape(plan.claim_yaml)}</pre></div>

<h2>Rollback YAML</h2>
<div class="card"><pre>{_escape(plan.rollback_yaml)}</pre></div>

{action_buttons}
</body></html>"""
    return HTMLResponse(content=html)


@app.post("/remediations/{plan_id}/approve")
async def approve_remediation(plan_id: str) -> RedirectResponse:
    if "/" in plan_id or "\\" in plan_id or plan_id.startswith("."):
        raise HTTPException(status_code=400, detail="Invalid plan id")

    from ora.remediation import load_remediation, save_remediation
    plan = load_remediation(plan_id)
    if plan is None:
        raise HTTPException(status_code=404, detail="Remediation plan not found")

    plan.approved = True
    plan.status = "approved"
    save_remediation(plan)
    log.info("remediation plan approved: %s", plan_id)
    return RedirectResponse(url=f"/remediations/{plan_id}", status_code=303)


@app.post("/remediations/{plan_id}/reject")
async def reject_remediation(plan_id: str) -> RedirectResponse:
    if "/" in plan_id or "\\" in plan_id or plan_id.startswith("."):
        raise HTTPException(status_code=400, detail="Invalid plan id")

    from ora.remediation import load_remediation, save_remediation
    plan = load_remediation(plan_id)
    if plan is None:
        raise HTTPException(status_code=404, detail="Remediation plan not found")

    plan.status = "rejected"
    save_remediation(plan)
    log.info("remediation plan rejected: %s", plan_id)
    return RedirectResponse(url=f"/remediations/{plan_id}", status_code=303)


@app.get("/reports/{filename}", response_class=HTMLResponse)
async def get_report(filename: str) -> HTMLResponse:
    # Prevent path traversal
    if "/" in filename or "\\" in filename or filename.startswith("."):
        raise HTTPException(status_code=400, detail="Invalid filename")

    reports_dir = Path(settings.reports_dir)
    path = reports_dir / filename
    if not path.exists() or not path.is_file():
        raise HTTPException(status_code=404, detail="Report not found")

    try:
        data = json.loads(path.read_text())
    except Exception:
        raise HTTPException(status_code=500, detail="Failed to parse report")

    ts = _escape(data.get("timestamp", ""))
    alert_name = _escape(_alert_name(data))
    report = data.get("report", {})
    meta = data.get("meta", {})
    confidence = report.get("confidence", "")
    cause = _escape(report.get("probable_cause", ""))

    # Evidence
    evidence_items = []
    for ev in report.get("evidence", []):
        obs = _escape(ev.get("observation", ""))
        src = _escape(ev.get("source", ""))
        det = _escape(ev.get("details", ""))
        evidence_items.append(f"""<div class="card">
      <div class="label">Source: {src}</div>
      <strong>{obs}</strong>
      {"<p style='margin:0.5rem 0 0;color:#a3a3a3'>" + det + "</p>" if det else ""}
    </div>""")

    # Key log lines
    log_blocks = []
    for entry in report.get("key_log_lines", []):
        src = _escape(entry.get("source", ""))
        lines = _escape(entry.get("lines", ""))
        log_blocks.append(f"""<div class="card">
      <div class="label" style="margin-bottom:6px">{src}</div>
      <pre>{lines}</pre>
    </div>""")

    # Suggested actions
    actions = "".join(
        f"<li>{_escape(a)}</li>" for a in report.get("suggested_actions", [])
    )

    # Recent changes
    changes = "".join(
        f"<li>{_escape(c)}</li>" for c in report.get("recent_changes_in_blast_radius", [])
    )

    # Runbook references — link path part to GitHub
    _RUNBOOK_BASE = "https://github.com/zuberOne/ora/blob/master/runbooks"

    def _runbook_item(ref: str) -> str:
        # ref format: "k8s/deployment-down — Step 4b (...)"
        path_part = ref.split(" —")[0].strip()
        label = _escape(ref)
        url = f"{_RUNBOOK_BASE}/{path_part}.md"
        return f'<li><a href="{url}" target="_blank">{label}</a></li>'

    runbooks = "".join(_runbook_item(r) for r in report.get("runbook_references", []))

    feedback_html = _feedback_section(filename, data.get("feedback"))

    # Tool trace collapsible block
    tool_trace_html = ""
    tool_trace = meta.get("tool_trace")
    if tool_trace:
        rows_tt = []
        for entry in tool_trace:
            row_style = ' style="color:#ef4444"' if entry.get("error") else ""
            rows_tt.append(
                f"<tr{row_style}>"
                f"<td>{_escape(entry.get('tool', ''))}</td>"
                f"<td>{entry.get('ms', 0)}</td>"
                f"<td>{entry.get('chars', 0):,}</td>"
                f"</tr>"
            )
        n = len(tool_trace)
        tool_trace_html = (
            f'<details style="margin-bottom:1rem">'
            f'<summary style="color:#737373;cursor:pointer;font-size:0.85rem">Tool trace ({n} calls)</summary>'
            f'<table style="margin-top:0.5rem;font-size:0.8rem">'
            f"<tr><th>Tool</th><th>ms</th><th>chars out</th></tr>"
            + "".join(rows_tt)
            + "</table></details>"
        )

    html = f"""<!DOCTYPE html>
<html lang="en">
<head><meta charset="utf-8"><title>Ora — {alert_name}</title>
<style>{_BASE_STYLE}</style>
</head>
<body>
<a class="back" href="/reports">← All reports</a>
<h1>{alert_name}</h1>
<div style="margin-bottom:1rem">
  <span class="ts">{ts}</span>&nbsp;&nbsp;{_confidence_badge(confidence)}
  {_meta_bar(meta)}
</div>

{tool_trace_html}
<h2>Probable Cause</h2>
<div class="card">{cause}</div>

{"<h2>Suggested Actions</h2><ul>" + actions + "</ul>" if actions else ""}

{"<h2>Runbook References</h2><ul>" + runbooks + "</ul>" if runbooks else ""}

{"<h2>Evidence</h2>" + chr(10).join(evidence_items) if evidence_items else ""}

{"<h2>Recent Changes in Blast Radius</h2><ul>" + changes + "</ul>" if changes else ""}

{"<h2>Key Log Lines</h2>" + chr(10).join(log_blocks) if log_blocks else ""}

{feedback_html}
</body></html>"""
    return HTMLResponse(content=html)


@app.post("/reports/{filename}/feedback")
async def post_feedback(
    filename: str,
    accurate: str = Form(...),
    note: str = Form(""),
) -> RedirectResponse:
    # Prevent path traversal
    if "/" in filename or "\\" in filename or filename.startswith("."):
        raise HTTPException(status_code=400, detail="Invalid filename")

    body = FeedbackRequest(accurate=accurate.lower() == "true", note=note)

    reports_dir = Path(settings.reports_dir)
    path = reports_dir / filename
    if not path.exists() or not path.is_file():
        raise HTTPException(status_code=404, detail="Report not found")

    try:
        data = json.loads(path.read_text())
    except Exception:
        raise HTTPException(status_code=500, detail="Failed to parse report")

    data["feedback"] = {
        "accurate": body.accurate,
        "note": body.note,
        "at": datetime.now(timezone.utc).isoformat(),
    }

    try:
        path.write_text(json.dumps(data, indent=2))
    except Exception:
        raise HTTPException(status_code=500, detail="Failed to write report")

    log.info("feedback recorded for %s: accurate=%s", filename, body.accurate)
    return RedirectResponse(url=f"/reports/{filename}", status_code=303)


def _handle(payload: dict) -> None:
    # Prune stale dedup cache entries (older than 2× the dedup window).
    cutoff = datetime.now(timezone.utc)
    max_age_seconds = settings.dedup_window_minutes * 60 * 2
    stale = [fp for fp, ts in _dedup_cache.items() if (cutoff - ts).total_seconds() > max_age_seconds]
    for fp in stale:
        _dedup_cache.pop(fp, None)

    try:
        report, meta = run_triage(payload)
        save_report(payload, report, meta)
        if settings.remediation_enabled:
            try:
                remediation_plan = run_remediation_planner(report, payload)
                if remediation_plan:
                    save_remediation(remediation_plan)
                    log.info("remediation plan saved: %s", remediation_plan.id)
                    if remediation_plan.approved:
                        import asyncio, threading
                        threading.Thread(
                            target=lambda: asyncio.run(run_pipeline(remediation_plan)),
                            daemon=True,
                        ).start()
                        log.info("remediation pipeline started: %s", remediation_plan.id)
            except Exception:
                log.exception("remediation planner failed")
        post_to_slack(payload, report)
    except Exception:
        log.exception("ora pipeline failed")


def main():
    logging.basicConfig(level=logging.INFO)
    uvicorn.run("ora.server:app", host="0.0.0.0", port=8023, reload=False)

if __name__ == "__main__":
    main()
