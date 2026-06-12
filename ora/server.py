import json
import logging
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

from contextlib import asynccontextmanager

import uvicorn
from fastapi import FastAPI, BackgroundTasks, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from pydantic import BaseModel

from ora.agent import triage_with_routing, save_report
from ora.alertmanager import AlertmanagerWebhook
from ora.config import settings
from ora.remediation import run_remediation_planner, save_remediation
from ora.remediation_pipeline import run_pipeline
from ora.notify import notify_report
from ora.sweeper import start_sweeper
from ora.watchdog import start_watchdog
from ora import store


@asynccontextmanager
async def lifespan(app: FastAPI):
    if not settings.api_token:
        log.warning(
            "ORA_API_TOKEN is EMPTY — all routes (webhook, approve/run, reports) "
            "are UNAUTHENTICATED. Never expose this port without a token."
        )
    store.init_db()
    start_sweeper(app)
    # Ora's external-vantage payoff: detect when the k8s API itself is unreachable.
    start_watchdog(app, _handle)
    yield


app = FastAPI(title="Ora", version="0.1.0", lifespan=lifespan)
log = logging.getLogger(__name__)


@app.middleware("http")
async def auth_middleware(request: Request, call_next):
    """Require 'Authorization: Bearer <api_token>' on every route except GET /healthz.

    When settings.api_token is empty the middleware is a no-op (dev mode).
    """
    token = settings.api_token
    if token and request.url.path != "/healthz":
        auth_header = request.headers.get("Authorization", "")
        if auth_header != f"Bearer {token}":
            return JSONResponse(
                status_code=401,
                content={"detail": "Unauthorized"},
            )
    return await call_next(request)


_dedup_cache: dict[str, datetime] = {}

# Per-namespace locks so one incident → one pipeline. If a triage/remediation is
# already in flight for a namespace, a concurrent alert for the same namespace is
# dropped rather than spawning a second plan + pipeline (addresses the sweeper↔webhook
# race). Cross-process/restart dedup is out of scope (in-memory only — known limitation).
_ns_locks: dict[str, threading.Lock] = {}
_ns_locks_guard = threading.Lock()


def _get_ns_lock(ns: str) -> threading.Lock:
    with _ns_locks_guard:
        if ns not in _ns_locks:
            _ns_locks[ns] = threading.Lock()
        return _ns_locks[ns]


def _payload_namespace(payload: dict) -> str:
    """Best-effort namespace extraction from an Alertmanager-style payload."""
    for key in ("commonLabels", "groupLabels"):
        ns = (payload.get(key) or {}).get("namespace")
        if ns:
            return ns
    alerts = payload.get("alerts") or []
    if alerts:
        return (alerts[0].get("labels") or {}).get("namespace", "unknown")
    return "unknown"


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
    if fingerprints and all(
        store.seen_recently(fp, settings.dedup_window_minutes)
        for fp in fingerprints
    ):
        log.debug("deduplicated alert group %s", fingerprints)
        return {"ack": "deduplicated", "reason": "seen within window"}

    # Derive alert_name / namespace for store metadata (best-effort).
    _ns = _payload_namespace(payload.model_dump())
    _aname = ""
    if payload.alerts:
        _aname = (payload.alerts[0].labels or {}).get("alertname", "")
    for fp in fingerprints:
        store.mark_seen(fp, alert_name=_aname, namespace=_ns)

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

