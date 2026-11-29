"""WP-01: shared-token door lock. Tests run fully offline - no DB, no live
server/main.py app (which needs Postgres via its lifespan) - the middleware
and WS-guard logic are tested against pure functions and a tiny throwaway
app, matching the isolation pattern in tests/test_config.py."""

from __future__ import annotations

import pytest
from fastapi import FastAPI, WebSocket
from fastapi.testclient import TestClient
from server.auth import AccessTokenMiddleware, is_auth_enabled, verify_token

# -- pure functions -----------------------------------------------------------


def test_disabled_when_env_unset(monkeypatch):
    monkeypatch.delenv("SIA_ACCESS_TOKEN", raising=False)
    assert is_auth_enabled() is False
    assert verify_token(None) is True
    assert verify_token("anything") is True


def test_disabled_when_env_blank(monkeypatch):
    monkeypatch.setenv("SIA_ACCESS_TOKEN", "   ")
    assert is_auth_enabled() is False
    assert verify_token(None) is True


def test_enabled_rejects_missing_or_wrong_token(monkeypatch):
    monkeypatch.setenv("SIA_ACCESS_TOKEN", "secret123")
    assert is_auth_enabled() is True
    assert verify_token(None) is False
    assert verify_token("") is False
    assert verify_token("wrong") is False


def test_enabled_accepts_correct_token(monkeypatch):
    monkeypatch.setenv("SIA_ACCESS_TOKEN", "secret123")
    assert verify_token("secret123") is True


# -- HTTP middleware, against a throwaway app (no DB, no lifespan) ------------


def _build_app() -> FastAPI:
    app = FastAPI()
    app.add_middleware(AccessTokenMiddleware)

    @app.get("/api/probe")
    async def probe() -> dict:
        return {"ok": True}

    return app


def test_http_open_when_unset(monkeypatch):
    monkeypatch.delenv("SIA_ACCESS_TOKEN", raising=False)
    client = TestClient(_build_app())
    resp = client.get("/api/probe")
    assert resp.status_code == 200


def test_http_rejects_without_header_when_set(monkeypatch):
    monkeypatch.setenv("SIA_ACCESS_TOKEN", "secret123")
    client = TestClient(_build_app())
    resp = client.get("/api/probe")
    assert resp.status_code == 401


def test_http_rejects_wrong_token(monkeypatch):
    monkeypatch.setenv("SIA_ACCESS_TOKEN", "secret123")
    client = TestClient(_build_app())
    resp = client.get("/api/probe", headers={"Authorization": "Bearer nope"})
    assert resp.status_code == 401


def test_http_accepts_correct_bearer_token(monkeypatch):
    monkeypatch.setenv("SIA_ACCESS_TOKEN", "secret123")
    client = TestClient(_build_app())
    resp = client.get("/api/probe", headers={"Authorization": "Bearer secret123"})
    assert resp.status_code == 200
    assert resp.json() == {"ok": True}


def test_http_options_preflight_never_blocked(monkeypatch):
    """CORS preflight requests never carry a custom Authorization header -
    the middleware must not block them regardless of ordering relative to
    CORSMiddleware in the real app."""
    monkeypatch.setenv("SIA_ACCESS_TOKEN", "secret123")
    client = TestClient(_build_app())
    resp = client.options("/api/probe")
    assert resp.status_code != 401


# -- WebSocket guard, mirrors the /ws/{run_id} handler's check ---------------


def _build_ws_app() -> FastAPI:
    app = FastAPI()

    @app.websocket("/ws-probe")
    async def ws_probe(websocket: WebSocket) -> None:
        if not verify_token(websocket.query_params.get("token")):
            await websocket.close(code=1008)
            return
        await websocket.accept()
        await websocket.send_text("hello")
        await websocket.close()

    return app


def test_ws_open_when_unset(monkeypatch):
    monkeypatch.delenv("SIA_ACCESS_TOKEN", raising=False)
    client = TestClient(_build_ws_app())
    with client.websocket_connect("/ws-probe") as ws:
        assert ws.receive_text() == "hello"


def test_ws_rejected_without_token_when_set(monkeypatch):
    monkeypatch.setenv("SIA_ACCESS_TOKEN", "secret123")
    client = TestClient(_build_ws_app())
    with (
        pytest.raises(Exception),  # noqa: B017 - starlette raises WebSocketDisconnect on refused handshake
        client.websocket_connect("/ws-probe"),
    ):
        pass


def test_ws_accepted_with_correct_token_query_param(monkeypatch):
    monkeypatch.setenv("SIA_ACCESS_TOKEN", "secret123")
    client = TestClient(_build_ws_app())
    with client.websocket_connect("/ws-probe?token=secret123") as ws:
        assert ws.receive_text() == "hello"
