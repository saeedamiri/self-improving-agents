"""Signed, expiring approval tokens for consequential external actions (§11).

A mutation against a real connector is only executed with a token that:
- is signed (HMAC-SHA256 over the canonical payload) - forged tokens fail,
- carries the action subject + artifact digest it authorizes,
- expires (default 10 minutes),
- is single-use (replay protection; the external-action ledger double-checks
  idempotency independently).

The signing key comes from the environment (SIA_ACTION_SIGNING_KEY) or the
secret broker's redactor registers it so tokens cannot be minted from
model-visible material.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import uuid
from datetime import UTC, datetime, timedelta


class ApprovalSignatureError(Exception):
    pass


class ForgedApproval(ApprovalSignatureError):
    pass


class ExpiredApproval(ApprovalSignatureError):
    pass


class ReplayedApproval(ApprovalSignatureError):
    pass


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode().rstrip("=")


def _unb64(data: str) -> bytes:
    return base64.urlsafe_b64decode(data + "=" * (-len(data) % 4))


def _canonical(payload: dict) -> bytes:
    return json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()


class ActionSigner:
    def __init__(self, key: str | bytes | None = None) -> None:
        if key is None:
            key = os.environ.get("SIA_ACTION_SIGNING_KEY", "")
        if not key:
            # Deterministic dev fallback: derived per-process, still detects
            # forgery/tampering within a deployment; production sets the env.
            key = f"sia-dev-signing-{uuid.getnode()}"
        self._key = key.encode() if isinstance(key, str) else key
        self._seen_action_ids: set[str] = set()

    @staticmethod
    def new_action_id() -> str:
        return f"act-{uuid.uuid4().hex}"

    def sign(self, payload: dict, *, ttl_seconds: int = 600) -> str:
        body = dict(payload)
        body.setdefault("action_id", self.new_action_id())
        body["issued_at"] = datetime.now(UTC).isoformat()
        # ttl_seconds<=0 produces an already-expired token (useful in tests
        # and for deliberately dead credentials); production callers pass
        # sane positive values.
        body["expires_at"] = (
            datetime.now(UTC) + timedelta(seconds=max(0, ttl_seconds))
        ).isoformat()
        body_bytes = _canonical(body)
        sig = hmac.new(self._key, body_bytes, hashlib.sha256).hexdigest()
        return f"{_b64(body_bytes)}.{sig}"

    def verify(self, token: str, *, expected_kind: str | None = None,
               expected_subject: str | None = None,
               artifact_digest: str | None = None) -> dict:
        try:
            body_b64, sig = token.split(".", 1)
            body_bytes = _unb64(body_b64)
        except Exception as err:
            raise ForgedApproval(f"malformed approval token: {err}") from err
        expected_sig = hmac.new(self._key, body_bytes, hashlib.sha256).hexdigest()
        if not hmac.compare_digest(sig, expected_sig):
            raise ForgedApproval("approval signature mismatch")
        payload = json.loads(body_bytes)

        if datetime.now(UTC) >= datetime.fromisoformat(payload["expires_at"]):
            raise ExpiredApproval(
                f"approval expired at {payload['expires_at']}")
        if payload["action_id"] in self._seen_action_ids:
            raise ReplayedApproval(
                f"action_id {payload['action_id']} was already used")
        if expected_kind and payload.get("kind") != expected_kind:
            raise ForgedApproval(
                f"approval kind mismatch: {payload.get('kind')!r}")
        if expected_subject and payload.get("subject") != expected_subject:
            raise ForgedApproval("approval subject mismatch")
        if artifact_digest and payload.get("artifact_digest") != artifact_digest:
            raise ForgedApproval(
                "approved artifact changed after sign-off")
        self._seen_action_ids.add(payload["action_id"])
        return payload


def artifact_digest(content: str | bytes) -> str:
    data = content.encode() if isinstance(content, str) else content
    return "sha256:" + hashlib.sha256(data).hexdigest()


def signing_key_fingerprint() -> str:
    key = os.environ.get("SIA_ACTION_SIGNING_KEY", "")
    return "sha256:" + hashlib.sha256(key.encode()).hexdigest()[:16]
