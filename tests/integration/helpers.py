"""Shared harness for cross-stage integration tests (Â§15.3).

Principles (docs/INTEGRATION_SUITE_PLAN.md):
- production components ONLY (orchestrator, scheduler, governors, stores);
- scripted LLMs at the single model boundary - route/model-keyed so the
  SAME fake serves orchestrator roles AND champion/challenger arms;
- deterministic clocks; local sandbox; file-backed journals.
"""

from __future__ import annotations

import asyncio
import json
import uuid
from pathlib import Path
from typing import Any, ClassVar

from tests.fakes import FakeStore

from sia.config import SandboxConfig, Settings
from sia.core.broker import EventBroker

# -- settings / world ------------------------------------------------------------------


def make_settings(tmp_path: Path) -> Settings:
    s = Settings()
    s.sandbox = SandboxConfig(mode="local")
    s.run_root = tmp_path / "runs"
    s.skills_dir = tmp_path / "skills"
    return s


def new_run_id() -> str:
    from datetime import UTC, datetime

    return f"{datetime.now(UTC):%Y%m%d-%H%M%S}-{uuid.uuid4().hex[:6]}"


def read_journal(settings: Settings, run_id: str) -> list[dict]:
    from sia.core.events import EventLog

    return [dict(e) for e in
            EventLog(Path(settings.run_root) / run_id / "events.jsonl").read_all()]


class ScriptedSupportLLM:
    """Per-ticket scripted action loops for SupportRunner (S5). Captures
    which ticket each prompt served for isolation assertions."""

    def __init__(self, script_per_ticket: dict[str, list[dict]],
                 resolutions: dict[str, dict]) -> None:
        self.script = {k: list(v) for k, v in script_per_ticket.items()}
        self.resolutions = resolutions
        self.histories: dict[str, int] = {}

    async def complete_structured(self, schema, messages, **kw):
        joined = "\n".join(getattr(m, "content", str(m)) for m in messages)
        tid = next((t for t in self.script if f"'{t}'" in joined), "unknown")
        self.histories[tid] = self.histories.get(tid, 0) + 1
        if schema.__name__ == "AgentAction":
            steps = self.script[tid]
            if not steps:
                raise AssertionError(f"script exhausted for {tid}")
            return schema.model_validate(steps.pop(0))
        from sia.plugins.support import TicketResolution

        return TicketResolution.model_validate(self.resolutions[tid])


class ArmCoderLLM:
    """Champion/challenger arm brain for frozen-suite cases. The CHALLENGER
    carries a playbook whose 'verify exact output' habit wins the strict
    held-out case; the champion guesses plausible-but-wrong. Checks still
    execute for REAL in the local sandbox."""

    PLAYBOOK_MARKER = "VERIFY-EXACT-OUTPUT"

    def __init__(self, *, has_playbook: bool) -> None:
        self.has_playbook = has_playbook

    async def complete(self, messages, **kw):
        class _R:
            content = "pong"
        return _R()

    async def complete_structured(self, schema, messages, **kw):
        joined = "\n".join(getattr(m, "content", str(m)) for m in messages)
        answered = any(
            getattr(m, "role", "") == "user"
            and getattr(m, "content", "").startswith("Tool result")
            for m in messages)

        def act(path: str, content: str, thought: str):
            return schema.model_validate({
                "thought": thought,
                "tool": {"name": "write_file",
                         "args": {"path": path, "content": content}}})

        def done(summary: str):
            return schema.model_validate({
                "thought": f"{summary} - verified", "done": True,
                "summary": summary})

        if answered:
            return done("wrote solution")
        if "hc-01" in joined or "HELLO-FROM-GREET" in joined:
            content = ("print('HELLO-FROM-GREET')"
                       if self.has_playbook else "print('BASE-GUESS')")
            return act("hello.py", content, "greeting")
        if "hc-02" in joined or "math_ops" in joined:
            return act("math_ops.py",
                       "def add(a, b):\n    return a + b\n", "math")
        if "rg-01" in joined or ("regression" in joined and "hello" in joined):
            return act("hello.py", "print('anything')\n", "greeting")
        if "ir-01" in joined or "NOTICE.txt" in joined:
            return act("NOTICE.txt", "SHIPPED\n", "notice")
        return act("main.py", "print('placeholder')\n", "generic")


class RecoveryStore(FakeStore):
    """FakeStore + the read-side method gate recovery needs."""

    async def get_run(self, run_id: str) -> dict | None:
        return self.runs.get(run_id)


# -- the one scripted brain -------------------------------------------------------------


class ScriptedLLM:
    """Model-boundary stand-in keyed by persona OR prompt marker.

    Keys that name a worker persona ("coder", "tester", "debugger",
    "verifier") match that persona's SYSTEM prompt - unambiguous even when
    every prompt repeats the same subtask text. Any other key matches as a
    plain substring of the joined messages (first match wins). Each match
    pops one structured response in order.
    """

    ROLE_MARKERS: ClassVar[dict[str, str]] = {
        "coder": "You are Coder",
        "tester": "You are Tester",
        "debugger": "You are Debugger",
        "verifier": "You are Verifier",
        "researcher": "You are Researcher",
    }

    def __init__(self, scripts: dict[str, list[dict]] | None = None) -> None:
        self.scripts: dict[str, list[dict]] = {
            k: list(v) for k, v in (scripts or {}).items()}
        self.calls: list[tuple[str, str]] = []
        self.plain_calls = 0

    def add(self, marker: str, steps: list[dict]) -> None:
        self.scripts[marker] = list(steps)

    async def complete(self, messages, **kw):  # serving-compat probe
        self.plain_calls += 1

        class _R:
            content = "pong"
        return _R()

    async def complete_structured(self, schema, messages, **kw):
        joined = "\n".join(
            getattr(m, "content", str(m)) for m in messages)
        self.calls.append((schema.__name__, joined[:60]))
        for role, phrase in self.ROLE_MARKERS.items():
            if phrase in joined:
                steps = self.scripts.get(role)
                if steps:
                    return schema.model_validate(steps.pop(0))
                break   # known persona without a script -> fall through
        for marker, steps in self.scripts.items():
            if marker in self.ROLE_MARKERS:
                continue
            if marker in joined and steps:
                return schema.model_validate(steps.pop(0))
        raise AssertionError(
            f"ScriptedLLM exhausted: no script matched for {schema.__name__}; "
            f"prompt head: {joined[:160]!r}")


