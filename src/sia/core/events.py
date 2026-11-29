"""Versioned append-only JSONL event log (schema v2).

Envelope per event:
  event_id       stable unique id
  schema_version 2
  seq            monotonic per run - continues across log reopen (no reset)
  ts             UTC ISO timestamp
  type           event type
  actor          who emitted (agent role / system / human)
  org_id         organization scope (constant "default" in Phase 2A)
  run_id         owning run
  redaction_class public / model_visible / protected / secret classification
  caused_by      optional parent event_id (causal chain)

Execution identity (plan §6 WS1): work_order_id, attempt_id and a
policy_bundle reference ride the ENVELOPE whenever the emitter knows them -
production emitters stamp work-order-scoped events (tool results, agent
steps, scheduler node transitions, quality-loop phases) instead of hiding
those ids inside payloads, so forensic replay can filter/join by work order.

Redaction runs on every payload string before persistence. Strings larger than
max_inline_chars are stored as immutable artifact files and replaced by an
{"$artifact": ...} reference; raw content never enters the JSONL.
"""

from __future__ import annotations

import hashlib
import json
import threading
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sia.core.redaction import Redactor, default_redactor

SCHEMA_VERSION = 2
_RESERVED = {
    "seq",
    "ts",
    "type",
    "event_id",
    "schema_version",
    "actor",
    "caused_by",
    "org_id",
    "run_id",
}


def utcnow_iso() -> str:
    return datetime.now(UTC).isoformat()


class EventLog:
    """One JSONL file per run; append-only, thread-safe, replayable."""

    def __init__(
        self,
        path: Path | str,
        *,
        org_id: str = "default",
        redactor: Redactor | None = None,
        max_inline_chars: int = 4000,
    ) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.org_id = org_id
        self.redactor = redactor or default_redactor()
        self.max_inline_chars = max_inline_chars
        self.artifacts_dir = self.path.parent / "artifacts"
        self._lock = threading.Lock()
        self._seq = self._last_persisted_seq()

    # -- sequence continuity -------------------------------------------------

    def _last_persisted_seq(self) -> int:
        if not self.path.exists():
            return 0
        last = 0
        try:
            with open(self.path, encoding="utf-8-sig") as f:
                for line in f:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        candidate = json.loads(line).get("seq", 0)
                        last = max(last, int(candidate))
                    except (json.JSONDecodeError, TypeError, ValueError):
                        continue
        except OSError:
            return 0
        return last

    # -- emission --------------------------------------------------------------

    def _spill_if_large(self, value: Any) -> Any:
        if not (isinstance(value, str) and len(value) > self.max_inline_chars):
            return None
        redacted = self.redactor.redact_text(value)
        self.artifacts_dir.mkdir(parents=True, exist_ok=True)
        digest = hashlib.sha256(redacted.encode("utf-8")).hexdigest()
        name = f"{digest[:16]}.txt"
        artifact_path = self.artifacts_dir / name
        if not artifact_path.exists():
            artifact_path.write_text(redacted, encoding="utf-8")
        return {
            "$artifact": {
                "file": name,
                "sha256": digest,
                "bytes": len(redacted.encode("utf-8")),
                "preview": redacted[:200],
            }
        }

    def _prepare_payload(self, payload: dict[str, Any]) -> dict[str, Any]:
        prepared: dict[str, Any] = {}
        for key, value in payload.items():
            stored_key = f"{key}_x" if key in _RESERVED else key
            spilled = self._spill_if_large(value)
            prepared[stored_key] = spilled if spilled is not None else self.redactor.redact_obj(
                value
            )
        return prepared

    def emit(
        self,
        event_type: str,
        *,
        actor: str = "system",
        caused_by: str | None = None,
        work_order_id: str | None = None,
        attempt_id: int | None = None,
        policy_bundle: str | None = None,
        redaction_class: str = "public",
        **payload: Any,
    ) -> dict:
        with self._lock:
            self._seq += 1
            event: dict[str, Any] = {
                "event_id": uuid.uuid4().hex,
                "schema_version": SCHEMA_VERSION,
                "seq": self._seq,
                "ts": utcnow_iso(),
                "type": event_type,
                "actor": actor,
                "org_id": self.org_id,
                "run_id": self.path.parent.name,
                "redaction_class": redaction_class or "public",
            }
            if work_order_id:
                event["work_order_id"] = work_order_id
            if attempt_id is not None:
                event["attempt_id"] = attempt_id
            if policy_bundle:
                event["policy_bundle"] = policy_bundle
            if caused_by:
                event["caused_by"] = caused_by
            event.update(self._prepare_payload(payload))
            with open(self.path, "a", encoding="utf-8") as f:
                f.write(json.dumps(event, ensure_ascii=False, default=str) + "\n")
        return event

    def read_all(self) -> list[dict]:
        if not self.path.exists():
            return []
        events: list[dict] = []
        with open(self.path, encoding="utf-8-sig") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    events.append(json.loads(line))
                except json.JSONDecodeError:
                    continue  # corrupt lines are skipped, never fatal to replay
        return events
