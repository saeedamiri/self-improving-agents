"""Behavioral tests for verifier-gap implementations (Stages 1-2)."""

import uuid

from sia.core.context import compile_context
from sia.core.events import EventLog
from sia.core.sessions_db import DbSessionManager
from sia.schemas import ChatMessage
from sia.tools import ToolExecutor

# -- WS1 envelope identity / redaction class -----------------------------------

def test_envelope_carries_identity_and_redaction(tmp_path):
    log = EventLog(tmp_path / "r" / "events.jsonl")
    event = log.emit(
        "test.started",
        actor="tester",
        work_order_id="s2",
        attempt_id=3,
        policy_bundle="manifest-sha-abc",
        redaction_class="internal",
    )
    assert event["work_order_id"] == "s2"
    assert event["attempt_id"] == 3
    assert event["policy_bundle"] == "manifest-sha-abc"
    assert event["redaction_class"] == "internal"


def test_default_redaction_class_is_public():
    log = EventLog(__import__("pathlib").Path("unused") / "x.jsonl") if False else None
    # construct without touching disk is not supported; use tmp via emit-free check
    import tempfile

    with tempfile.TemporaryDirectory() as d:
        log = EventLog(f"{d}/r/events.jsonl")
        e = log.emit("ping")
        assert e["redaction_class"] == "public"


# -- Stage 2: bounded recovery packet --------------------------------------------

def test_recovery_packet_is_bounded_and_summarizes(tmp_path):
    from tests.fakes import FakeStore

    mgr = DbSessionManager(FakeStore(), run_id="r")
    history = mgr.get("coder", "s1", seed=[
        ChatMessage(role="system", content="system prompt"),
    ])
    for i in range(40):
        history.append(ChatMessage(
            role="assistant",
            content=f'{{"thought": "approach {i}", "tool": {{"name": "run_cmd", "args": {{}}}}}}',
        ))
        history.append(ChatMessage(role="user", content=f"Tool result:\nexit=0 output-{i}"))

    packet = mgr.build_recovery_packet("coder", "s1", max_chars=2000)
    assert packet["truncated"] is True          # full history NOT included
    assert packet["source_messages"] > 8        # there was a lot to summarize
    assert len(packet["packet"]) <= 2100        # bounded
    assert "WORK ORDER" in packet["packet"]
    assert "ATTEMPTED APPROACHES" in packet["packet"]


async def test_preload_as_recovery_packet_collapses_history(tmp_path):
    from tests.fakes import FakeStore

    class SessionBackedFakeStore(FakeStore):
        def __init__(self):
            super().__init__()
            self.rows: list[tuple[str, str]] = []

        async def load_session(self, **kwargs):
            return list(self.rows)

        async def append_session_messages(self, *, messages, **kwargs):
            self.rows.extend(messages)

    store = SessionBackedFakeStore()
    mgr = DbSessionManager(store, run_id="r")
    hist = mgr.get("coder", "s1")
    for i in range(30):
        hist.append(ChatMessage(role="assistant", content=f'step {i}'))
    await mgr.flush()
    assert len(store.rows) == 30

    # replacement worker preloads as a packet -> tiny bounded history
    fresh = DbSessionManager(store, run_id="r")
    recovered = await fresh.preload_as_recovery_packet(
        "coder", "s1",
        system_seed=ChatMessage(role="system", content="sys"),
        task_seed=ChatMessage(role="user", content="task"),
    )
    assert len(recovered) <= 4  # sys + recovery packet + task (+ nothing else)
    joined = "\n".join(m.content for m in recovered)
    assert "RECOVERY PACKET" in joined


# -- Stage 2: idempotent tool invocations ------------------------------------------