# -- orchestrator driver ------------------------------------------------------------------


async def drive_run(
    tmp_path: Path,
    llm: Any,
    goal: str,
    decisions: list[tuple[str, str]],
    *,
    repo_path: str | None = None,
    workflow: Any | None = None,
    team: Any | None = None,
    settings: Settings | None = None,
    store: Any | None = None,
) -> tuple[Any, list[dict], str, Settings]:
    """Execute a REAL orchestrator run, resolving human gates in order.
    Returns (orchestrator, journal_events, run_id, settings)."""
    settings = settings or make_settings(tmp_path)
    store = store or FakeStore()
    broker = EventBroker()
    from sia.core.orchestrator import Orchestrator

    orch = Orchestrator(settings, store, broker, llm=llm)
    run_id = new_run_id()
    task = asyncio.create_task(orch.execute(
        run_id, goal, repo_path=repo_path, workflow=workflow, team=team))
    try:
        for action, feedback in decisions:
            while not task.done() and \
                    run_id not in orch.runs_awaiting_approval:
                await asyncio.sleep(0.01)
            if not task.done():
                assert orch.decide(run_id, action, feedback), \
                    f"decision {action} not accepted"
        await asyncio.wait_for(task, timeout=60)
    finally:
        if not task.done():
            task.cancel()
    events = read_journal(settings, run_id)
    return orch, events, run_id, settings


def event_types(events: list[dict]) -> list[str]:
    return [e["type"] for e in events]


def write_frozen_suite(tmp_path: Path) -> tuple[Path, list[dict]]:
    """A small frozen suite whose checks execute FOR REAL in the local
    sandbox. hc-01 is strict-exact-output (the 'verify-first habit' wins
    it); hc-02 is easy; rg-01 regression; ir-01 unrelated."""
    suite = {"suite_id": "integration-micro", "version": 1, "cases": [
        {"case_id": "hc-01-greet", "split": "held_out", "role": "coder",
         "task": "CASE hc-01: create hello.py printing exactly HELLO-FROM-GREET",
         "setup_files": {}, "check_commands": ["python check_hc.py"]},
        {"case_id": "hc-02-math", "split": "held_out", "role": "coder",
         "task": "CASE hc-02: create math_ops.py defining add(a,b) returning the sum",
         "setup_files": {}, "check_commands": ["python check_hc02.py"]},
        {"case_id": "rg-01-exists", "split": "regression", "role": "coder",
         "task": "CASE rg-01: create hello.py printing anything at all",
         "setup_files": {}, "check_commands": ["python check_rg.py"]},
        {"case_id": "ir-01-note", "split": "irrelevant", "role": "coder",
         "task": "CASE ir-01: create NOTICE.txt whose first line is SHIPPED",
         "setup_files": {}, "check_commands": ["python check_ir.py"]},
    ]}
    suite["cases"][0]["setup_files"]["check_hc.py"] = (
        "import pathlib,subprocess,sys\n"
        "p=pathlib.Path('hello.py')\n"
        "if not p.exists(): sys.exit(3)\n"
        "r=subprocess.run([sys.executable,str(p)],capture_output=True,text=True)\n"
        "sys.exit(0 if r.stdout.strip()=='HELLO-FROM-GREET' else 1)\n")
    suite["cases"][1]["setup_files"]["check_hc02.py"] = (
        "import sys\n"
        "try:\n    from math_ops import add\nexcept Exception:\n    sys.exit(2)\n"
        "sys.exit(0 if add(2,3)==5 else 1)\n")
    suite["cases"][2]["setup_files"]["check_rg.py"] = (
        "import pathlib,sys\nsys.exit(0 if pathlib.Path('hello.py').exists() else 1)\n")
    suite["cases"][3]["setup_files"]["check_ir.py"] = (
        "import pathlib,sys\n"
        "p=pathlib.Path('NOTICE.txt')\n"
        "sys.exit(0 if p.exists() and p.read_text().splitlines()[:1]==['SHIPPED'] else 1)\n")
    path = tmp_path / "frozen-suite.json"
    path.write_text(json.dumps(suite), encoding="utf-8")
    return path, suite["cases"]


# -- registry isolation -----------------------------------------------------------------


def isolate_models_registry(tmp_path: Path, monkeypatch) -> Path:
    """Point config/models registries at a temp dir for one test."""
    from sia.core.tuning import registries as reg

    root = tmp_path / "models"
    monkeypatch.setattr(reg, "MODELS_DIR", root)
    return root


def isolate_autonomy_registry(tmp_path: Path, monkeypatch) -> Path:
    from sia.core.autonomy import programs as prog

    root = tmp_path / "autonomy"
    monkeypatch.setattr(prog, "AUTONOMY_DIR", root)
    return root
