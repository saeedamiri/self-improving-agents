"""Claude through the local Claude Code CLI (`claude -p`), as an LLM provider.

Every other provider speaks `/v1/chat/completions`. This one runs the CLI in
print mode, billed to the account its token belongs to - a Claude subscription,
via the long-lived token `claude setup-token` prints. It exposes the same
`chat.completions.create(...)` and `models.list()` surface as `AsyncOpenAI`, so
`LLMClient`'s retries, deadlines, circuit breaker and tracing apply unchanged,
and it is selected exactly like any other provider: by a role naming it.

The CLI is an agent, not a completion endpoint, so each call strips it back to
one: no tools (`--tools ""`), no CLAUDE.md, skills, hooks or MCP servers
(`--safe-mode`), a system prompt that *replaces* the agent's own, no saved
session, and an empty scratch directory as cwd so no project is in view.

Two ways to log in, checked in this order:

1. **A Claude auth token** (from `claude setup-token`), entered by the operator
   in the dashboard when a login is needed, for **one run**. It is bound to that
   run's asyncio task (`bind_run_token`), so only that run's LLM calls see it,
   and it is dropped when the run parks at the human gate or ends. Nothing
   stores it: not a file, not `.env`, not the database, not an event, not a
   process-wide variable. The next run that needs a login asks again. It reaches
   exactly one place, the CLI subprocess's environment as
   `CLAUDE_CODE_OAUTH_TOKEN`, and is masked out of any error text.
2. **The CLI's own normal login** (`claude auth login`), used when the run has
   no token.

`ANTHROPIC_API_KEY` and `ANTHROPIC_AUTH_TOKEN` are always removed from the
subprocess environment: the CLI prefers them over both logins, which would
silently move billing from the subscription to paid API usage (WP-19: no env var
may select a paid model).

Known limits: the CLI takes no `temperature` or `max_tokens`, so both are
ignored; a multi-turn conversation is rendered as a transcript in one prompt,
because print mode cannot be handed prior assistant turns.
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import tempfile
from collections.abc import Callable
from contextvars import ContextVar
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

#: Current Claude models, cheapest first. The CLI accepts any model id it knows;
#: this list only feeds the model picker, so a new id works before it is added.
CLAUDE_MODELS = [
    "claude-haiku-4-5-20251001",
    "claude-sonnet-5",
    "claude-opus-5-5",
    "claude-fable-5-1",
]

TOKEN_ENV = "CLAUDE_CODE_OAUTH_TOKEN"
_BILLING_OVERRIDES = ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN")
#: The host may itself be running inside a Claude Code session (an agent
#: started the server). Those variables describe *that* session, not this call.
_SESSION_PREFIXES = ("CLAUDE_CODE_", "CLAUDECODE", "CLAUDE_PID", "CLAUDE_EFFORT")
_DEFAULT_SYSTEM = "You are a helpful assistant."


class RunToken:
    """One run's Claude auth token, held for as long as that run needs it.

    `clear()` drops it - at the human gate, and when the run's task ends. The
    value never appears in a repr, so it cannot leak through a traceback.
    """

    __slots__ = ("_value",)

    def __init__(self, value: str | None = None) -> None:
        self._value = (value or "").strip() or None

    def set(self, value: str | None) -> None:
        self._value = (value or "").strip() or None

    def clear(self) -> None:
        self._value = None

    def reveal(self) -> str | None:
        return self._value

    def __repr__(self) -> str:
        return f"RunToken(set={self._value is not None})"


#: Per-task, not per-process: asyncio copies the context into each task at
#: creation, so a run's own task and the tasks it spawns see its token, and no
#: other run - or anything outside a run - ever does.
_RUN_TOKEN: ContextVar[RunToken | None] = ContextVar("sia_claude_run_token", default=None)


def bind_run_token(holder: RunToken) -> None:
    """Call first thing inside a run's own task."""
    _RUN_TOKEN.set(holder)


def current_token() -> str | None:
    holder = _RUN_TOKEN.get()
    return holder.reveal() if holder is not None else None


class ClaudeCliError(RuntimeError):
    """A failed CLI call, pre-classified into LLMClient's ErrorClass taxonomy."""

    def __init__(self, error_class: str, message: str) -> None:
        super().__init__(message)
        self.error_class = error_class


