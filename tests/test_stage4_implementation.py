"""Stage 4 implementation tests (builder suite).

Complements the verifier's spec-gap probes with behavioral coverage for the
capabilities that landed: human-gate decisions, bounded failure loops,
per-node budgets, lane serialization, graph validation extras, the git
integration services, and orchestrator runs actually flowing through the
generic DAG scheduler (PHASE_2_PLAN.md §9).
"""

from __future__ import annotations

import asyncio
import sys
import uuid
from datetime import UTC, datetime
from pathlib import Path

import pytest

from sia.core.scheduler import DAGScheduler, NodeResult, WorkflowLimitExceeded
from sia.schemas.workflow import (
    ConcurrencyConfig,
    WorkflowEdge,
    WorkflowNode,
    WorkflowSpec,
)


def _spec(nodes: list[WorkflowNode], **kw) -> WorkflowSpec:
    return WorkflowSpec(workflow_id="wf-impl", nodes=nodes, **kw)


def _node(nid: str, **over) -> WorkflowNode:
    base: dict = {"id": nid, "title": nid}
    base.update(over)
    return WorkflowNode(**base)


async def _run(spec: WorkflowSpec, executor=None, **sched_kw):
    async def _emit(t, **p):
        return None

    async def _exec(node):
        await asyncio.sleep(0.01)
        return f"done:{node.id}"

    sched = DAGScheduler(
        spec, node_executor=executor or _exec, emit=_emit, **sched_kw
    )
    return await asyncio.wait_for(sched.run(), timeout=10), sched


# -- human gates ---------------------------------------------------------------------


async def test_approved_gate_lets_dependents_run():
    calls: list[str] = []

    async def exec_rec(node):
        calls.append(node.id)
        return f"done:{node.id}"

    spec = _spec(
        [_node("work"), _node("gate", type="human_gate", depends_on=["work"]),
         _node("after", depends_on=["gate"])]
    )

    async def drive():
        async def _emit(t, **p):
            return None

        sched = DAGScheduler(spec, node_executor=exec_rec, emit=_emit)
        runner = asyncio.create_task(sched.run())
        await asyncio.sleep(0.08)
        assert "gate" not in calls, "gate executed instead of parking"
        assert sched.resolve_gate("not-a-gate") is False
        assert sched.resolve_gate("gate", approved=True, feedback="ship it") is True
        return await asyncio.wait_for(runner, timeout=5)

    results = await asyncio.wait_for(drive(), timeout=10)
    assert results["gate"].status == "completed"
    assert results["gate"].outputs["decision"]["approved"] is True
    assert results["after"].status == "completed"


async def test_rejected_gate_contains_downstream_nodes():
    calls: list[str] = []

    async def exec_rec(node):
        calls.append(node.id)
        return f"done:{node.id}"

    spec = _spec(
        [_node("work"), _node("gate", type="human_gate", depends_on=["work"]),
         _node("after", depends_on=["gate"])]
    )

    async def drive():
        async def _emit(t, **p):
            return None

        sched = DAGScheduler(spec, node_executor=exec_rec, emit=_emit)
        runner = asyncio.create_task(sched.run())
        await asyncio.sleep(0.08)
        sched.resolve_gate("gate", approved=False, feedback="redo it")
        return await asyncio.wait_for(runner, timeout=5)

    results = await asyncio.wait_for(drive(), timeout=10)
    assert results["gate"].status == "skipped"
    assert results["after"].status == "skipped"  # containment behind a rejected gate


# -- bounded failure loops + budgets ---------------------------------------------------


async def test_retry_budget_reruns_failed_node_then_fails_typed():
    attempts: list[int] = []

    async def flaky(node):
        attempts.append(len(attempts))
        raise RuntimeError(f"attempt {len(attempts)} exploded")

    spec = _spec([_node("n", retry_budget=2)])
    events: list[dict] = []

    async def emit(t, **kw):
        events.append({"type": t, **kw})

    async def _emit_exec(node):
        return await flaky(node)

    sched = DAGScheduler(spec, node_executor=_emit_exec, emit=emit)
    results = await asyncio.wait_for(sched.run(), timeout=10)
    assert len(attempts) == 3, f"expected 1 initial + 2 retries, saw {len(attempts)}"
    assert results["n"].status == "failed"
    retries = [e for e in events if e["type"] == "workflow.node_retry"]
    assert len(retries) == 2


