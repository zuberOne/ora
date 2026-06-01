from pathlib import Path
from pydantic_settings import BaseSettings


class Settings(BaseSettings):
    anthropic_api_key: str = ""
    prometheus_url: str = "http://victoriametrics:8428"
    loki_url: str = "http://loki:3100"
    slack_webhook_url: str = ""
    github_token: str = ""
    github_org: str = "HerodotusDev"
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
    model: str = "claude-opus-4-8"
    watched_namespaces: list = []
    sweep_interval_minutes: int = 60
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

    class Config:
        env_prefix = "ORA_"
        env_file = ".env"
        env_file_encoding = "utf-8"


settings = Settings()
