# Ora — autonomous on-call agent
# Runs OUTSIDE the cluster so it can observe and notify when the k8s API is unreachable.
#
# Runtime requirements (supplied at `docker run` / docker-compose time):
#   - kubeconfig mounted at /home/ora/.kube/config (read-only)
#   - ORA_KUBECTL_CONTEXT      — kubectl context name matching the mounted kubeconfig
#   - ORA_ANTHROPIC_API_KEY    — Anthropic API key
#   - other ORA_* env vars as documented in docs/DEPLOY.md

FROM python:3.11-slim

# ── kubectl ──────────────────────────────────────────────────────────────────
# Pinned to a recent stable release. Ora shells out to kubectl via ora/tools/kubernetes.py.
ARG KUBECTL_VERSION=v1.30.3
RUN apt-get update && apt-get install -y --no-install-recommends curl ca-certificates \
    && curl -fsSL "https://dl.k8s.io/release/${KUBECTL_VERSION}/bin/linux/amd64/kubectl" \
       -o /usr/local/bin/kubectl \
    && chmod +x /usr/local/bin/kubectl \
    && apt-get remove -y curl \
    && apt-get autoremove -y \
    && rm -rf /var/lib/apt/lists/*

# ── non-root user ─────────────────────────────────────────────────────────────
RUN useradd -m -u 1000 -s /bin/sh ora

# ── app ──────────────────────────────────────────────────────────────────────
WORKDIR /app

# Install dependencies first (better layer caching)
COPY pyproject.toml ./
# Copy the full source so hatchling can build the wheel
COPY ora/ ./ora/

# Install into the system Python (no venv needed in a container)
RUN pip install --no-cache-dir .

# ── runtime dirs ─────────────────────────────────────────────────────────────
# Default state/reports paths live under /data; override via ORA_STATE_DB_PATH
# and ORA_REPORTS_DIR to point at a named volume for persistence across restarts.
RUN mkdir -p /data/reports /data/gitops /home/ora/.kube \
    && chown -R ora:ora /data /app /home/ora/.kube

USER ora

EXPOSE 8023

# kubeconfig is mounted at runtime:
#   -v ~/.kube/config:/home/ora/.kube/config:ro
# Secrets come from env (ORA_ANTHROPIC_API_KEY, etc.) or an --env-file.
CMD ["ora-server"]