async def test_budget_override_timeout_seconds_is_enforced():
    async def slow(node):
        await asyncio.sleep(0.5)

    spec = _spec(
        [_node("bounded", budget_overrides={"timeout_seconds": 0.05}),
         _node("unbounded")]
    )
    spec.concurrency.node_timeout_seconds = 30

    async def emit(t, **kw):
        return None

    sched = DAGScheduler(spec, node_executor=slow, emit=emit)
    results = await asyncio.wait_for(sched.run(), timeout=10)
    assert results["bounded"].status == "failed"
    assert results["bounded"].timed_out is True
    # The sibling without an override still runs under the spec-level limit.
    assert results["unbounded"].status == "completed"


# -- lanes ------------------------------------------------------------------------------


async def test_same_lane_nodes_serialize_across_lanes_parallel():
    inflight: set[str] = set()
    max_seen_per_lane = {"l1": 0, "l2": 0}

    async def exec_rec(node):
        key = node.lane_id
        inflight.add(key)
        max_seen_per_lane[key] = max(max_seen_per_lane[key], len(inflight))
        await asyncio.sleep(0.03)
        inflight.discard(key)
        return f"done:{node.id}"

    spec = _spec(
        [
            _node("a1", lane_id="l1"),
            _node("a2", lane_id="l1"),
            _node("b1", lane_id="l2"),
            _node("b2", lane_id="l2"),
        ],
        concurrency={"max_parallel_agents": 4},
    )
    results = (await asyncio.wait_for(_run(spec, executor=exec_rec), timeout=10))[0]
    assert all(r.status == "completed" for r in results.values())
    assert max(max_seen_per_lane.values()) == 1, (
        "two nodes of the same lane ran concurrently"
    )


# -- validation extras ---------------------------------------------------------------


def test_schema_rejects_over_cap_and_bad_edges_at_construction():
    nodes = [_node(f"n{i}") for i in range(4)]
    with pytest.raises(ValueError, match="max_total_nodes"):
        WorkflowSpec(
            workflow_id="wf-cap",
            nodes=nodes,
            concurrency=ConcurrencyConfig(max_total_nodes=3),
        )
    with pytest.raises(ValueError, match="unknown"):
        _spec(
            [_node("a"), _node("b")],
            edges=[WorkflowEdge(from_node="a", to_node="ghost")],
        )


def test_ntype_and_deps_aliases_populate_canonical_fields():
    node = WorkflowNode(id="x", ntype="fan_in", deps=["a"])
    assert node.type == "fan_in"
    assert node.depends_on == ["a"]


async def test_precomputed_seeding_skips_finished_nodes():
    executed: list[str] = []

    async def exec_rec(node):
        executed.append(node.id)
        return f"done:{node.id}"

    spec = _spec([_node("done-already"), _node("next", depends_on=["done-already"])])
    async def _emit(t, **p):
        return None

    sched = DAGScheduler(
        spec,
        node_executor=exec_rec,
        emit=_emit,
        precomputed={"done-already": NodeResult(node_id="done-already",
                                                status="completed")},
    )
    results = await asyncio.wait_for(sched.run(), timeout=5)
    assert executed == ["next"]
    assert results["done-already"].status == "completed"
    assert results["next"].status == "completed"


async def test_run_raises_limit_exceeded_when_cap_tightened_after_construction():
    spec = _spec([_node("a"), _node("b")])
    spec.concurrency.max_total_nodes = 1
    with pytest.raises(WorkflowLimitExceeded):
        await _run(spec)


# -- git integration services (EG6 backing) --------------------------------------------


def _git(repo, *args):
    import subprocess

    return subprocess.run(
        ["git", *args], cwd=repo, capture_output=True, text=True, check=False
    )


