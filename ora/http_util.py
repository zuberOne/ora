"""Shared HTTP helper with bounded retry/backoff for the read-only tools.

Transient network failures (a Prometheus blip, a Loki restart) should not fail a
whole triage. ``http_get`` retries on connect/timeout errors with exponential
backoff, using the centralized ``http_timeout_seconds`` / ``http_retries`` config.
HTTP status errors (4xx/5xx) are NOT retried here — callers handle those, since a
404 won't fix itself on retry.
"""

import logging
import time

import httpx

from ora.config import settings

log = logging.getLogger(__name__)

_RETRYABLE = (httpx.ConnectError, httpx.ConnectTimeout, httpx.ReadTimeout, httpx.PoolTimeout)


def http_get(
    url: str,
    *,
    headers: dict | None = None,
    params: dict | None = None,
    timeout: float | None = None,
    verify: bool = True,
    retries: int | None = None,
) -> httpx.Response:
    """GET ``url`` with bounded retry on transient connection/timeout errors.

    Returns the ``httpx.Response`` (caller still checks status / raises). Re-raises
    the last transient error if all attempts are exhausted.
    """
    timeout = settings.http_timeout_seconds if timeout is None else timeout
    retries = settings.http_retries if retries is None else retries

    last_exc: Exception | None = None
    for attempt in range(retries + 1):
        try:
            with httpx.Client(timeout=timeout, verify=verify) as c:
                return c.get(url, headers=headers, params=params)
        except _RETRYABLE as e:
            last_exc = e
            if attempt < retries:
                backoff = min(0.5 * (2 ** attempt), 4.0)
                log.warning("http_get %s failed (%s), retry %d/%d in %.1fs",
                            url, type(e).__name__, attempt + 1, retries, backoff)
                time.sleep(backoff)
                continue
            raise
    # Unreachable, but keeps type-checkers happy.
    raise last_exc  # type: ignore[misc]
