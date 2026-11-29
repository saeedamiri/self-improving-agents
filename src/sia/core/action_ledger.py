"""Immutable external-action ledger (PHASE_2_PLAN.md §11).

Every consequential external action is recorded BEFORE and AFTER execution in
an append-only JSONL file keyed by an idempotency key:

    attempted  -> succeeded | failed (+ compensation appended if run)

Guarantees:
- the same idempotency key never executes twice: a recorded success is
  replayed from the ledger instead of re-invoking the side effect;
- failures may be retried under the same key (only successes are final);
- compensation entries reference the original key, giving rollback evidence.

Records carry org_id, actor, kind, subject, artifact digest, approval
action_id and redacted metadata - no raw payloads with customer content.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sia.core.redaction import Redactor, default_redactor


class ExternalActionLedger:
    def __init__(self, path: Path, redactor: Redactor | None = None) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.redactor = redactor or default_redactor()

    # -- storage ----------------------------------------------------------------

    def _append(self, entry: dict) -> dict:
        entry["ts"] = datetime.now(UTC).isoformat()
        entry["entry_id"] = uuid.uuid4().hex
        clean = self.redactor.redact_obj(entry)
        with self.path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(clean, ensure_ascii=False) + "\n")
        return clean

    def entries(self, *, idempotency_key: str | None = None,
                org_id: str | None = None) -> list[dict]:
        if not self.path.exists():
            return []
        out = []
        for line in self.path.read_text(encoding="utf-8-sig").splitlines():
            if not line.strip():
                continue
            try:
                e = json.loads(line)
            except json.JSONDecodeError:
                continue
            if idempotency_key and e.get("idempotency_key") != idempotency_key:
                continue
            if org_id and e.get("org_id") != org_id:
                continue
            out.append(e)
        return out

    def succeeded_result(self, idempotency_key: str) -> dict | None:
        for e in self.entries(idempotency_key=idempotency_key):
            if e.get("status") == "succeeded":
                return e
        return None

    # -- execution ---------------------------------------------------------------

    async def execute(
        self,
        *,
        idempotency_key: str,
        fn: Callable[[], Awaitable[Any]],
        kind: str,
        org_id: str,
        subject: str,
        actor: str,
        approval_action_id: str = "",
        artifact_digest: str = "",
        compensate: Callable[[Any], Awaitable[None]] | None = None,
        metadata: dict | None = None,
    ) -> Any:
        prior = self.succeeded_result(idempotency_key)
        if prior is not None:
            # Idempotent replay: the side effect already happened exactly once.
            self._append({
                "idempotency_key": idempotency_key, "status": "replayed",
                "kind": kind, "org_id": org_id, "subject": subject,
                "actor": actor, "original_entry": prior["entry_id"],
                "approval_action_id": approval_action_id,
            })
            return prior.get("result")

        base = {
            "idempotency_key": idempotency_key, "kind": kind,
            "org_id": org_id, "subject": subject, "actor": actor,
            "approval_action_id": approval_action_id,
            "artifact_digest": artifact_digest,
            "metadata": metadata or {},
        }
        self._append({**base, "status": "attempted"})
        try:
            result = await fn()
        except Exception as err:
            self._append({
                **base, "status": "failed",
                "error": f"{type(err).__name__}: {err}"[:400],
            })
            raise
        self._append({
            **base, "status": "succeeded", "result": _safe(result),
        })
        return result

    async def compensate(
        self,
        *,
        original_key: str,
        fn: Callable[[dict], Awaitable[None]],
        actor: str,
        reason: str,
    ) -> dict:
        original = self.succeeded_result(original_key)
        if original is None:
            raise ValueError(f"nothing succeeded under key '{original_key}'")
        comp_key = f"{original_key}:compensate"
        if self.succeeded_result(comp_key):
            return {"compensated": True, "already": True}

        def _noop(_r: dict) -> None:
            return None

        await self.execute(
            idempotency_key=comp_key,
            fn=lambda: fn(original),
            kind=f"compensation:{original['kind']}",
            org_id=original.get("org_id", ""),
            subject=original.get("subject", ""),
            actor=actor,
            approval_action_id=original.get("approval_action_id", ""),
            metadata={"reason": reason[:300],
                      "compensates": original["entry_id"]},
        )
        return {"compensated": True}


def _safe(value: Any) -> Any:
    try:
        json.dumps(value)
        return value
    except TypeError:
        return repr(value)[:500]