def _init_repo(tmp_path):
    repo = tmp_path / "integrate"
    repo.mkdir()
    assert _git(repo, "init", "-q").returncode == 0
    _git(repo, "config", "user.name", "sia-test")
    _git(repo, "config", "user.email", "sia@test.local")
    (repo / "shared.txt").write_text("line=base\n", encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "base")
    return repo


def _lane_branch(repo, default_branch, name, content):
    _git(repo, "checkout", "-q", default_branch)
    _git(repo, "checkout", "-q", "-b", name)
    (repo / "shared.txt").write_text(content, encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", name)


def test_plan_merge_order_is_deterministic_and_deduplicated():
    from sia.core.git_services import plan_merge_order

    assert plan_merge_order(["b", "a", "b", "", "a"]) == ["a", "b"]
    assert plan_merge_order([]) == []


def test_git_service_records_conflicts_and_aborts_cleanly(tmp_path):
    from sia.core.git_services import GitIntegrationService

    repo = _init_repo(tmp_path)
    default_branch = _git(repo, "rev-parse", "--abbrev-ref", "HEAD").stdout.strip()
    _lane_branch(repo, default_branch, "lane-a", "line=a\n")
    _lane_branch(repo, default_branch, "lane-b", "line=b\n")

    svc = GitIntegrationService(repo)
    outcomes = svc.integrate_branches(["lane-b", "lane-a"], into=default_branch)
    assert [o.source_ref for o in outcomes] == ["lane-a", "lane-b"]
    assert outcomes[0].ok is True
    assert outcomes[1].ok is False
    assert outcomes[1].conflict_paths == ["shared.txt"]

    # Abort-on-conflict leaves the worktree clean on the default branch.
    assert _git(repo, "status", "--porcelain").stdout.strip() == ""
    assert _git(repo, "rev-parse", "--abbrev-ref", "HEAD").stdout.strip() == default_branch


def test_whole_product_check_reports_exit_state(tmp_path):
    from sia.core.git_services import GitIntegrationService

    repo = _init_repo(tmp_path)
    svc = GitIntegrationService(repo)

    def _py(code):
        # Cross-platform exit-code probe (no Windows 'cmd' dependency).
        return ["python", "-c", f"import sys; sys.exit({code})"]

    ok = svc.whole_product_check(_py(0), timeout=30)
    bad = svc.whole_product_check(_py(3), timeout=30)
    assert ok.ok is True
    assert bad.ok is False and bad.exit_code == 3


def test_commit_all_is_idempotent_on_clean_worktree(tmp_path):
    from sia.core.git_services import GitIntegrationService

    repo = _init_repo(tmp_path)
    svc = GitIntegrationService(repo)
    head_before = _git(repo, "rev-parse", "HEAD").stdout.strip()
    assert svc.commit_all("nothing to do") is None  # clean tree -> no empty commit
    assert _git(repo, "rev-parse", "HEAD").stdout.strip() == head_before

    (repo / "new.txt").write_text("content\n", encoding="utf-8")
    commit = svc.commit_all("consolidate")
    assert commit and len(commit) >= 7
    # Second pass over unchanged territory is free.
    assert svc.commit_all("again") is None


def test_workflow_file_sanitizes_traversal_attempts(tmp_path, monkeypatch):
    from sia.core import workflows

    monkeypatch.setattr(workflows, "_WORKFLOWS_DIR", tmp_path / "workflows")
    p = workflows.workflow_file("../../etc/passwd")
    assert ".." not in p.name
    assert ".." not in str(p.parent)


# -- orchestrator flows real runs through the scheduler ---------------------------------


async def test_orchestrator_multi_subtask_plan_runs_through_dag_scheduler(tmp_path):
    from tests.fakes import FakeLLM, FakeStore

    from sia.config import SandboxConfig, Settings
    from sia.core.broker import EventBroker
    from sia.core.orchestrator import Orchestrator

    plan = {
        "task_id": "t-dag",
        "goal": "two-step app",
        "subtasks": [
            {
                "id": "s1",
                "title": "first module",
                "acceptance_criteria": ["hello.py exists"],
                "depends_on": [],
            },
            {
                "id": "s2",
                "title": "second module",
                "acceptance_criteria": ["goodbye.py exists"],
                "depends_on": ["s1"],
            },
        ],
    }
    tester_ok = [{"thought": "check", "done": True}, {"passed": True, "summary": "ok"}]
    verifier_ok = [{"thought": "verify", "done": True}, {"passed": True, "failures": []}]
    llm_responses = [plan]
    for path in ("hello.py", "goodbye.py"):
        step = [
            {"thought": "create", "tool": {"name": "write_file",
             "args": {"path": path, "content": "print('x')"}}},
            {"thought": "done", "done": True, "summary": "written"},
        ]
        llm_responses += step + tester_ok + verifier_ok
    llm = FakeLLM(llm_responses)

    settings = Settings()

    # WP-20: ingestion is deny-by-default; declare what this test may read.

    settings.ingest.allowed_roots = [tmp_path]
    settings.sandbox = SandboxConfig(mode="local")
    settings.run_root = tmp_path / "runs"
    settings.skills_dir = tmp_path / "skills"

    store = FakeStore()
    orch = Orchestrator(settings, store, EventBroker(), llm=llm)
    run_id = f"{datetime.now(UTC):%Y%m%d-%H%M%S}-{uuid.uuid4().hex[:6]}"
    queue = orch._broker.subscribe(run_id)
    task = asyncio.create_task(orch.execute(run_id, "two-step app"))
    try:
        while not task.done() and run_id not in orch.runs_awaiting_approval:
            await asyncio.sleep(0.01)
        assert orch.decide(run_id, "approve")
        await asyncio.wait_for(task, timeout=30)
    finally:
        if not task.done():
            task.cancel()

    events = []
    while not queue.empty():
        events.append(queue.get_nowait())
    types = [e["type"] for e in events]
    assert store.runs[run_id]["status"] == "completed"
    # Generic-scheduler lifecycle events are present alongside the classic ones.
    assert types.count("workflow.node_started") == 2
    assert types.count("workflow.node_finished") == 2
    assert types.count("subtask.completed") == 2
    hello = tmp_path / "runs" / run_id / "workspace" / "hello.py"
    goodbye = tmp_path / "runs" / run_id / "workspace" / "goodbye.py"
    assert hello.exists() and goodbye.exists()


# -- workflow registry + workflow-driven runs (Stage 4 API surface backing) --------------


def _spec_dict() -> dict:
    return {
        "workflow_id": "wf-api",
        "name": "api spec",
        "nodes": [
            {"id": "a", "type": "agent", "persona": "coder", "title": "build a"},
            {"id": "b", "type": "agent", "persona": "coder", "title": "build b",
             "depends_on": ["a"]},
        ],
    }


def test_workflow_registry_round_trip_and_approval_gate(tmp_path, monkeypatch):
    from sia.core import workflows
    from sia.schemas.workflow import WorkflowSpec

    monkeypatch.setattr(workflows, "_WORKFLOWS_DIR", tmp_path / "workflows")
    spec = WorkflowSpec.model_validate(_spec_dict())

    saved = workflows.save_workflow("my-flow", spec)
    assert saved.exists()
    # Unapproved workflows stay out of real runs.
    with pytest.raises(ValueError, match="not approved"):
        workflows.load_workflow("my-flow")
    loaded = workflows.load_workflow("my-flow", allow_unapproved=True)
    assert loaded.workflow_id == "wf-api"
    assert [n.id for n in loaded.nodes] == ["a", "b"]

    assert workflows.set_approved("my-flow", True) is True
    assert workflows.load_workflow("my-flow").workflow_id == "wf-api"

    listed = workflows.list_workflows()
    entry = next(w for w in listed if w["name"] == "my-flow")
    assert entry["approved"] is True and entry["nodes"][0]["id"] == "a"


def test_validation_problems_reports_without_raising():
    from sia.core.workflows import validation_problems

    assert validation_problems(_spec_dict()) == []
    problems = validation_problems({"workflow_id": "wf-bad", "nodes": []})
    assert any("no nodes" in p for p in problems)


async def test_orchestrator_runs_inline_workflow_without_planner(tmp_path):
    """A saved/inline WorkflowSpec replaces the planner entirely: the FakeLLM
    must never see a planning call, and every node flows through the generic
    scheduler."""
    from tests.fakes import FakeLLM, FakeStore

    from sia.config import SandboxConfig, Settings
    from sia.core.broker import EventBroker
    from sia.core.orchestrator import Orchestrator
    from sia.schemas.workflow import WorkflowSpec

    tester_ok = [{"thought": "check", "done": True}, {"passed": True, "summary": "ok"}]
    verifier_ok = [{"thought": "verify", "done": True}, {"passed": True, "failures": []}]
    llm_responses: list = []
    for path in ("hello.py",):
        llm_responses += [
            {"thought": "create", "tool": {"name": "write_file",
             "args": {"path": path, "content": "print('hi')"}}},
            {"thought": "done", "done": True, "summary": "written"},
        ] + tester_ok + verifier_ok
    # NOTE: no plan response - a planner LLM call would exhaust the script.
    llm = FakeLLM(llm_responses)

    settings = Settings()

    # WP-20: ingestion is deny-by-default; declare what this test may read.

    settings.ingest.allowed_roots = [tmp_path]
    settings.sandbox = SandboxConfig(mode="local")
    settings.run_root = tmp_path / "runs"
    settings.skills_dir = tmp_path / "skills"

    store = FakeStore()
    orch = Orchestrator(settings, store, EventBroker(), llm=llm)
    run_id = f"{datetime.now(UTC):%Y%m%d-%H%M%S}-{uuid.uuid4().hex[:6]}"
    queue = orch._broker.subscribe(run_id)
    wf = WorkflowSpec.model_validate({
        "workflow_id": "wf-run",
        "name": "single builder",
        "nodes": [
            {"id": "w1", "type": "agent", "persona": "coder",
             "title": "write greeting", "acceptance_criteria": ["hello.py exists"]},
            {"id": "merge", "type": "integration", "depends_on": ["w1"]},
        ],
    })
    task = asyncio.create_task(orch.execute(run_id, "greeting app", workflow=wf))
    try:
        while not task.done() and run_id not in orch.runs_awaiting_approval:
            await asyncio.sleep(0.01)
        assert orch.decide(run_id, "approve")
        await asyncio.wait_for(task, timeout=30)
    finally:
        if not task.done():
            task.cancel()

    events = []
    while not queue.empty():
        events.append(queue.get_nowait())
    types = [e["type"] for e in events]
    assert store.runs[run_id]["status"] == "completed"
    assert "workflow.loaded" in types
    assert types.count("subtask.completed") == 2  # agent node + integration merge
    assert (tmp_path / "runs" / run_id / "workspace" / "hello.py").exists()
    assert not any(t == "plan.created" for t in types), (
        "planner ran even though an explicit workflow was supplied"
    )


async def test_orchestrator_workflow_human_gate_parks_until_operator_resolves(tmp_path):
    from tests.fakes import FakeLLM, FakeStore

    from sia.config import SandboxConfig, Settings
    from sia.core.broker import EventBroker
    from sia.core.orchestrator import Orchestrator
    from sia.schemas.workflow import WorkflowSpec

    llm = FakeLLM([
        {"thought": "create", "tool": {"name": "write_file",
         "args": {"path": "hello.py", "content": "print('hi')"}}},
        {"thought": "done", "done": True, "summary": "written"},
        {"thought": "check", "done": True},
        {"passed": True, "summary": "ok"},
        {"thought": "verify", "done": True},
        {"passed": True, "failures": []},
        {"thought": "after-gate build", "tool": {"name": "write_file",
         "args": {"path": "after.txt", "content": "1"}}},
        {"thought": "done", "done": True, "summary": "post-gate work done"},
        {"thought": "check", "done": True},
        {"passed": True, "summary": "ok"},
        {"thought": "verify", "done": True},
        {"passed": True, "failures": []},
    ])

    settings = Settings()

    # WP-20: ingestion is deny-by-default; declare what this test may read.

    settings.ingest.allowed_roots = [tmp_path]
    settings.sandbox = SandboxConfig(mode="local")
    settings.run_root = tmp_path / "runs"
    settings.skills_dir = tmp_path / "skills"

    store = FakeStore()
    orch = Orchestrator(settings, store, EventBroker(), llm=llm)
    run_id = f"{datetime.now(UTC):%Y%m%d-%H%M%S}-{uuid.uuid4().hex[:6]}"
    queue = orch._broker.subscribe(run_id)
    wf = WorkflowSpec.model_validate({
        "workflow_id": "wf-gated",
        "name": "gated flow",
        "nodes": [
            {"id": "w1", "type": "agent", "persona": "coder", "title": "work"},
            {"id": "checkpoint", "type": "human_gate", "depends_on": ["w1"],
             "title": "operator checkpoint"},
            {"id": "w2", "type": "agent", "persona": "coder", "depends_on": ["checkpoint"],
             "title": "post-gate work"},
        ],
    })
    task = asyncio.create_task(orch.execute(run_id, "gated goal", workflow=wf))
    gate_resolved = False
    seen_types: list[str] = []
    try:
        while not task.done():
            await asyncio.sleep(0.01)
            while not queue.empty():
                seen_types.append(queue.get_nowait()["type"])
            if not gate_resolved and "workflow.gate_waiting" in seen_types:
                gate_resolved = True
                assert orch.decide_workflow_gate(run_id, "checkpoint",
                                                 approved=True, feedback="go on")
            if gate_resolved and run_id in orch.runs_awaiting_approval:
                orch.decide(run_id, "approve")
        await asyncio.wait_for(task, timeout=30)
    finally:
        if not task.done():
            task.cancel()

    assert gate_resolved, "workflow gate never parked"
    types = seen_types
    assert store.runs[run_id]["status"] == "completed"
    assert "workflow.gate_waiting" in types and "workflow.gate_resolved" in types
    after = tmp_path / "runs" / run_id / "workspace" / "after.txt"
    assert after.exists(), "post-gate node did not execute after approval"


# -- integration nodes use the deterministic git services in real runs -------------------


def _source_repo(tmp_path: Path):
    import subprocess

    src = tmp_path / "src"
    src.mkdir()

    def git(*args):
        return subprocess.run(
            ["git", *args], cwd=src, capture_output=True, text=True, check=False
        )

    assert git("init", "-q").returncode == 0
    git("config", "user.name", "sia-test")
    git("config", "user.email", "sia@test.local")
    (src / "app.py").write_text("print('app')\n", encoding="utf-8")
    git("add", "-A")
    git("commit", "-q", "-m", "base")
    return src


async def _drive_workflow_run(tmp_path, orch_args: dict, wf_dict: dict, responses: list):
    from tests.fakes import FakeLLM, FakeStore

    from sia.config import SandboxConfig, Settings
    from sia.core.broker import EventBroker
    from sia.core.orchestrator import Orchestrator
    from sia.schemas.workflow import WorkflowSpec

    settings = Settings()

    # WP-20: ingestion is deny-by-default; declare what this test may read.

    settings.ingest.allowed_roots = [tmp_path]
    settings.sandbox = SandboxConfig(mode="local")
    settings.run_root = tmp_path / "runs"
    settings.skills_dir = tmp_path / "skills"
    store = FakeStore()
    orch = Orchestrator(settings, store, EventBroker(), llm=FakeLLM(responses))
    run_id = f"{datetime.now(UTC):%Y%m%d-%H%M%S}-{uuid.uuid4().hex[:6]}"
    queue = orch._broker.subscribe(run_id)
    wf = WorkflowSpec.model_validate(wf_dict)
    task = asyncio.create_task(
        orch.execute(run_id, orch_args.get("goal", "goal"), workflow=wf,
                     repo_path=orch_args.get("repo_path"))
    )
    try:
        while not task.done() and run_id not in orch.runs_awaiting_approval:
            await asyncio.sleep(0.01)
        if not task.done():
            orch.decide(run_id, "approve")
        await asyncio.wait_for(task, timeout=30)
    finally:
        if not task.done():
            task.cancel()
    events = []
    while not queue.empty():
        events.append(queue.get_nowait())
    return store.runs[run_id]["status"], {e["type"]: e for e in reversed(events)}, events, tmp_path / "runs" / run_id / "workspace"


async def test_integration_node_snapshots_git_and_runs_whole_product_check(tmp_path):
    import sys

    src = _source_repo(tmp_path)
    responses = [
        # w1: coder builds a self-verifying artifact, tester+verifier accept
        {"thought": "create", "tool": {"name": "write_file",
         "args": {"path": "verify.py", "content": "print('ok')"}}},
        {"thought": "done", "done": True, "summary": "artifact written"},
        {"thought": "check", "tool": {"name": "run_cmd",
         "args": {"cmd": f'"{sys.executable}" verify.py'}}},
        {"thought": "fine", "done": True},
        {"passed": True, "summary": "ok"},
        {"thought": "verify", "done": True},
        {"passed": True, "failures": []},
    ]
    wf = {
        "workflow_id": "wf-int",
        "name": "integration flow",
        "nodes": [
            {"id": "w1", "type": "agent", "persona": "coder", "title": "build"},
            {"id": "integ", "type": "integration", "depends_on": ["w1"],
             "check_command": [sys.executable, "verify.py"]},
        ],
    }
    status, by_type, _events, ws = await _drive_workflow_run(tmp_path, {"repo_path": str(src)}, wf, responses)

    assert status == "completed"
    check_evt = next(e for t, e in by_type.items() if t == "workflow.integration_check")
    assert check_evt["passed"] is True and check_evt["exit_code"] == 0
    # Deterministic consolidation actually happened in the workspace repo:
    log = subprocess_run_git(ws, ["log", "--oneline"])
    assert any("consolidate upstream outputs" in ln for ln in log), log


def subprocess_run_git(cwd, args):
    import subprocess

    out = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, check=False)
    return out.stdout.splitlines()


