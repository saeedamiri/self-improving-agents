"""Typed tool execution: every call returns a ToolResult record.

The model receives only the redacted/truncated rendering (render_for_model);
the full structured truth is persisted through the event stream where oversized
strings are spilled to immutable artifacts.
"""

from __future__ import annotations

import json
from typing import Any

from sia.documents import DocumentCorpus
from sia.sandbox.base import Sandbox
from sia.tools.result import ToolResult
from sia.tools.web import web_search

_READ_LIMIT = 8_000
_LIST_LIMIT = 200

TOOL_SPECS: dict[str, str] = {
    "write_file": "Create/overwrite a file. args: path (str), content (str)",
    "read_file": "Read a file's contents. args: path (str)",
    "list_files": "List workspace files. args: subdir (str, optional, default '')",
    "run_cmd": "Run a shell command in the workspace. args: cmd (str)",
    "web_search": "Search the web. args: query (str), max_results (int, optional)",
    "search_documents": (
        "Search ingested reference documents for relevant, cited passages. "
        "args: query (str), top_k (int, optional, default 5)"
    ),
}


def _clip(text: str, limit: int) -> tuple[str, bool]:
    return (text[:limit], True) if len(text) > limit else (text, False)


class ToolExecutor:
    def __init__(
        self,
        sandbox: Sandbox | None = None,
        *,
        allow_web: bool = False,
        document_corpus: DocumentCorpus | None = None,
        protected_paths: list[str] | None = None,
        invocation_store=None,
        run_id: str = "",
        extra_tools: dict[str, str] | None = None,
        extra_handlers: dict[str, Any] | None = None,
    ) -> None:
        """``invocation_store`` (optional Store) enables idempotent replay:
        a request_id seen before returns the recorded result instead of
        re-executing - recovery can never duplicate a side effect.

        ``document_corpus`` (WP-17, optional): passing a pre-ingested
        ``DocumentCorpus`` both grants and powers the ``search_documents``
        tool, mirroring ``allow_web``'s opt-in shape exactly - most tasks
        don't need it, so it's off unless a caller supplies one.

        Domain plugins (Stage 5+) extend the executor with ``extra_tools``
        (name -> spec line) and ``extra_handlers`` (name -> async handler
        receiving the args dict and returning a ToolResult). A worker can only
        call what its bundle granted - ungranted tools deny by absence, and
        explicitly denied when another role's tool name is attempted via
        denial entries in ``extra_denials``.
        """
        self._sandbox = sandbox
        self._allow_web = allow_web
        self._documents = document_corpus
        self._invocations = invocation_store
        self._run_id = run_id
        self._extra_specs: dict[str, str] = dict(extra_tools or {})
        self._extra_handlers: dict[str, Any] = dict(extra_handlers or {})
        self._extra_denials: set[str] = set()
        # Protected evaluator/acceptance files (Stage 1 / WS5): workers may read
        # but never modify these. Matched as normalized slash prefixes.
        self._protected = [
            p.replace("\\", "/").rstrip("/").lower() for p in (protected_paths or [])
        ]

    def deny_tool(self, name: str) -> None:
        """Explicitly register a known-but-ungranted tool so attempts get a
        typed permission denial instead of 'unknown tool'."""
        self._extra_denials.add(name)

    @property
    def granted_tools(self) -> list[str]:
        return sorted(self._extra_handlers)

    def _is_protected(self, rel_path: str) -> bool:
        norm = rel_path.replace("\\", "/").lower()
        return any(norm == p or norm.startswith(p + "/") for p in self._protected)

    async def _find_replay(self, request_id: str) -> dict | None:
        if not (self._invocations and request_id):
            return None
        find = getattr(self._invocations, "find_invocation_by_request", None)
        if find is None:
            return None
        try:
            return await find(run_id=self._run_id, request_id=request_id)
        except Exception:  # noqa: BLE001 - replay lookup must never crash execution
            return None

    async def _record_replay(self, result: ToolResult, args_json: str) -> None:
        if not (self._invocations and result.request_id):
            return
        record = getattr(self._invocations, "record_invocation", None)
        if record is None:
            return
        try:
            await record(
                run_id=self._run_id,
                request_id=result.request_id,
                tool=result.tool,
                args_json=args_json,
                ok=result.ok,
                exit_code=result.exit_code,
                duration_ms=result.duration_ms,
                timed_out=result.timed_out,
                stdout=result.stdout,
                stderr=result.stderr,
            )
        except Exception as err:  # noqa: BLE001 - replay persistence is best-effort
            print(f"[tools] invocation record failed ({result.tool}): {err}")

    @property
    def specs(self) -> str:
        available = {
            name: desc
            for name, desc in TOOL_SPECS.items()
            if (self._allow_web or name != "web_search")
            and (self._documents is not None or name != "search_documents")
        }
        available.update(self._extra_specs)
        return "\n".join(f"- {name}: {desc}" for name, desc in available.items())

    async def execute(self, name: str, args: dict[str, Any], request_id: str = "") -> ToolResult:
        args_json = json.dumps(args, ensure_ascii=False, default=str, sort_keys=True)
        # Idempotent replay (Stage 2): a known request_id returns the recorded
        # result instead of re-executing the side effect.
        replay = await self._find_replay(request_id)
        if replay is not None:
            return ToolResult(
                tool=replay.get("tool", name),
                ok=bool(replay.get("ok")),
                request_id=request_id,
                exit_code=replay.get("exit_code"),
                stdout=replay.get("stdout") or "",
                stderr=replay.get("stderr") or "",
                duration_ms=replay.get("duration_ms") or 0,
                timed_out=bool(replay.get("timed_out")),
                args_echo=args_json[:300],
            )
        try:
            extra_handler = self._extra_handlers.get(name)
            if name in self._extra_denials and extra_handler is None:
                result = ToolResult(
                    tool=name,
                    ok=False,
                    denial=f"tool '{name}' exists but is not granted to this worker",
                )
                return await self._finalize(result, args_json, request_id)
            if extra_handler is not None:
                result = await extra_handler(args)
                return await self._finalize(result, args_json, request_id)
            handler = getattr(self, f"_tool_{name}", None)
            if handler is None:
                result = ToolResult.failure(
                    name,
                    f"unknown tool '{name}'. Available: see your tool list",
                )
            elif name == "web_search" and not self._allow_web:
                result = ToolResult(
                    tool=name,
                    ok=False,
                    denial="web access is not enabled for this agent",
                )
            elif name == "search_documents" and self._documents is None:
                result = ToolResult(
                    tool=name,
                    ok=False,
                    denial="no document corpus is configured for this agent",
                )
            else:
                result = await handler(**args)
        except TypeError as err:
            result = ToolResult.failure(name, f"bad arguments: {err}")
        except Exception as err:  # noqa: BLE001 - tool errors are data, not crashes
            result = ToolResult.failure(name, f"{type(err).__name__}: {err}")
        return await self._finalize(result, args_json, request_id)

    async def _finalize(self, result: ToolResult, args_json: str, request_id: str) -> ToolResult:
        result.args_echo = args_json[:300]
        result.request_id = request_id
        await self._record_replay(result, args_json)
        return result

    # -- implementations -------------------------------------------------------

    async def _tool_write_file(self, path: str, content: str) -> ToolResult:
        started = _now()
        if self._is_protected(path):
            return ToolResult(
                tool="write_file",
                ok=False,
                denial=f"'{path}' is a protected evaluator file and cannot be modified",
                duration_ms=_elapsed(started),
                args_echo=f"path={path} bytes={len(content)}",
            )
        self._sandbox.write_file(path, content)
        return ToolResult(
            tool="write_file", ok=True, duration_ms=_elapsed(started),
            args_echo=f"path={path} bytes={len(content)}",
        )

    async def _tool_read_file(self, path: str) -> ToolResult:
        started = _now()
        text, truncated = _clip(self._sandbox.read_file(path), _READ_LIMIT)
        return ToolResult(
            tool="read_file", ok=True, duration_ms=_elapsed(started),
            stdout=text, truncated=truncated, args_echo=f"path={path}",
        )

    async def _tool_list_files(self, subdir: str = "") -> ToolResult:
        import time

        started = time.monotonic()
        base = self._sandbox.resolve(subdir) if subdir else self._sandbox.workspace_dir
        if not base.exists():
            return ToolResult(tool="list_files", ok=True, stdout=f"(no such directory: {subdir})")
        entries = sorted(
            str(p.relative_to(self._sandbox.workspace_dir)).replace("\\", "/")
            + ("/" if p.is_dir() else "")
            for p in base.rglob("*")
            if p.is_file() or p.is_dir()
        )
        listing = "\n".join(entries[:_LIST_LIMIT]) if entries else "(workspace is empty)"
        text, truncated = _clip(listing, _READ_LIMIT)
        return ToolResult(
            tool="list_files", ok=True, duration_ms=_elapsed(started),
            stdout=text, truncated=truncated, args_echo=f"subdir={subdir!r}",
        )

    async def _tool_run_cmd(self, cmd: str) -> ToolResult:
        exec_result = await self._sandbox.exec(cmd)
        return ToolResult(
            tool="run_cmd",
            ok=exec_result.ok,
            exit_code=exec_result.exit_code,
            stdout=exec_result.stdout,
            stderr=exec_result.stderr,
            duration_ms=exec_result.duration_ms,
            timed_out=exec_result.timed_out,
            args_echo=cmd[:300],
        )

    async def _tool_web_search(self, query: str, max_results: int = 5) -> ToolResult:
        started = _now()
        answer = await web_search(query, max_results=max_results)
        failed = answer.startswith("ERROR")
        return ToolResult(
            tool="web_search", ok=not failed,
            error=answer if failed else "",
            stdout="" if failed else answer,
            duration_ms=_elapsed(started),
            args_echo=f"query={query!r}",
        )

    async def _tool_search_documents(self, query: str, top_k: int = 5) -> ToolResult:
        """WP-17: cited passages from the pre-ingested document corpus - see
        src/sia/documents/store.py. Never claims a fact without a
        (source file, line range) the caller can go check."""
        started = _now()
        results = self._documents.search(query, top_k=top_k)
        if not results:
            return ToolResult(
                tool="search_documents", ok=True,
                stdout="(no matching passages found)",
                duration_ms=_elapsed(started),
                args_echo=f"query={query!r}",
            )
        rendered = "\n\n".join(
            f"[{r.citation()}] (score {r.score:.2f})\n{r.text}" for r in results
        )
        text, truncated = _clip(rendered, _READ_LIMIT)
        return ToolResult(
            tool="search_documents", ok=True,
            stdout=text, truncated=truncated,
            duration_ms=_elapsed(started),
            args_echo=f"query={query!r} top_k={top_k}",
        )


def _now() -> float:
    import time

    return time.monotonic()


def _elapsed(started: float) -> int:
    import time

    return int((time.monotonic() - started) * 1000)