_NAV = f"""<nav style="display:flex;gap:2rem;align-items:center;padding:0.6rem 0 0.8rem;margin-bottom:1rem;border-bottom:1px solid #2a2a2a;font-size:1.05rem">
  <pre style="color:#6366f1;font-size:0.85rem;line-height:1.15;margin:0;white-space:pre">{_ASCII_LOGO}</pre>
  <a href="/reports" style="color:#a3a3a3;text-decoration:none;font-weight:600">Alerts</a>
  <a href="/remediations" style="color:#a3a3a3;text-decoration:none;font-weight:600">Remediations</a>
</nav>"""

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
    return (
        f'<span style="display:inline-flex;align-items:center;gap:6px;font-size:0.85rem;color:#d4d4d4">'
        f'<span style="width:9px;height:9px;border-radius:50%;background:{color};display:inline-block"></span>'
        f'{_escape(confidence.upper())}</span>'
    )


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
<meta http-equiv="refresh" content="10">
<style>{_BASE_STYLE}</style>
</head>
<body>
{_NAV}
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
    # pipeline progress
    "creating_sandbox": "#3b82f6",
    "seeding": "#3b82f6",
    "dry_run": "#3b82f6",
    "applying": "#3b82f6",
    "waiting": "#3b82f6",
    "verifying": "#3b82f6",
    "deciding": "#3b82f6",
    "promoting": "#3b82f6",
    # terminal verdicts
    "promoted": "#22c55e",
    "rolled_back": "#f97316",
    "escalated": "#eab308",
    "failed": "#ef4444",
}

# Statuses that represent a positive verdict — rendered with a green dot.
_POSITIVE_STATUS = {"promoted", "approved"}


def _status_marker(status: str) -> str:
    """Render a status as a colored dot + label. Positive verdicts get a green dot."""
    color = _STATUS_COLOR.get(status, "#737373")
    if status in _POSITIVE_STATUS:
        color = "#22c55e"
    return (
        f'<span style="display:inline-flex;align-items:center;gap:6px;font-size:0.85rem;color:#d4d4d4">'
        f'<span style="width:9px;height:9px;border-radius:50%;background:{color};display:inline-block"></span>'
        f'{_escape(status.upper())}</span>'
    )


def _render_cost(cost: dict) -> str:
    if not cost:
        return ""
    rows = []
    phases = [("planner", "Planner (Opus)"), ("verifier", "Verifier (Haiku)"), ("decision", "Decision (Sonnet)")]
    for key, label in phases:
        if key not in cost:
            continue
        c = cost[key]
        rows.append(
            f'<tr><td style="color:#a3a3a3;padding:4px 12px 4px 0">{label}</td>'
            f'<td style="padding:4px 8px">{c.get("input_tokens",0):,} in / {c.get("output_tokens",0):,} out</td>'
            f'<td style="padding:4px 0;color:#d4d4d4">${c.get("usd",0):.4f}</td></tr>'
        )
    total = cost.get("total_usd", 0)
    rows.append(
        f'<tr style="border-top:1px solid #333"><td style="padding:6px 12px 2px 0;color:#d4d4d4"><strong>Total</strong></td>'
        f'<td></td><td style="padding:6px 0;color:#22c55e"><strong>${total:.4f}</strong></td></tr>'
    )
    return f'<div class="card"><table style="border-collapse:collapse;font-size:0.85rem">{"".join(rows)}</table></div>'


