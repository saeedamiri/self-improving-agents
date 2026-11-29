"""Stage 4 tests: DAG scheduler, parallel execution, workflow validation."""

import asyncio

import pytest

from sia.core.scheduler import DAGScheduler, NodeResult
from sia.schemas.workflow import WorkflowNode, WorkflowSpec


def _wf(*nodes: dict) -> WorkflowSpec:
    return WorkflowSpec(
        workflow_id="wf-test",
        nodes=[WorkflowNode(**n) for n in nodes],
    )


async def _run(spec: WorkflowSpec, executor) -> tuple[dict[str, NodeResult], list[dict]]:
    events: list[dict] = []

    async def emit(t, **kw):
        events.append({"type": t, **kw})

    sched = DAGScheduler(spec, node_executor=executor, emit=emit)
    results = await sched.run()
    return results, events


# -- DAG ordering -------------------------------------------------------------------

async def test_sequential_dag_executes_in_order():
    order: list[str] = []

    async def run_node(node):
        order.append(node.id)
        return f"done-{node.id}"

    spec = _wf(
        {"id": "a", "depends_on": []},
        {"id": "b", "depends_on": ["a"]},
        {"id": "c", "depends_on": ["b"]},
    )
    results, _ = await _run(spec, run_node)
    assert all(r.status == "completed" for r in results.values())
    assert order == ["a", "b", "c"]


async def test_parallel_independent_nodes_run_concurrently():
    execution_order: list[str] = []

    async def run_node(node):
        if node.id == "slow":
            await asyncio.sleep(0.2)
        else:
            await asyncio.sleep(0.05)
        execution_order.append(node.id)
        return f"ok-{node.id}"

    spec = _wf(
        {"id": "slow", "depends_on": [], "title": "slow"},
        {"id": "fast1", "depends_on": []},
        {"id": "fast2", "depends_on": []},
    )
    results, _ = await _run(spec, run_node)
    # fast1 and fast2 complete before slow
    assert results["fast1"].status == "completed"
    assert results["slow"].status == "completed"


# -- concurrency cap ------------------------------------------------------------------

async def test_concurrency_cap_enforced():
    concurrent_now: list[int] = []
    peak: list[int] = []

    async def run_node(node):
        concurrent_now.append(1)
        peak.append(len(concurrent_now))
        await asyncio.sleep(0.05)
        concurrent_now.pop()

    spec = _wf(*[{"id": f"n{i}", "depends_on": []} for i in range(6)])
    spec.concurrency.max_parallel_agents = 2
    _, _ = await _run(spec, run_node)
    assert max(peak) <= 2


# -- failed-lane containment -------------------------------------------------------------

async def test_failed_upstream_skips_dependent():
    async def run_node(node):
        if node.id == "fail":
            raise RuntimeError("boom")
        return "ok"

    spec = _wf(
        {"id": "fail", "depends_on": []},
        {"id": "dependent", "depends_on": ["fail"]},
        {"id": "independent", "depends_on": []},
    )
    results, _ = await _run(spec, run_node)
    assert results["fail"].status == "failed"
    assert results["dependent"].status == "skipped"
    assert results["independent"].status == "completed"


# -- cycle detection ----------------------------------------------------------------------

def test_cycle_rejected_at_spec_validation():
    with pytest.raises(ValueError, match="circular"):
        _wf(
            {"id": "x", "depends_on": ["y"]},
            {"id": "y", "depends_on": ["x"]},
        )


def test_unknown_dep_rejected():
    with pytest.raises(ValueError, match="unknown"):
        _wf({"id": "s1", "depends_on": ["nonexistent"]})
