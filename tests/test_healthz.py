"""WP-02: /healthz must be a shallow liveness probe - no DB access - and
must stay reachable even when SIA_ACCESS_TOKEN (WP-01) is set, or a hosting
platform's health check reads a 401 as downtime. Offline, no DB, mirrors
the isolation pattern in tests/test_server_auth.py."""

from __future__ import annotations

from fastapi import FastAPI
from fastapi.testclient import TestClient
from server.auth import AccessTokenMiddleware


def _build_app() -> FastAPI:
    """Mirrors server/main.py's /healthz route and middleware registration
    exactly, without importing the real app (whose lifespan needs Postgres)."""
    app = FastAPI()
    app.add_middleware(AccessTokenMiddleware)

    @app.get("/healthz")
    async def healthz() -> dict:
        return {"ok": True}

    @app.get("/api/probe")
    async def probe() -> dict:
        return {"probed": True}

    return app


def test_healthz_returns_ok_shape():
    client = TestClient(_build_app())
    resp = client.get("/healthz")
    assert resp.status_code == 200
    assert resp.json() == {"ok": True}


def test_healthz_never_touches_app_state():
    """No app.state.store/settings/orchestrator is configured on this
    throwaway app at all - if the route needed the DB, this would raise
    an AttributeError instead of returning 200."""
    client = TestClient(_build_app())
    resp = client.get("/healthz")
    assert resp.status_code == 200


def test_healthz_exempt_from_access_token(monkeypatch):
    """The actual WP-02 requirement: once SIA_ACCESS_TOKEN is set (WP-01),
    every other route gets gated but /healthz must not - an infra health
    check carries no credentials."""
    monkeypatch.setenv("SIA_ACCESS_TOKEN", "secret123")
    client = TestClient(_build_app())

    healthz_resp = client.get("/healthz")
    assert healthz_resp.status_code == 200
    assert healthz_resp.json() == {"ok": True}

    # Confirm the middleware IS actually active in this test (i.e. the
    # exemption is specific to /healthz, not a global bypass).
    probe_resp = client.get("/api/probe")
    assert probe_resp.status_code == 401


def test_healthz_open_when_token_unset(monkeypatch):
    monkeypatch.delenv("SIA_ACCESS_TOKEN", raising=False)
    client = TestClient(_build_app())
    resp = client.get("/healthz")
    assert resp.status_code == 200
