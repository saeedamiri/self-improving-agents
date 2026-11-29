"""Minimum access control (WP-01): a shared-token door lock, not a login system.

Unset SIA_ACCESS_TOKEN = fully open (local dev behavior unchanged).
Set SIA_ACCESS_TOKEN = every HTTP request and WebSocket upgrade must carry it.
This is intentionally NOT multi-user auth - see docs/SECURITY_AND_DEPLOYMENT_NOTE.md.
"""

from __future__ import annotations

import hmac
import os

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse


def _configured_token() -> str | None:
    token = os.environ.get("SIA_ACCESS_TOKEN", "").strip()
    return token or None


def is_auth_enabled() -> bool:
    return _configured_token() is not None


def verify_token(provided: str | None) -> bool:
    """True if access is allowed: auth disabled, or `provided` matches the
    configured token (constant-time comparison)."""
    configured = _configured_token()
    if configured is None:
        return True
    if not provided:
        return False
    return hmac.compare_digest(provided, configured)


def bearer_token(request: Request) -> str | None:
    header = request.headers.get("authorization", "")
    if header.lower().startswith("bearer "):
        return header[7:].strip()
    return None


# WP-02: hosting-platform health checks carry no credentials and hit this
# path directly - never gate it, or an infra probe reads a 401 as downtime.
# It leaks nothing sensitive (see GET /healthz in server/main.py).
PUBLIC_PATHS = frozenset({"/healthz"})


class AccessTokenMiddleware(BaseHTTPMiddleware):
    """Rejects unauthenticated HTTP requests when SIA_ACCESS_TOKEN is set.

    OPTIONS and PUBLIC_PATHS are exempt. OPTIONS so CORS preflight keeps
    working regardless of middleware ordering; PUBLIC_PATHS so infra health
    checks aren't mistaken for downtime. Does not cover WebSocket upgrades -
    Starlette's BaseHTTPMiddleware only sees the "http" ASGI scope; the
    /ws/{run_id} handler checks `verify_token` itself via the `token` query
    param before accepting the connection.

    Must be registered so CORSMiddleware wraps it (i.e. add this middleware
    BEFORE calling app.add_middleware(CORSMiddleware, ...)) - Starlette runs
    the last-added middleware outermost, so this ordering keeps CORS headers
    attached to a 401 instead of the browser reporting an opaque CORS error.
    """

    async def dispatch(self, request: Request, call_next):
        if (
            request.method == "OPTIONS"
            or request.url.path in PUBLIC_PATHS
            or not is_auth_enabled()
        ):
            return await call_next(request)
        if not verify_token(bearer_token(request)):
            return JSONResponse({"detail": "unauthorized"}, status_code=401)
        return await call_next(request)
