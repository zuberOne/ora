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

    class Config:
        env_prefix = "ORA_"
        env_file = ".env"
        env_file_encoding = "utf-8"


settings = Settings()