# -- OpenAI-shaped response objects (only the fields LLMClient reads) ----------


@dataclass
class _Message:
    content: str


@dataclass
class _Choice:
    message: _Message
    finish_reason: str | None


@dataclass
class _Usage:
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0


@dataclass
class _Completion:
    choices: list[_Choice]
    usage: _Usage
    cost_usd: float | None = None


@dataclass
class _Model:
    id: str


@dataclass
class _ModelPage:
    data: list[_Model] = field(default_factory=list)


def render_prompt(messages: list[dict[str, Any]]) -> tuple[str, str]:
    """Split chat messages into (system prompt, stdin prompt).

    System messages are joined in order, wherever they appear - the structured
    output helper appends its JSON instruction as a trailing system message.
    One user message is sent verbatim; anything longer becomes a transcript.
    """
    system = [str(m.get("content", "")) for m in messages if m.get("role") == "system"]
    turns = [m for m in messages if m.get("role") != "system"]
    if len(turns) == 1 and turns[0].get("role") == "user":
        prompt = str(turns[0].get("content", ""))
    else:
        rendered = "\n\n".join(
            f"<{m.get('role', 'user')}>\n{m.get('content', '')}\n</{m.get('role', 'user')}>"
            for m in turns
        )
        prompt = (
            "The conversation so far, oldest first. Write only the assistant's "
            f"next reply - no role tags.\n\n{rendered}"
        )
    return "\n\n".join(s for s in system if s) or _DEFAULT_SYSTEM, prompt


def subprocess_env(token: str | None, base: dict[str, str] | None = None) -> dict[str, str]:
    env = {
        k: v
        for k, v in (base if base is not None else os.environ).items()
        if k not in _BILLING_OVERRIDES and not k.startswith(_SESSION_PREFIXES)
    }
    if token:
        env[TOKEN_ENV] = token
    return env


def classify_result(payload: dict[str, Any]) -> str:
    """ErrorClass value for an `is_error` result from the CLI's JSON output."""
    from sia.llm.client import ErrorClass  # local: client imports this module

    text = str(payload.get("result", "")).lower()
    status = payload.get("api_error_status")
    if "not logged in" in text or "/login" in text or status in (401, 403) or "oauth" in text:
        return ErrorClass.AUTHENTICATION
    if status == 429 or "rate limit" in text or "usage limit" in text:
        return ErrorClass.RATE_LIMIT
    if "prompt is too long" in text or "context" in text and "limit" in text:
        return ErrorClass.CONTEXT_LIMIT
    if isinstance(status, int) and status >= 500 or "overloaded" in text:
        return ErrorClass.PROVIDER_INTERNAL
    if status == 400:
        return ErrorClass.INVALID_REQUEST
    return ErrorClass.UNKNOWN


_FINISH = {"end_turn": "stop", "stop_sequence": "stop", "max_tokens": "length"}


class _Completions:
    def __init__(self, cli: ClaudeCliClient) -> None:
        self._cli = cli

    async def create(
        self,
        *,
        model: str,
        messages: list[dict[str, Any]],
        temperature: float | None = None,  # accepted for parity; the CLI has no such flag
        max_tokens: int | None = None,  # accepted for parity; the CLI has no such flag
        timeout: float | None = None,
    ) -> _Completion:
        system, prompt = render_prompt(messages)
        payload = await self._cli.run(
            ["--model", model, "--output-format", "json"],
            stdin=prompt,
            system=system,
            timeout=timeout,
        )
        if payload.get("is_error"):
            message = self._cli._scrub(str(payload.get("result", "")))[:300]
            raise ClaudeCliError(classify_result(payload), message)
        usage = payload.get("usage") or {}
        prompt_tokens = sum(
            int(usage.get(k) or 0)
            for k in ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens")
        )
        completion_tokens = int(usage.get("output_tokens") or 0)
        return _Completion(
            choices=[
                _Choice(
                    message=_Message(str(payload.get("result") or "")),
                    finish_reason=_FINISH.get(str(payload.get("stop_reason")), "stop"),
                )
            ],
            usage=_Usage(prompt_tokens, completion_tokens, prompt_tokens + completion_tokens),
            cost_usd=payload.get("total_cost_usd"),
        )


