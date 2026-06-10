"""
Cluster-reachability watchdog — Ora's external-vantage payoff.

Because Ora runs outside the cluster (see Dockerfile / docs/DEPLOY.md), it can
detect and notify when the Kubernetes API server is unreachable even if every
in-cluster agent is dead.

Public API
----------
check_cluster_reachable() -> (bool, str)
    Cheap kubectl probe; never raises.

watchdog_tick(notify)
    Edge-triggered: fires `notify` only on reachable→unreachable transitions.

start_watchdog(app, notify)
    Schedules watchdog_tick on an APScheduler AsyncIOScheduler (mirrors
    sweeper.start_sweeper).  Call this from the server lifespan once the
    orchestrator wires it in — we deliberately do NOT call it from server.py
    so you may not edit that file.
"""
from __future__ import annotations

import logging
import subprocess
from datetime import datetime, timezone
from typing import Callable

log = logging.getLogger(__name__)

# ── edge-trigger state ───────────────────────────────────────────────────────
# None = first tick (unknown); True = last known reachable; False = last known
# unreachable.  Module-level so it persists across scheduler invocations.
_last_reachable: bool | None = None


# ── probe ────────────────────────────────────────────────────────────────────

def check_cluster_reachable() -> tuple[bool, str]:
    """Run a cheap ``kubectl --context <ctx> get --raw=/healthz`` with a short timeout.

    Returns ``(reachable, detail)``.  Never raises — all exceptions are caught
    and returned as ``(False, <error message>)``.
    """
    from ora.config import settings

    cmd = [
        "kubectl",
        "--context", settings.kubectl_context,
        "get", "--raw=/healthz",
    ]
    try:
        result = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=settings.kubectl_timeout_seconds,
        )
        if result.returncode == 0 and result.stdout.strip() == "ok":
            return True, "cluster healthy"
        detail = (result.stderr.strip() or result.stdout.strip() or "non-zero exit").splitlines()[0]
        return False, f"kubectl exited {result.returncode}: {detail}"
    except subprocess.TimeoutExpired:
        return False, f"kubectl timed out after {settings.kubectl_timeout_seconds}s"
    except FileNotFoundError:
        return False, "kubectl not found in PATH"
    except Exception as exc:  # pragma: no cover
        return False, f"unexpected error: {exc}"


# ── synthetic payload ─────────────────────────────────────────────────────────

def _build_unreachable_payload(detail: str) -> dict:
    """Build an Alertmanager-style payload matching the format sweeper.synthesize_alert_payload uses."""
    from ora.config import settings

    now = datetime.now(timezone.utc).isoformat()
    alertname = "ClusterAPIUnreachable"
    ctx = settings.kubectl_context
    return {
        "receiver": "ora",
        "status": "firing",
        "alerts": [{
            "status": "firing",
            "labels": {
                "alertname": alertname,
                "severity": "critical",
                "context": ctx,
                "source": "ora-watchdog",
            },
            "annotations": {
                "summary": f"Kubernetes API unreachable for context '{ctx}'",
                "description": (
                    f"Ora cluster-reachability watchdog detected that the Kubernetes "
                    f"API server is unreachable (context: {ctx}). Detail: {detail}"
                ),
            },
            "startsAt": now,
            "endsAt": "0001-01-01T00:00:00Z",
            "fingerprint": f"watchdog-{ctx}",
        }],
        "groupLabels": {"alertname": alertname},
        "commonLabels": {
            "alertname": alertname,
            "severity": "critical",
            "context": ctx,
        },
        "commonAnnotations": {},
        "externalURL": "http://ora-watchdog",
        "version": "4",
        "groupKey": f'{{}}:{{context="{ctx}"}}',
    }


# ── tick ─────────────────────────────────────────────────────────────────────

def watchdog_tick(notify: Callable[[dict], None]) -> None:
    """Probe the cluster and call *notify* on a reachable→unreachable transition.

    Edge-triggered: repeated unreachable ticks do NOT re-fire notify to avoid
    flooding the incident pipeline.  When the cluster recovers and then goes
    down again, notify is called once more.

    Parameters
    ----------
    notify:
        Callable that accepts an Alertmanager-style payload dict (same shape as
        the ``/webhook`` endpoint expects).
    """
    global _last_reachable

    reachable, detail = check_cluster_reachable()
    log.debug("watchdog: reachable=%s detail=%s", reachable, detail)

    if not reachable and _last_reachable is not False:
        # Transition: unknown→unreachable  OR  reachable→unreachable
        log.warning("watchdog: cluster API unreachable — %s", detail)
        payload = _build_unreachable_payload(detail)
        try:
            notify(payload)
        except Exception:
            log.exception("watchdog: notify callback raised")
    elif reachable and _last_reachable is False:
        log.info("watchdog: cluster API recovered — %s", detail)
    elif reachable:
        log.debug("watchdog: cluster reachable")

    _last_reachable = reachable


# ── scheduler ────────────────────────────────────────────────────────────────

def start_watchdog(app, notify: Callable[[dict], None]) -> None:
    """Schedule watchdog_tick if ``settings.watchdog_enabled`` is True.

    Mirrors ``sweeper.start_sweeper`` exactly — uses APScheduler's
    AsyncIOScheduler so the tick runs in the same asyncio event loop as the
    FastAPI app.

    NOTE: this function is intentionally NOT called from server.py.  The
    orchestrator must wire it into the lifespan hook.  See docs/DEPLOY.md.

    Parameters
    ----------
    app:
        The FastAPI application instance (passed for symmetry with
        start_sweeper; not currently used but available for future
        app-state access).
    notify:
        Callable that receives an Alertmanager-style payload dict when the
        cluster becomes unreachable.
    """
    from ora.config import settings

    if not settings.watchdog_enabled:
        log.info("watchdog: disabled via ORA_WATCHDOG_ENABLED=false")
        return

    try:
        from apscheduler.schedulers.asyncio import AsyncIOScheduler
    except ImportError:
        log.warning("watchdog: apscheduler not installed — watchdog disabled")
        return

    def _tick():
        watchdog_tick(notify)

    scheduler = AsyncIOScheduler()
    scheduler.add_job(
        _tick,
        "interval",
        minutes=settings.watchdog_interval_minutes,
        id="ora-watchdog",
        replace_existing=True,
    )
    scheduler.start()
    log.info(
        "watchdog: started, probing context '%s' every %dm",
        settings.kubectl_context,
        settings.watchdog_interval_minutes,
    )