@app.get("/remediations", response_class=HTMLResponse)
async def list_remediations_ui() -> HTMLResponse:
    from ora.remediation import list_remediations
    plans = list_remediations()

    rows = []
    for p in plans:
        ts = _escape(p.created_at)
        alert = _escape(p.alert_name)
        action = _escape(p.action_summary)
        status_badge = _status_marker(p.status)
        approve_btn = ""
        if p.status == "pending":
            approve_btn = f"""
              <form method="post" action="/remediations/{_escape(p.id)}/approve" style="display:inline">
                <button class="feedback-btn accurate" type="submit" style="padding:2px 10px;font-size:0.8rem">&#10003; Approve</button>
              </form>
              <form method="post" action="/remediations/{_escape(p.id)}/reject" style="display:inline;margin-left:4px">
                <button class="feedback-btn inaccurate" type="submit" style="padding:2px 10px;font-size:0.8rem">&#10007; Reject</button>
              </form>"""
        delete_btn = f"""
              <form method="post" action="/remediations/{_escape(p.id)}/delete"
                    style="display:inline;margin-left:4px"
                    onsubmit="return confirm('Delete this remediation plan?')">
                <button class="btn-clear" type="submit"
                        style="padding:2px 8px;font-size:0.75rem">&#x2715;</button>
              </form>"""
        total_usd = p.cost.get("total_usd") if p.cost else None
        cost_cell = (f'<span style="color:#a3a3a3">${total_usd:.4f}</span>' if total_usd is not None
                     else '<span style="color:#555">—</span>')
        rows.append(
            f"""<tr>
              <td class="ts">{ts}</td>
              <td><a href="/remediations/{_escape(p.id)}">{alert}</a></td>
              <td class="cause">{action}</td>
              <td>{_confidence_badge(p.confidence)}</td>
              <td>{status_badge}</td>
              <td>{cost_cell}</td>
              <td>{approve_btn}{delete_btn}</td>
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
<meta http-equiv="refresh" content="10">
<style>{_BASE_STYLE}</style>
</head>
<body>
{_NAV}
<div class="toolbar">
  <h1>Remediation Plans <span style="color:#555;font-size:0.9rem">({count})</span></h1>
</div>
<table>
  <thead><tr>
    <th>Timestamp</th><th>Alert</th><th>Action</th><th>Confidence</th><th>Status</th><th>Cost</th><th>Actions</th>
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

    status_badge = _status_marker(plan.status)

    edit_form = f"""
<div id="edit-form" style="display:none;margin-top:1.5rem">
<form method="post" action="/remediations/{_escape(plan_id)}/edit">
  <div style="margin-bottom:0.75rem">
    <label style="display:block;font-size:0.8rem;color:#a3a3a3;margin-bottom:4px">Action Summary</label>
    <textarea name="action_summary" rows="4" style="width:100%;background:#1a1a1a;color:#e5e5e5;border:1px solid #333;border-radius:6px;padding:8px;font-family:inherit;font-size:0.9rem;box-sizing:border-box">{_escape(plan.action_summary)}</textarea>
  </div>
  <div style="margin-bottom:0.75rem">
    <label style="display:block;font-size:0.8rem;color:#a3a3a3;margin-bottom:4px">Staging Namespace</label>
    <input name="staging_namespace" value="{_escape(plan.staging_namespace)}" style="width:100%;background:#1a1a1a;color:#e5e5e5;border:1px solid #333;border-radius:6px;padding:8px;font-family:monospace;font-size:0.9rem;box-sizing:border-box">
  </div>
  <div style="margin-bottom:0.75rem">
    <label style="display:block;font-size:0.8rem;color:#a3a3a3;margin-bottom:4px">Target Workload</label>
    <input name="target_workload" value="{_escape(plan.target_workload)}" style="width:100%;background:#1a1a1a;color:#e5e5e5;border:1px solid #333;border-radius:6px;padding:8px;font-family:monospace;font-size:0.9rem;box-sizing:border-box">
  </div>
  <div style="margin-bottom:0.75rem">
    <label style="display:block;font-size:0.8rem;color:#a3a3a3;margin-bottom:4px">Claim YAML</label>
    <textarea name="claim_yaml" rows="12" style="width:100%;background:#1a1a1a;color:#e5e5e5;border:1px solid #333;border-radius:6px;padding:8px;font-family:monospace;font-size:0.85rem;box-sizing:border-box">{_escape(plan.claim_yaml)}</textarea>
  </div>
  <div style="margin-bottom:0.75rem">
    <label style="display:block;font-size:0.8rem;color:#a3a3a3;margin-bottom:4px">Rollback YAML</label>
    <textarea name="rollback_yaml" rows="8" style="width:100%;background:#1a1a1a;color:#e5e5e5;border:1px solid #333;border-radius:6px;padding:8px;font-family:monospace;font-size:0.85rem;box-sizing:border-box">{_escape(plan.rollback_yaml)}</textarea>
  </div>
  <div style="display:flex;gap:12px">
    <button class="feedback-btn accurate" type="submit">&#10003; Save Changes</button>
    <button class="feedback-btn" type="button" onclick="document.getElementById('edit-form').style.display='none'">Cancel</button>
  </div>
</form>
</div>"""

    action_buttons = ""
    if plan.status == "pending":
        action_buttons = f"""
<div style="margin-top:1rem;display:flex;gap:12px;flex-wrap:wrap">
  <form method="post" action="/remediations/{_escape(plan_id)}/approve">
    <button class="feedback-btn accurate" type="submit">&#10003; Approve &amp; Run</button>
  </form>
  <form method="post" action="/remediations/{_escape(plan_id)}/reject">
    <button class="feedback-btn inaccurate" type="submit">&#10007; Reject</button>
  </form>
  <button class="feedback-btn" type="button" style="border-color:#f59e0b;color:#f59e0b" onclick="var f=document.getElementById('edit-form');f.style.display=f.style.display==='none'?'block':'none'">&#9998; Edit Plan</button>
</div>"""
    elif plan.status != "rejected":
        pr_link = ""
        if plan.pr_url and Path(plan.pr_url).exists():
            pr_link = f'<button class="feedback-btn" style="border-color:#6366f1;color:#6366f1" onclick="window.location.href=\'/remediations/{_escape(plan_id)}/pr\'">&#8599; View PR</button>'
        action_buttons = f"""
<div style="margin-top:1rem;display:flex;gap:12px;align-items:center;flex-wrap:wrap">
  <form method="post" action="/remediations/{_escape(plan_id)}/run">
    <button class="feedback-btn accurate" type="submit">&#9654; Re-run Pipeline</button>
  </form>
  <form method="post" action="/remediations/{_escape(plan_id)}/run?loop=1">
    <button class="feedback-btn" type="submit" style="border-color:#a855f7;color:#a855f7">&#8734; Run Until Resolved</button>
  </form>
  {pr_link}
  <button class="feedback-btn" type="button" style="border-color:#f59e0b;color:#f59e0b" onclick="var f=document.getElementById('edit-form');f.style.display=f.style.display==='none'?'block':'none'">&#9998; Edit Plan</button>
</div>"""

    html = f"""<!DOCTYPE html>
<html lang="en">
<head><meta charset="utf-8"><title>Ora — Remediation {_escape(plan_id[:8])}</title>
<style>{_BASE_STYLE}</style>
<script>
  // Auto-refresh every 10s, but pause while the edit form is open.
  setInterval(function() {{
    var f = document.getElementById('edit-form');
    if (!f || f.style.display === 'none') location.reload();
  }}, 10000);
</script>
</head>
<body>
{_NAV}
<h1>{_escape(plan.alert_name)}</h1>
<div style="margin-bottom:0.5rem">
  <span class="ts">{_escape(plan.created_at)}</span>&nbsp;&nbsp;
  {_confidence_badge(plan.confidence)}&nbsp;&nbsp;{status_badge}
</div>

{action_buttons}
{edit_form}

{"<h2>Pipeline Result</h2><div class='card' style='white-space:pre-wrap'>" + _escape(plan.notes) + "</div>" if plan.notes else ""}

<h2>Action Summary</h2>
<div class="card" style="white-space:pre-wrap">{_escape(plan.action_summary)}</div>

{"<h2>Cost</h2>" + _render_cost(plan.cost) if plan.cost else ""}

<h2>Staging Namespace</h2>
<div class="card">{_escape(plan.staging_namespace)}</div>

<h2>Claim YAML</h2>
<div class="card"><pre>{_escape(plan.claim_yaml)}</pre></div>

<h2>Rollback YAML</h2>
<div class="card"><pre>{_escape(plan.rollback_yaml)}</pre></div>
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
    import asyncio, threading
    from ora.remediation_pipeline import run_pipeline
    threading.Thread(
        target=lambda: asyncio.run(run_pipeline(plan)),
        daemon=True,
    ).start()
    log.info("remediation pipeline started: %s", plan_id)
    return RedirectResponse(url=f"/remediations/{plan_id}", status_code=303)


@app.post("/remediations/{plan_id}/run")
async def run_remediation(plan_id: str, loop: int = 0) -> RedirectResponse:
    if "/" in plan_id or "\\" in plan_id or plan_id.startswith("."):
        raise HTTPException(status_code=400, detail="Invalid plan id")
    from ora.remediation import load_remediation
    plan = load_remediation(plan_id)
    if plan is None:
        raise HTTPException(status_code=404, detail="Remediation plan not found")
    import asyncio, threading
    from ora.remediation_pipeline import run_pipeline

    def _run_loop(p):
        # Terminal actions: success (pr_opened/promoted), hard failure, and every
        # gate block — re-running a blocked pipeline can never make progress.
        _STOP = {
            "promoted", "pr_opened", "failed",
            "blocked_shadow_mode", "blocked_disabled", "blocked_unapproved",
        }
        while True:
            result = asyncio.run(run_pipeline(p))
            if result.action in _STOP or not loop:
                break
            # reload plan in case notes/status were updated
            p = load_remediation(plan_id)
            if p is None or p.status == "rejected":
                break
            time.sleep(30)  # back off between retries (escalated/rolled_back)

    threading.Thread(target=_run_loop, args=(plan,), daemon=True).start()
    log.info("remediation pipeline started (loop=%s): %s", bool(loop), plan_id)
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


@app.post("/remediations/{plan_id}/edit")
async def edit_remediation(
    plan_id: str,
    action_summary: str = Form(""),
    staging_namespace: str = Form(""),
    target_workload: str = Form(""),
    claim_yaml: str = Form(""),
    rollback_yaml: str = Form(""),
) -> RedirectResponse:
    if "/" in plan_id or "\\" in plan_id or plan_id.startswith("."):
        raise HTTPException(status_code=400, detail="Invalid plan id")

    from ora.remediation import load_remediation, save_remediation
    plan = load_remediation(plan_id)
    if plan is None:
        raise HTTPException(status_code=404, detail="Remediation plan not found")

    plan.action_summary = action_summary.strip()
    plan.staging_namespace = staging_namespace.strip()
    plan.target_workload = target_workload.strip()
    plan.claim_yaml = claim_yaml.strip()
    plan.rollback_yaml = rollback_yaml.strip()
    if plan.status in ("rolled_back", "escalated", "failed"):
        plan.status = "pending"
    save_remediation(plan)
    log.info("remediation plan edited: %s", plan_id)
    return RedirectResponse(url=f"/remediations/{plan_id}", status_code=303)


@app.post("/remediations/{plan_id}/delete")
async def delete_remediation(plan_id: str) -> RedirectResponse:
    if "/" in plan_id or "\\" in plan_id or plan_id.startswith("."):
        raise HTTPException(status_code=400, detail="Invalid plan id")
    path = Path(settings.reports_dir) / "remediations" / f"{plan_id}.json"
    if path.exists():
        path.unlink()
        log.info("remediation plan deleted: %s", plan_id)
    return RedirectResponse(url="/remediations", status_code=303)


@app.get("/remediations/{plan_id}/pr", response_class=HTMLResponse)
async def get_remediation_pr(plan_id: str) -> HTMLResponse:
    if "/" in plan_id or "\\" in plan_id or plan_id.startswith("."):
        raise HTTPException(status_code=400, detail="Invalid plan id")
    from ora.remediation import load_remediation
    plan = load_remediation(plan_id)
    if plan is None or not plan.pr_url:
        raise HTTPException(status_code=404, detail="No PR artifact for this plan")
    path = Path(plan.pr_url)
    if not path.exists():
        raise HTTPException(status_code=404, detail=f"PR artifact not found: {plan.pr_url}")
    content = path.read_text(errors="replace")
    html = f"""<!DOCTYPE html>
<html lang="en">
<head><meta charset="utf-8"><title>Ora — PR {_escape(plan_id[:8])}</title>
<meta http-equiv="refresh" content="10">
<style>{_BASE_STYLE}
pre {{ white-space: pre-wrap; word-break: break-word; }}
.diff-add {{ color: #4ade80; }}
.diff-del {{ color: #f87171; }}
</style>
</head>
<body>
{_NAV}
<div style="margin-bottom:1rem">
  <a class="back" href="/remediations/{_escape(plan_id)}">← Back to plan</a>
</div>
<h1>GitOps PR — {_escape(plan.alert_name)}</h1>
<p class="ts">{_escape(str(path))}</p>
<div class="card"><pre>{"".join(
    f'<span class="diff-add">{_escape(line)}</span>' if line.startswith("+") else
    f'<span class="diff-del">{_escape(line)}</span>' if line.startswith("-") else
    _escape(line)
    for line in content.splitlines(keepends=True)
)}</pre></div>
</body></html>"""
    return HTMLResponse(content=html)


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
        f'<div class="card" style="margin-bottom:0.5rem;padding:0.6rem 1rem">{_escape(a)}</div>'
        for a in report.get("suggested_actions", [])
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

    # Remediation plan link
    from ora.remediation import list_remediations
    remediation_link = ""
    for plan in list_remediations():
        if plan.report_id == filename:
            status_color = _STATUS_COLOR.get(plan.status, "#737373")
            remediation_link = (
                f'<a href="/remediations/{_escape(plan.id)}" '
                f'style="display:inline-block;margin-top:0.5rem;padding:4px 14px;border-radius:4px;'
                f'border:1px solid {status_color};color:{status_color};text-decoration:none;font-size:0.85rem">'
                f'&#128295; Remediation plan &mdash; {plan.status.upper()}</a>'
            )
            break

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
<meta http-equiv="refresh" content="10">
<style>{_BASE_STYLE}</style>
</head>
<body>
{_NAV}
<h1>{alert_name}</h1>
<div style="margin-bottom:1rem">
  <span class="ts">{ts}</span>&nbsp;&nbsp;{_confidence_badge(confidence)}
  {_meta_bar(meta)}
  {remediation_link}
</div>

{tool_trace_html}
<h2>Probable Cause</h2>
<div class="card">{cause}</div>

{"<h2>Suggested Actions</h2>" + actions if actions else ""}

{"<h2>Runbook References</h2><ul>" + runbooks + "</ul>" if runbooks else ""}

{"<h2>Key Log Lines</h2>" + chr(10).join(log_blocks) if log_blocks else ""}

{"<h2>Evidence</h2>" + chr(10).join(evidence_items) if evidence_items else ""}

{"<h2>Recent Changes in Blast Radius</h2><ul>" + changes + "</ul>" if changes else ""}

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
    # One incident → one pipeline: serialize per namespace, drop concurrent duplicates.
    ns = _payload_namespace(payload)
    lock = _get_ns_lock(ns)
    if not lock.acquire(blocking=False):
        log.info("ora: pipeline already in flight for namespace %s — dropping duplicate", ns)
        return

    try:
        report, meta = triage_with_routing(payload)
        report_path = save_report(payload, report, meta)
        # Shadow mode (Week-1 default): triage + notify only, never run the write path.
        if settings.remediation_enabled and not settings.shadow_mode:
            try:
                remediation_plan = run_remediation_planner(report, payload)
                if remediation_plan:
                    remediation_plan.report_id = report_path.name
                    save_remediation(remediation_plan)
                    log.info("remediation plan saved: %s", remediation_plan.id)
                    if remediation_plan.approved:
                        import asyncio
                        threading.Thread(
                            target=lambda: asyncio.run(run_pipeline(remediation_plan)),
                            daemon=True,
                        ).start()
                        log.info("remediation pipeline started: %s", remediation_plan.id)
            except Exception:
                log.exception("remediation planner failed")
        notify_report(payload, report)
    except Exception:
        log.exception("ora pipeline failed")
    finally:
        lock.release()


def main():
    logging.basicConfig(level=logging.INFO)
    uvicorn.run("ora.server:app", host="0.0.0.0", port=8023, reload=False)

if __name__ == "__main__":
    main()
