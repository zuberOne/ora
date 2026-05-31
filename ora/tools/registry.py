from typing import Callable

TOOLS: list[dict] = [
    {
        "name": "query_prometheus",
        "description": (
            "Execute a PromQL query against VictoriaMetrics. Returns a list of "
            "time series with their latest values. Use this to confirm alert "
            "conditions and check related metrics."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "PromQL expression"},
                "duration": {
                    "type": "string",
                    "description": "Time range like '15m', '1h', '24h'",
                    "default": "15m",
                },
            },
            "required": ["query"],
        },
    },
    {
        "name": "query_loki",
        "description": (
            "Search logs via LogQL. Returns up to `limit` matching log lines. "
            "Use after metrics confirm a problem, to find the exact error."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "logql": {"type": "string", "description": "LogQL expression"},
                "duration": {"type": "string", "default": "15m"},
                "limit": {"type": "integer", "default": 50, "maximum": 200},
            },
            "required": ["logql"],
        },
    },
    {
        "name": "kubectl_get",
        "description": (
            "Get Kubernetes resources. Equivalent to `kubectl get <resource>`. "
            "Returns JSON. Use for fleet-wide health checks."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "resource": {
                    "type": "string",
                    "description": "Resource type: pod, deployment, node, etc.",
                },
                "namespace": {"type": "string"},
                "name": {"type": "string", "description": "Optional specific name"},
                "label_selector": {"type": "string"},
            },
            "required": ["resource"],
        },
    },
    {
        "name": "kubectl_describe",
        "description": "Get full details and events for one Kubernetes resource.",
        "input_schema": {
            "type": "object",
            "properties": {
                "resource": {"type": "string"},
                "namespace": {"type": "string"},
                "name": {"type": "string"},
            },
            "required": ["resource", "namespace", "name"],
        },
    },
    {
        "name": "kubectl_logs",
        "description": "Fetch the last N lines of a pod's logs.",
        "input_schema": {
            "type": "object",
            "properties": {
                "pod": {"type": "string"},
                "namespace": {"type": "string"},
                "container": {"type": "string"},
                "tail": {"type": "integer", "default": 100, "maximum": 500},
            },
            "required": ["pod", "namespace"],
        },
    },
    {
        "name": "recent_commits",
        "description": "List commits to a repo within a time window.",
        "input_schema": {
            "type": "object",
            "properties": {
                "repo": {"type": "string", "description": "Repo name (no org prefix)"},
                "since": {"type": "string", "description": "ISO timestamp or '2h'"},
                "branch": {"type": "string", "default": "main"},
            },
            "required": ["repo", "since"],
        },
    },
    {
        "name": "recent_deploys",
        "description": "List recent ArgoCD sync events or Jenkins builds for an app.",
        "input_schema": {
            "type": "object",
            "properties": {
                "app": {"type": "string"},
                "since": {"type": "string", "default": "24h"},
            },
            "required": ["app"],
        },
    },
    {
        "name": "read_runbook",
        "description": (
            "Retrieve a runbook by name. Use this FIRST when an alert type "
            "matches a known runbook — they often contain the answer. "
            "Searches across k8s/, infra/, and apps/ subdirectories. "
            "Common names: 'k8s/deployment-down', 'k8s/rabbitmq-down', "
            "'k8s/postgresql-down', 'infra/monitoring-stack-down'."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "name": {
                    "type": "string",
                    "description": "Runbook name, optionally with subdirectory, e.g. 'k8s/deployment-down'",
                },
            },
            "required": ["name"],
        },
    },
    {
        "name": "read_repo_file",
        "description": (
            "Read a file or list a directory from the infrastructure k8s repo. "
            "Use this to inspect Helm values, ArgoCD Application manifests, "
            "Kubernetes configs, or any IaC file. Pass a relative path from the "
            "repo root, e.g. 'kubernetes/deployments/proving' or "
            "'kubernetes/helm/rabbitmq/values.yaml'."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "path": {
                    "type": "string",
                    "description": "Relative path within the k8s infra repo",
                },
            },
            "required": ["path"],
        },
        # Cache control on the last tool keeps the entire tool list cached
        "cache_control": {"type": "ephemeral"},
    },
    {
        "name": "get_validator_performance",
        "description": "Get Ethereum validator status and performance from the Beacon API. Use when alerts relate to validator duties, missed attestations, or sync committee performance.",
        "input_schema": {
            "type": "object",
            "properties": {
                "validator_pubkey": {"type": "string", "description": "0x-prefixed BLS public key"},
                "epoch_count": {"type": "integer", "default": 5, "description": "Number of recent epochs to inspect"},
            },
            "required": ["validator_pubkey"],
        },
    },
    {
        "name": "get_ssv_cluster_status",
        "description": "Get SSV Network cluster health for an owner address. Use when DVT cluster health, operator availability, or liquidation risk is relevant.",
        "input_schema": {
            "type": "object",
            "properties": {
                "owner_address": {"type": "string", "description": "Ethereum address of the cluster owner (0x-prefixed)"},
            },
            "required": ["owner_address"],
        },
    },
    {
        "name": "check_operator_health",
        "description": "Check SSV Network operator health and 24h performance score. Use when a specific operator may be contributing to DVT cluster failures.",
        "input_schema": {
            "type": "object",
            "properties": {
                "operator_id": {"type": "string", "description": "SSV Network operator ID (numeric string)"},
            },
            "required": ["operator_id"],
        },
    },
    {
        "name": "list_xrds",
        "description": "List all Crossplane CompositeResourceDefinitions in the cluster. Use to understand what infrastructure types are available for remediation.",
        "input_schema": {"type": "object", "properties": {}, "required": []},
    },
    {
        "name": "get_claim",
        "description": "Read a Crossplane CompositeResourceClaim spec and status.",
        "input_schema": {
            "type": "object",
            "properties": {
                "kind": {"type": "string", "description": "Claim kind, e.g. XPostgreSQLInstance"},
                "namespace": {"type": "string"},
                "name": {"type": "string"},
            },
            "required": ["kind", "namespace", "name"],
        },
    },
    {
        "name": "submit_report",
        "description": (
            "Submit the final triage report and end the investigation. "
            "Call this exactly once when you have enough information."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "probable_cause": {"type": "string"},
                "confidence": {"type": "string", "enum": ["high", "medium", "low"]},
                "evidence": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "observation": {"type": "string"},
                            "source": {"type": "string"},
                            "details": {"type": "string"},
                        },
                        "required": ["observation", "source", "details"],
                    },
                },
                "recent_changes_in_blast_radius": {
                    "type": "array",
                    "items": {"type": "string"},
                },
                "suggested_actions": {
                    "type": "array",
                    "items": {"type": "string"},
                },
                "runbook_references": {
                    "type": "array",
                    "items": {"type": "string"},
                },
                "key_log_lines": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "source": {
                                "type": "string",
                                "description": "pod/namespace/container that produced these lines",
                            },
                            "lines": {
                                "type": "string",
                                "description": "verbatim log excerpt — only the lines that explain the failure",
                            },
                        },
                        "required": ["source", "lines"],
                    },
                },
            },
            "required": [
                "probable_cause",
                "confidence",
                "evidence",
                "suggested_actions",
            ],
        },
    },
]

# Populated by importing individual tool modules
TOOL_HANDLERS: dict[str, Callable] = {}