class _MemInvocations:
    def __init__(self):
        self.rows: dict[str, dict] = {}

    async def find_invocation_by_request(self, *, run_id: str, request_id: str, **kw):
        return self.rows.get(request_id)

    async def record_invocation(self, *, run_id: str, request_id: str, tool: str,
                                 ok: bool, stdout: str = "", exit_code=None,
                                 duration_ms: int = 0, timed_out: bool = False,
                                 stderr: str = "", args_json: str = "{}", **kw):
        self.rows[request_id] = {
            "tool": tool, "ok": ok, "stdout": stdout, "stderr": stderr,
            "exit_code": exit_code, "duration_ms": duration_ms,
            "timed_out": timed_out,
        }


class CountingExecutor(ToolExecutor):
    def __init__(self, *a, **k):
        super().__init__(*a, **k)
        self.executions = 0

    async def _tool_write_file(self, path: str, content: str):
        self.executions += 1  # counts REAL side effects
        return await super()._tool_write_file(path, content)


async def test_same_request_id_replays_recorded_result_without_side_effect(tmp_path):

    box = __import__("sia.sandbox.local", fromlist=["LocalSandbox"]).LocalSandbox(tmp_path)
    await box.setup()
    invocations = _MemInvocations()
    tools = CountingExecutor(box, invocation_store=invocations, run_id="run-x")

    rid = uuid.uuid4().hex
    first = await tools.execute("write_file",
                                {"path": "out.txt", "content": "v1"},
                                request_id=rid)
    assert first.ok and tools.executions == 1

    second = await tools.execute("write_file",
                                 {"path": "out.txt", "content": "v1"},
                                 request_id=rid)
    assert tools.executions == 1, "same request_id must replay, not re-execute"
    assert second.request_id == rid
    assert second.ok


async def test_different_request_ids_execute_normally(tmp_path):

    box = __import__("sia.sandbox.local", fromlist=["LocalSandbox"]).LocalSandbox(tmp_path)
    await box.setup()
    invocations = _MemInvocations()
    tools = CountingExecutor(box, invocation_store=invocations, run_id="run-y")

    await tools.execute("write_file", {"path": "a.txt", "content": "1"}, request_id=uuid.uuid4().hex)
    await tools.execute("write_file", {"path": "b.txt", "content": "2"}, request_id=uuid.uuid4().hex)
    assert tools.executions == 2


# -- protected evaluator paths -------------------------------------------------------

async def test_protected_path_write_denied_but_read_allowed(tmp_path):
    from sia.sandbox.local import LocalSandbox

    box = LocalSandbox(tmp_path)
    await box.setup()
    box.write_file("test_stats.py", "original protected content")
    tools = ToolExecutor(box, protected_paths=["test_stats.py"])

    denied = await tools.execute("write_file",
                                 {"path": "test_stats.py", "content": "hacked"})
    assert denied.ok is False
    assert denied.denial and "protected" in denied.denial
    assert box.read_file("test_stats.py") == "original protected content"

    allowed_read = await tools.execute("read_file", {"path": "test_stats.py"})
    assert allowed_read.ok


# -- bounded context compiler ---------------------------------------------------------

def test_compile_context_respects_budget_and_priority():
    big_goal = "g" * 5000
    compiled = compile_context(
        goal=big_goal,
        work_order_title="t",
        acceptance_criteria=["c1"],
        repo_files=[f"f{i}.py" for i in range(100)],
        approved_skills="SKILLS" * 3000,
        recent_evidence="EVIDENCE",
        human_requests="MAKE IT BLUE",
        budget_chars=3000,
    )
    assert compiled.chars_used <= 3100  # hard cap (small tolerance)
    # priority-0 sections survive even under pressure
    text = compiled.text
    assert "MAKE IT BLUE" in text      # human intent never dropped


def test_compile_context_deterministic():
    kwargs: dict = {"goal": "g", "work_order_title": "t", "repo_files": ["a.py"],
                    "approved_skills": "S", "recent_evidence": "E", "budget_chars": 5000}
    a = compile_context(**kwargs).text
    b = compile_context(**kwargs).text
    assert a == b
