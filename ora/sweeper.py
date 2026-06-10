"""
Proactive health sweeper — polls watched namespaces on a schedule and
triggers run_triage when degradation is detected before Alertmanager fires.
"""
import json
import logging
from dataclasses import dataclass
from datetime import datetime, timezone

log = logging.getLogger(__name__)


@dataclass
class NamespaceHealth:
    namespace: str
    anomalous: bool
    ready_pods: int
    total_pods: int
    restart_delta: int
    details: str


def probe_namespace(namespace: str) -> NamespaceHealth:
    from ora.tools.kubernetes import kubectl_get
    from ora.tools.prometheus import query_prometheus

    try:
        raw = kubectl_get("pod", namespace=namespace)
        pods = json.loads(raw) if isinstance(raw, str) else raw
        if isinstance(pods, list):
            total = len(pods)
            ready = sum(
                1 for p in pods
                if p.get("status", {}).get("conditions") and
                any(c.get("type") == "Ready" and c.get("status") == "True"
                    for c in p["status"]["conditions"])
            )
        else:
            total, ready = 0, 0
    except Exception as e:
        return NamespaceHealth(namespace, anomalous=True, ready_pods=0, total_pods=0,
                               restart_delta=0, details=f"kubectl error: {e}")

    restart_delta = 0
    try:
        result = query_prometheus(
            f'sum(increase(kube_pod_container_status_restarts_total{{namespace="{namespace}"}}[15m]))'
        )
        series = result.get("data", {}).get("result", [])
        if series:
            restart_delta = int(float(series[0].get("value", [0, "0"])[1]))
    except Exception:
        pass

    anomalous = (total > 0 and ready < total) or restart_delta > 3
    details = f"{ready}/{total} pods ready, {restart_delta} restarts in 15m"
    return NamespaceHealth(namespace, anomalous, ready, total, restart_delta, details)


def synthesize_alert_payload(health: NamespaceHealth) -> dict:
    now = datetime.now(timezone.utc).isoformat()
    return {
        "receiver": "ora",
        "status": "firing",
        "alerts": [{
            "status": "firing",
            "labels": {
                "alertname": "ProactiveDegradationDetected",
                "severity": "page",
                "namespace": health.namespace,
                "source": "ora-sweeper",
            },
            "annotations": {
                "summary": f"Degradation detected in {health.namespace} by proactive sweep",
                "description": (
                    f"Ora proactive sweep detected: {health.details}. "
                    f"This alert was generated before Alertmanager threshold was crossed."
                ),
            },
            "startsAt": now,
            "endsAt": "0001-01-01T00:00:00Z",
            "fingerprint": f"sweep-{health.namespace}",
        }],
        "groupLabels": {"alertname": "ProactiveDegradationDetected"},
        "commonLabels": {
            "alertname": "ProactiveDegradationDetected",
            "severity": "page",
            "namespace": health.namespace,
        },
        "commonAnnotations": {},
        "externalURL": "http://ora-sweeper",
        "version": "4",
        "groupKey": f'{{}}:{{namespace="{health.namespace}"}}',
    }


async def sweep_once() -> None:
    from ora.config import settings
    from ora.agent import triage_with_routing, save_report

    if not settings.watched_namespaces:
        return

    for ns in settings.watched_namespaces:
        try:
            health = probe_namespace(ns)
            if not health.anomalous:
                log.debug("sweep: %s healthy (%s)", ns, health.details)
                continue

            log.info("sweep: degradation in %s — %s", ns, health.details)
            payload = synthesize_alert_payload(health)
            report, meta = triage_with_routing(payload)
            save_report(payload, report, meta)
            log.info("sweep: triage complete for %s, cost=$%.4f", ns, meta.get("estimated_cost_usd", 0))
        except Exception:
            log.exception("sweep: error probing namespace %s", ns)


def start_sweeper(app) -> None:
    from ora.config import settings

    want_sweep = bool(settings.watched_namespaces)
    # Sandbox GC only makes sense when Ora may write: in shadow mode the RBAC
    # posture is read-only and there are no sandboxes to reap.
    want_gc = settings.remediation_enabled and not settings.shadow_mode

    if not want_sweep:
        log.info("sweeper: ORA_WATCHED_NAMESPACES is empty — sweeper disabled")
    if not (want_sweep or want_gc):
        return

    try:
        from apscheduler.schedulers.asyncio import AsyncIOScheduler
    except ImportError:
        log.warning("sweeper: apscheduler not installed — sweeper disabled")
        return

    scheduler = AsyncIOScheduler()
    if want_sweep:
        scheduler.add_job(
            sweep_once,
            "interval",
            minutes=settings.sweep_interval_minutes,
            id="ora-sweeper",
            replace_existing=True,
        )
        log.info(
            "sweeper: watching %s every %dm",
            settings.watched_namespaces,
            settings.sweep_interval_minutes,
        )
    if want_gc:
        from ora.sandbox_gc import gc_expired_sandboxes
        # Sync function: AsyncIOScheduler runs it in its thread-pool executor.
        scheduler.add_job(
            gc_expired_sandboxes,
            "interval",
            minutes=settings.sandbox_gc_interval_minutes,
            id="ora-sandbox-gc",
            replace_existing=True,
        )
        log.info("sweeper: sandbox GC every %dm", settings.sandbox_gc_interval_minutes)
    scheduler.start()
