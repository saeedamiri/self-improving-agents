"""Stage 0 smoke demo: one agent working inside its container.

Flow: load settings -> open event log + store -> start sandbox ->
LLM generates a small Python program (structured output) -> file written into
the sandbox workspace -> executed in the sandbox -> result printed.

Usage:
    python -m sia.smoke "print the first 10 fibonacci numbers"
"""

from __future__ import annotations

import asyncio
import sys
import uuid
from datetime import UTC, datetime

from pydantic import BaseModel, Field

from sia.config import load_settings


def _run_id() -> str:
    stamp = datetime.now(UTC).strftime("%Y%m%d-%H%M%S")
    return f"{stamp}-{uuid.uuid4().hex[:6]}"


class CodeFile(BaseModel):
    """Structured contract for the demo agent's answer."""

    filename: str = Field(description="relative path of the python file, e.g. main.py")
    code: str = Field(description="complete runnable python source")


async def run_smoke(goal: str) -> int:
    from sia.core.events import EventLog
    from sia.core.store import Store
    from sia.llm import LLMClient
    from sia.sandbox import create_sandbox
    from sia.schemas import ChatMessage

    settings = load_settings()
    rid = _run_id()
    log = EventLog(settings.run_root / rid / "events.jsonl")
    store = await Store.create(settings.effective_db_dsn())
    exit_code = 0

    print(f"== SIA smoke | run {rid} ==")
    print(f"goal: {goal}\n")

    try:
        await store.create_run(rid, goal=goal)
        log.emit("run.created", run_id=rid, goal=goal)

        box, workspace = await create_sandbox(settings, rid)
        log.emit("sandbox.ready", mode=type(box).__name__, workspace=str(workspace))
        print(f"[1/4] sandbox ready: {type(box).__name__} at {workspace}")

        llm = LLMClient(settings)
        role_cfg = settings.role("default")
        print(f"[2/4] asking {role_cfg.provider}/{role_cfg.model} to write code ...")
        log.emit("llm.request", provider=role_cfg.provider, model=role_cfg.model)
        result = await llm.complete_structured(
            CodeFile,
            [ChatMessage(role="user", content=f"Write a small self-contained Python script that: {goal}")],
            max_tokens=1500,
        )
        log.emit("llm.response", filename=result.filename, latency_ms=0)
        print(f"      generated {result.filename} ({len(result.code)} chars)")

        box.write_file(result.filename, result.code)
        log.emit("file.written", path=result.filename)

        print(f"[3/4] executing in sandbox: python {result.filename}")
        exec_result = await box.exec(f"python {result.filename}")
        log.emit(
            "exec.result",
            cmd=exec_result.cmd,
            exit_code=exec_result.exit_code,
            duration_ms=exec_result.duration_ms,
        )
        print("--- stdout ---")
        print(exec_result.stdout or "(empty)")
        if exec_result.stderr:
            print("--- stderr ---")
            print(exec_result.stderr)
        print(f"--- exit={exec_result.exit_code} in {exec_result.duration_ms}ms ---")
        exit_code = exec_result.exit_code

        await box.teardown()
        await store.set_run_status(rid, "completed" if exit_code == 0 else "failed")
        log.emit("run.finished", status="completed" if exit_code == 0 else "failed")
        print(f"\n[4/4] done. events: {log.path}")
        print(f"      total tokens: {llm.total_usage.total_tokens}")
    finally:
        await store.close()
    return exit_code


if __name__ == "__main__":
    goal_arg = " ".join(sys.argv[1:]) or "print the first 10 fibonacci numbers, one per line"
    raise SystemExit(asyncio.run(run_smoke(goal_arg)))
