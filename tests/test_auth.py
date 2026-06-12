"""Tests for auth middleware in ora/server.py.

Uses FastAPI TestClient (synchronous ASGI test harness).
"""
import sys
from pathlib import Path
from unittest.mock import patch, MagicMock

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))


# ---------------------------------------------------------------------------
# Shared helpers / fixtures
# ---------------------------------------------------------------------------

def _make_client(token: str, tmp_path):
    """Return a TestClient with settings.api_token=token and a tmp DB path."""
    from fastapi.testclient import TestClient
    from ora.config import settings
    import ora.store as store_mod

    db_path = str(tmp_path / "auth_test.db")

    # We need to patch settings *before* the middleware closure evaluates it;
    # since the middleware reads settings at request time we can just monkeypatch
    # the settings object attributes directly.
    settings.api_token = token
    settings.state_db_path = db_path
    store_mod.init_db()

    # Prevent background tasks / triage from running during tests
    with patch("ora.server.triage_with_routing", return_value=({}, {})), \
         patch("ora.server.notify_report"), \
         patch("ora.server.save_report", return_value=Path(db_path)):
        from ora.server import app
        client = TestClient(app, raise_server_exceptions=True)
        yield client

    # Restore token to empty so other tests are unaffected
    settings.api_token = ""


@pytest.fixture
def client_no_token(tmp_path):
    """TestClient with no API token (dev mode)."""
    yield from _make_client("", tmp_path)


@pytest.fixture
def client_with_token(tmp_path):
    """TestClient with api_token='s3cr3t'."""
    yield from _make_client("s3cr3t", tmp_path)


# ---------------------------------------------------------------------------
# Tests: no token configured (dev mode — everything allowed)
# ---------------------------------------------------------------------------

class TestNoToken:
    def test_healthz_allowed(self, client_no_token):
        r = client_no_token.get("/healthz")
        assert r.status_code == 200

    def test_reports_allowed_without_header(self, client_no_token):
        r = client_no_token.get("/reports")
        # 200 even without auth header when token is empty
        assert r.status_code == 200


# ---------------------------------------------------------------------------
# Tests: token configured
# ---------------------------------------------------------------------------

class TestWithToken:
    def test_healthz_always_allowed_no_header(self, client_with_token):
        """GET /healthz must be reachable even without Authorization."""
        r = client_with_token.get("/healthz")
        assert r.status_code == 200

    def test_healthz_always_allowed_with_header(self, client_with_token):
        r = client_with_token.get(
            "/healthz", headers={"Authorization": "Bearer s3cr3t"}
        )
        assert r.status_code == 200

    def test_protected_route_no_header_returns_401(self, client_with_token):
        r = client_with_token.get("/reports")
        assert r.status_code == 401

    def test_protected_route_wrong_bearer_returns_401(self, client_with_token):
        r = client_with_token.get(
            "/reports", headers={"Authorization": "Bearer wrongtoken"}
        )
        assert r.status_code == 401

    def test_protected_route_wrong_scheme_returns_401(self, client_with_token):
        r = client_with_token.get(
            "/reports", headers={"Authorization": "Token s3cr3t"}
        )
        assert r.status_code == 401

    def test_protected_route_correct_bearer_succeeds(self, client_with_token):
        r = client_with_token.get(
            "/reports", headers={"Authorization": "Bearer s3cr3t"}
        )
        assert r.status_code != 401

    def test_post_route_no_header_returns_401(self, client_with_token):
        r = client_with_token.post("/reports/clear")
        assert r.status_code == 401

    def test_post_route_correct_bearer_succeeds(self, client_with_token):
        r = client_with_token.post(
            "/reports/clear",
            headers={"Authorization": "Bearer s3cr3t"},
            follow_redirects=True,
        )
        assert r.status_code != 401
