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
        "name": "get_app_source",
        "description": (
            "Get the Git repoURL and source path for an ArgoCD application. "
            "Use this to discover where an app's manifests live in Git, then "
            "call read_repo_file with that path to inspect the actual config."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "app": {"type": "string", "description": "ArgoCD application name, e.g. 'configmap-demo'"},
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
            "Read a file or list a directory from the infrastructure repo. "
            "Use get_app_source first to discover the source path for an ArgoCD app, "
            "then pass that path here. Falls back to the local Ora repo if no infra "
            "repo is configured. Pass a relative path from the repo root, e.g. "
            "'demo_deploy/scenarios/manifests/configmap-demo/configmap.yaml'."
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
        "name": "create_sandbox",
        "description": (
            "Apply a SandboxEnvironment claim to the cluster and wait for the "
            "sandbox namespace to be created. Returns the sandbox namespace name "
            "on success."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "name": {
                    "type": "string",
                    "description": "Name of the sandbox environment to create",
                },
                "ttl_minutes": {
                    "type": "integer",
                    "default": 30,
                    "description": "Time-to-live in minutes before the sandbox is auto-destroyed",
                },
            },
            "required": ["name"],
        },
    },
    {
        "name": "destroy_sandbox",
        "description": "Delete a SandboxEnvironment claim from the cluster.",
        "input_schema": {
            "type": "object",
            "properties": {
                "name": {
                    "type": "string",
                    "description": "Name of the sandbox environment to destroy",
                },
            },
            "required": ["name"],
        },
    },
    {
        "name": "apply_to_sandbox",
        "description": (
            "Apply a YAML manifest to a sandbox namespace. Use dry_run=true "
            "(default) to validate before applying for real."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "yaml_str": {
                    "type": "string",
                    "description": "YAML manifest content to apply",
                },
                "namespace": {
                    "type": "string",
                    "description": "Target Kubernetes namespace",
                },
                "dry_run": {
                    "type": "boolean",
                    "default": True,
                    "description": "If true, runs with --dry-run=server",
                },
            },
            "required": ["yaml_str", "namespace"],
        },
    },
    {
        "name": "wait_for_ready",
        "description": (
            "Poll a Kubernetes deployment until all replicas are ready. "
            "Returns 'ready', 'timeout', or an error string."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "deployment": {
                    "type": "string",
                    "description": "Deployment name",
                },
                "namespace": {
                    "type": "string",
                    "description": "Namespace the deployment lives in",
                },
                "timeout_seconds": {
                    "type": "integer",
                    "default": 300,
                    "description": "Maximum seconds to wait before returning 'timeout'",
                },
            },
            "required": ["deployment", "namespace"],
        },
    },
    {
        "name": "list_skills",
        "description": (
            "List all available Agent Skills (infra and CI/CD playbooks). "
            "Call this early in an investigation to discover skills that may "
            "contain step-by-step remediation guidance relevant to the alert."
        ),
        "input_schema": {
            "type": "object",
            "properties": {},
            "required": [],
        },
    },
    {
        "name": "read_skill",
        "description": (
            "Read the full playbook for a named Agent Skill. "
            "Use list_skills first to discover available skill names, "
            "then call this with the exact skill name to retrieve its instructions."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "name": {
                    "type": "string",
                    "description": "Skill name as returned by list_skills, e.g. 'postgres-failover'",
                },
            },
            "required": ["name"],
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