async def test_failing_whole_product_check_fails_node_and_contains_dependents(tmp_path):
    src = _source_repo(tmp_path)
    responses = [
        # w1 completes normally, leaving a probe that exits 3...
        {"thought": "create", "tool": {"name": "write_file",
         "args": {"path": "fail_probe.py", "content": "import sys; sys.exit(3)"}}},
        {"thought": "done", "done": True, "summary": "written"},
        {"thought": "check", "done": True},
        {"passed": True, "summary": "ok"},
        {"thought": "verify", "done": True},
        {"passed": True, "failures": []},
    ]
    wf = {
        "workflow_id": "wf-int-bad",
        "name": "failing check",
        "nodes": [
            {"id": "w1", "type": "agent", "persona": "coder", "title": "build"},
            {"id": "integ", "type": "integration", "depends_on": ["w1"],
             # File-based probe: check_command is space-joined into one shell
             # string by the executor, so inline -c quoting is not portable.
             "check_command": [sys.executable, "fail_probe.py"]},
            {"id": "after", "type": "agent", "persona": "coder",
             "depends_on": ["integ"], "title": "never runs"},
        ],
    }
    status, by_type, events, _ws = await _drive_workflow_run(tmp_path, {"repo_path": str(src)}, wf, responses)

    assert status == "failed"
    check_evt = next(e for t, e in by_type.items() if t == "workflow.integration_check")
    assert check_evt["passed"] is False and check_evt["exit_code"] == 3
    skipped = [e for e in events if e["type"] == "workflow.skipped" and e.get("node_id") == "after"]
    assert skipped, "dependent node was not contained after failed whole-product check"