class _Chat:
    def __init__(self, cli: ClaudeCliClient) -> None:
        self.completions = _Completions(cli)


class _Models:
    def __init__(self, cli: ClaudeCliClient) -> None:
        self._cli = cli

    async def list(self) -> _ModelPage:
        """The models on offer. Raises only if the CLI is not installed.

        Not being logged in is normal here - a run brings its own token - so
        login state is reported separately, by `logged_in()`.
        """
        await self._cli.run(["--version"], print_mode=False, timeout=30, expect_json=False)
        return _ModelPage([_Model(m) for m in CLAUDE_MODELS])


class ClaudeCliClient:
    def __init__(
        self,
        command: str | list[str] = "claude",
        token: Callable[[], str | None] = current_token,
    ) -> None:
        argv = [command] if isinstance(command, str) else list(command)
        resolved = shutil.which(argv[0])
        self.argv = [resolved or argv[0], *argv[1:]]
        # A callable, read per call, so the client itself holds no token and
        # one shared client serves every run with that run's own token.
        self._token = token
        self.chat = _Chat(self)
        self.models = _Models(self)

    async def logged_in(self) -> bool:
        """This run's token, or the CLI's own login. No model call spent.

        A token counts without being checked; a bad one surfaces as
        `authentication` on the run's first real call.
        """
        if self._token():
            return True
        try:
            status = await self.run(["auth", "status"], print_mode=False, timeout=30)
        except ClaudeCliError:
            return False
        return bool(status.get("loggedIn"))

    def _scrub(self, text: str) -> str:
        token = self._token()
        return text.replace(token, "***") if token else text

    async def run(
        self,
        args: list[str],
        *,
        stdin: str = "",
        system: str | None = None,
        timeout: float | None = None,
        print_mode: bool = True,
        expect_json: bool = True,
    ) -> dict[str, Any]:
        from sia.llm.client import ErrorClass

        with tempfile.TemporaryDirectory(prefix="sia-claude-") as scratch:
            argv = [*self.argv]
            if print_mode:
                prompt_file = Path(scratch) / "system.txt"
                prompt_file.write_text(system or _DEFAULT_SYSTEM, encoding="utf-8")
                argv += [
                    "-p",
                    "--tools", "",
                    "--safe-mode",
                    "--no-session-persistence",
                    "--disable-slash-commands",
                    "--system-prompt-file", str(prompt_file),
                ]
            argv += args
            try:
                proc = await asyncio.create_subprocess_exec(
                    *argv,
                    cwd=scratch,
                    env=subprocess_env(self._token()),
                    stdin=asyncio.subprocess.PIPE,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                )
            except FileNotFoundError as err:
                raise ClaudeCliError(
                    ErrorClass.INVALID_REQUEST, f"Claude CLI not found: {self.argv[0]}"
                ) from err
            try:
                out, err_out = await asyncio.wait_for(
                    proc.communicate(stdin.encode("utf-8")), timeout=timeout
                )
            except TimeoutError as err:
                raise ClaudeCliError(ErrorClass.TIMEOUT, "Claude CLI call timed out") from err
            finally:
                # Cancellation (the caller's own deadline) must not orphan a CLI.
                if proc.returncode is None:
                    proc.kill()
                    await proc.wait()
        if not expect_json:
            if proc.returncode != 0:
                detail = self._scrub((err_out or out).decode("utf-8", "replace").strip())[:300]
                raise ClaudeCliError(
                    ErrorClass.PROVIDER_INTERNAL, f"Claude CLI exited {proc.returncode}: {detail}"
                )
            return {}
        try:
            payload = json.loads(out.decode("utf-8", "replace"))
        except json.JSONDecodeError as err:
            detail = self._scrub((err_out or out).decode("utf-8", "replace").strip())[:300]
            raise ClaudeCliError(
                ErrorClass.PROVIDER_INTERNAL,
                f"Claude CLI exited {proc.returncode} without a JSON result: {detail}",
            ) from err
        if not isinstance(payload, dict):
            raise ClaudeCliError(ErrorClass.PROVIDER_INTERNAL, "Claude CLI returned non-object JSON")
        return payload
