from pathlib import Path
from pydantic_settings import BaseSettings


class Settings(BaseSettings):
    anthropic_api_key: str = ""
    prometheus_url: str = "http://victoriametrics:8428"
    loki_url: str = "http://loki:3100"
    slack_webhook_url: str = ""
    github_token: str = ""
    github_org: str = ""
    argocd_url: str = "http://argocd-server"
    argocd_token: str = ""
    runbooks_dir: str = str(Path(__file__).parent.parent / "runbooks")
    infra_repo_dir: str = ""
    reports_dir: str = str(Path(__file__).parent.parent / "reports")
    beacon_api_url: str = ""
    kubectl_context: str = "minikube"
    remediation_enabled: bool = False
    dedup_window_minutes: int = 30
    max_tool_iterations: int = 8
    model: str = "claude-opus-4-8"  # legacy default; superseded by the per-stage models below
    watched_namespaces: list = []
    sweep_interval_minutes: int = 60

    # ── Prod rollout posture ──────────────────────────────────────────────
    # shadow_mode=True (Week 1 default): triage + notify ONLY, never write to a
    # cluster. The remediation pipeline refuses to run while this is set.
    shadow_mode: bool = True
    # Public base URL of the Ora UI, used to deep-link Slack messages to a report.
    public_base_url: str = ""

    # ── Runtime model topology (cost-tuned, infra-only triage) ────────────
    # Haiku classifier → Sonnet triage → Opus only on low-confidence escalation;
    # Sonnet decision; Haiku verifier. See ora/agents/*.
    classifier_model: str = "claude-haiku-4-5-20251001"
    triage_model: str = "claude-sonnet-4-6"
    escalation_model: str = "claude-opus-4-8"
    planner_model: str = "claude-sonnet-4-6"
    decision_model: str = "claude-sonnet-4-6"
    verifier_model: str = "claude-haiku-4-5-20251001"
    # Triage confidences that trigger an Opus escalation re-run.
    triage_escalation_confidences: list = ["low"]
    classifier_enabled: bool = True

    # ── Log/data redaction boundary (prod-safety gate) ────────────────────
    # Only logs from sources matching log_allowlist may leave the cluster to the
    # Anthropic API; every other log body is redacted. Secret patterns are always
    # scrubbed, even on allowlisted sources. Empty redaction_patterns = use the
    # built-in defaults in ora/redaction.py.
    log_allowlist: list = ["psql", "postgres", "rabbit", "rabbitmq"]
    redaction_patterns: list = []

    # ── Email notifications (SMTP; parallel/alternative channel to Slack) ─
    # Disabled until both smtp_host and email_to are set. STARTTLS by default;
    # disable only for a trusted in-VPC relay.
    smtp_host: str = ""
    smtp_port: int = 587
    smtp_starttls: bool = True
    smtp_username: str = ""
    smtp_password: str = ""
    email_from: str = ""
    email_to: list = []

    # ── Skills (Claude Code Agent Skills: SKILL.md + frontmatter) ─────────
    # Repo roots or .claude/skills dirs; Ora rglobs for SKILL.md under each.
    skills_dirs: list = []

    # ── Persistence + auth ────────────────────────────────────────────────
    # SQLite-backed dedup + incident index so a restart doesn't re-triage.
    state_db_path: str = str(Path(__file__).parent.parent / "reports" / "ora.db")
    # If set, all routes except /healthz require Authorization: Bearer <token>.
    api_token: str = ""

    # ── Cluster-reachability watchdog (Ora's external vantage point) ──────
    watchdog_enabled: bool = True
    watchdog_interval_minutes: int = 2

    # ── Centralized timeouts / retries (were scattered, hardcoded) ────────
    http_timeout_seconds: int = 10
    http_retries: int = 2
    kubectl_timeout_seconds: int = 15
    apply_timeout_seconds: int = 30
    sandbox_create_timeout_seconds: int = 120
    wait_ready_timeout_seconds: int = 120
    # ── GitOps remediation (Phase 4) ──────────────────────────────────────
    # Local-only: the harness blocks gh/git push/commit/add and api.github.com.
    # open_remediation_pr writes the fix into gitops_repo_dir under
    # gitops_target_path, produces a unified diff, and writes a PR-body markdown
    # (the audit artifact) — no git or network involved.
    gitops_repo_dir: str = str(Path(__file__).parent.parent)
    gitops_branch_prefix: str = "ora/remediation-"
    gitops_target_path: str = "demo_deploy/scenarios/manifests"
    github_pr_enabled: bool = False
    gitops_artifacts_dir: str = str(Path(__file__).parent.parent / "reports" / "gitops")
    # Allowlist of namespaces a remediation may touch. Empty = nothing remediable.
    remediable_namespaces: list = []
    # How often Ora reaps expired ora.dev/sandbox=true namespaces (only runs
    # when remediation_enabled and not shadow_mode).
    sandbox_gc_interval_minutes: int = 10

    class Config:
        env_prefix = "ORA_"
        env_file = ".env"
        env_file_encoding = "utf-8"


settings = Settings()
