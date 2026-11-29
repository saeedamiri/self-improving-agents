"""Typed tool-truth records (Stage 1 / Workstream 2).

A ToolResult is the protected raw evidence of one tool execution. Two views exist:
- the full record itself (stdout/stderr/exit code/duration/timeout state), persisted
  via the event log where oversized strings are spilled to immutable artifacts;
- the model-visible rendering produced by ``render_for_model`` - redacted and
  truncated - which is what the LLM actually sees in its history.

Keeping both separate lets replay answer: did the environment fail, did the context
compiler hide something, or did the model misread?
"""

from __future__ import annotations

from functools import lru_cache

from pydantic import BaseModel

from sia.core.redaction import Redactor, default_redactor

MODEL_OUTPUT_LIMIT = 4_000


@lru_cache(maxsize=1)
def _model_view_redactor() -> Redactor:
    """Structural-pattern redactor for the model-visible view (WS2).

    Secrets must be masked BEFORE the text reaches model context or the
    durable session rows - not only in the event-log copy. Environment
    values registered at process start ride along, matching EventLog's
    construction-time behavior.
    """
    return default_redactor()


class ToolResult(BaseModel):
    tool: str
    ok: bool = True
    request_id: str = ""         # idempotency key for this specific invocation
    error: str = ""              # tool-level failure (unknown tool, bad arguments)
    denial: str = ""             # permission denial reason (permissions land later)
    exit_code: int | None = None  # shell tools only; None for pure-file tools
    stdout: str = ""
    stderr: str = ""
    duration_ms: int = 0
    timed_out: bool = False
    args_echo: str = ""          # compact typed-arguments echo for the event stream

    @classmethod
    def failure(cls, tool: str, message: str, **fields: object) -> ToolResult:
        return cls(tool=tool, ok=False, error=message, **fields)  # type: ignore[arg-type]

    def render_for_model(self, limit: int = MODEL_OUTPUT_LIMIT) -> str:
        """The exact redacted/truncated view handed to the model (WS2).

        Redaction runs BEFORE truncation so a secret near the head of a
        large output cannot survive clipping; what returns here is also
        what lands in session history, keeping the delivered copy and the
        durable record consistent.
        """
        redact = _model_view_redactor().redact_text
        if not self.ok:
            detail = f": {redact(self.error)}" if self.error else ""
            if self.denial:
                return f"DENIED ({self.denial})"
            return f"ERROR running '{self.tool}'{detail}"
        parts: list[str] = []
        if self.exit_code is not None:
            parts.append(f"exit={self.exit_code}")
        if self.timed_out:
            parts.insert(0, "TIMED OUT")
        body = redact(self.stdout)
        err = redact(self.stderr)
        truncated = False
        if len(body) > limit:
            body = body[:limit]
            truncated = True
        if len(err) > limit:
            err = err[:limit]
            truncated = True
        parts.append("--- stdout ---")
        parts.append(body or "(empty)")
        if err.strip():
            parts.append("--- stderr ---")
            parts.append(err)
        if truncated:
            parts.append("[output truncated]")
        return "\n".join(parts)

    def to_event(self) -> dict:
        """Structured fields for the event stream (large strings auto-spill)."""
        return {
            "request_id": self.request_id,
            "ok": self.ok,
            "error": self.error,
            "denial": self.denial,
            "exit_code": self.exit_code,
            "duration_ms": self.duration_ms,
            "timed_out": self.timed_out,
            "args_echo": self.args_echo,
        }
