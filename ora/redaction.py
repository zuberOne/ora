"""redaction.py — Ora's prod-safety gate.

All log text leaving the cluster to the Anthropic API must pass through
redact_logs().  Sources not on the allowlist have their body replaced with a
summary (line + level counts).  Secrets are scrubbed unconditionally.
"""

import re
from typing import List

from ora.config import settings

# ---------------------------------------------------------------------------
# Secret patterns — compiled once at import time.
# ---------------------------------------------------------------------------

_DEFAULT_PATTERNS: List[str] = [
    # Authorization / Bearer headers
    r"(?i)(authorization\s*:\s*bearer\s+)\S+",
    r"(?i)(bearer\s+)[A-Za-z0-9\-._~+/]+=*",
    # password / passwd / pwd as key:value OR key=value (colon form was a gap)
    r"(?i)(pass(?:word|wd)?\s*[:=]\s*)[^\s&;,\"']+",
    # Generic secret-ish key:value / key=value (api_key, token, secret, client_secret…)
    r"(?i)\b((?:api[-_]?key|secret(?:[-_]?key)?|access[-_]?token|auth[-_]?token|"
    r"client[-_]?secret|private[-_]?key[-_]?id|x-api-key|token)\s*[:=]\s*)[^\s&;,\"']+",
    # Connection strings with embedded credentials — ANY scheme (was DB-only)
    r"(?i)(\w[\w+.\-]*://)[^:@\s/]+:[^@\s/]+(@)",
    # AWS access key IDs (AKIA...)
    r"\bAKIA[0-9A-Z]{16}\b",
    # GitHub personal access tokens (ghp_, gho_, etc.)
    r"\bgh[pous]_[A-Za-z0-9]{36,}\b",
    # Anthropic / OpenAI-style keys (sk-...)
    r"\bsk-[A-Za-z0-9]{20,}\b",
    # GCP service-account JSON key fields
    r'(?i)("private_key_id"\s*:\s*")[^"]+(")',
    r'(?i)("private_key"\s*:\s*")[^"]+(")',
    # JWTs (eyJ... three-part structure)
    r"\beyJ[A-Za-z0-9_\-]+\.[A-Za-z0-9_\-]+\.[A-Za-z0-9_\-]+",
    # Generic long hex secrets (32+ hex chars, not preceded by word char)
    r"(?<!\w)[0-9a-fA-F]{32,}(?!\w)",
    # Generic long base64-ish secrets (40+ chars, mixed case + digits + /+=)
    r"(?<!\w)[A-Za-z0-9+/]{40,}={0,2}(?!\w)",
    # PEM private keys — real newlines OR JSON-escaped \n bodies
    r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----(?:.|\\n)*?-----END [A-Z0-9 ]*PRIVATE KEY-----",
]

_LOG_LEVELS = ["ERROR", "WARN", "INFO", "FATAL", "DEBUG"]


def _compile_patterns() -> List[re.Pattern]:
    patterns = list(_DEFAULT_PATTERNS)
    for extra in settings.redaction_patterns:
        patterns.append(extra)
    return [re.compile(p, re.DOTALL) for p in patterns]


# Compiled lazily-ish: module-level but recomputed if called before first use.
# In practice settings is finalised before any import of this module.
_COMPILED: List[re.Pattern] = []


def _get_compiled() -> List[re.Pattern]:
    global _COMPILED
    if not _COMPILED:
        _COMPILED = _compile_patterns()
    return _COMPILED


def _scrub_secrets(text: str) -> str:
    """Replace known secret patterns with [REDACTED-SECRET]."""
    for pat in _get_compiled():
        # For patterns with capture groups that bracket the secret, replace
        # only the secret portion.  For simple full-match patterns replace the
        # whole match.
        if pat.groups == 0:
            text = pat.sub("[REDACTED-SECRET]", text)
        else:
            # Group 0 is the full match; groups ≥1 are the flanking context.
            # Strategy: reconstruct the match keeping non-secret groups.
            def _replace(m: re.Match) -> str:
                groups = m.groups()
                if len(groups) == 1:
                    # prefix group; replace everything after it
                    return groups[0] + "[REDACTED-SECRET]"
                elif len(groups) == 2:
                    # prefix + suffix groups (e.g. connection string)
                    return groups[0] + "[REDACTED-SECRET]" + groups[1]
                return "[REDACTED-SECRET]"

            text = pat.sub(_replace, text)
    return text


_TOKEN_SPLIT = re.compile(r"[-_./:]+")


def scrub(text: str) -> str:
    """Public secret-scrubber for the tool-dispatch egress chokepoint.

    redact_logs() is the *log* boundary (allowlist + scrub), but it only guards the
    two log tools. Every other tool result (kubectl_describe, kubectl_get, read_repo_file,
    prometheus, …) must still be scrubbed of secret material before it reaches the model.
    Apply scrub() to ALL tool output at the agent loop's dispatch layer so a Secret/
    Pod-env value or a credential file never leaks via a non-log tool.
    """
    if not text:
        return text
    return _scrub_secrets(text)


def _is_allowlisted(source: str, namespace: str, workload: str) -> bool:
    """True only if an allowlist entry matches a DELIMITED token of a candidate
    field — not an arbitrary substring. This prevents an unrelated workload whose
    name merely *contains* 'rabbit'/'postgres' (e.g. 'grabbit', a partial match)
    from being treated as allowlisted. Fields are split on - _ . / : boundaries.

    Note: this is a default-safe heuristic, not an identity system. For strict
    control, set ORA_LOG_ALLOWLIST to exact component names and keep the list tight.
    """
    allow = {e.lower() for e in settings.log_allowlist}
    for field in (source, namespace, workload):
        if not field:
            continue
        tokens = {t for t in _TOKEN_SPLIT.split(field.lower()) if t}
        if tokens & allow:
            return True
    return False


def _level_counts(text: str) -> dict:
    counts: dict = {lvl: 0 for lvl in _LOG_LEVELS}
    for line in text.splitlines():
        line_upper = line.upper()
        for lvl in _LOG_LEVELS:
            if lvl in line_upper:
                counts[lvl] += 1
                break  # count each line once
    return counts


def redact_logs(source: str, namespace: str, workload: str, text: str) -> str:
    """Redaction boundary for all log text leaving the cluster.

    Allowlisted sources have their body passed through after secret scrubbing.
    Non-allowlisted sources are replaced with a summary block that preserves
    line and log-level counts but contains no raw log body.
    """
    if _is_allowlisted(source, namespace, workload):
        return _scrub_secrets(text)

    # Non-allowlisted — build a structural summary, never expose raw body.
    lines = text.splitlines()
    total = len(lines)
    counts = _level_counts(text)
    level_parts = [f"{counts[lvl]} {lvl}" for lvl in _LOG_LEVELS if counts[lvl] > 0]
    other = total - sum(counts.values())
    if other > 0:
        level_parts.append(f"{other} other")

    label = source or workload or namespace or "unknown"
    summary = f"[redacted: '{label}' not in ORA_LOG_ALLOWLIST — {total} lines: {', '.join(level_parts)}]"
    return summary
