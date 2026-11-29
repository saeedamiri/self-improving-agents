"""Stage 4 spec-gap probes (PHASE_2_PLAN.md §9 - Graph-Driven Parallel Organizations).

The committed slice covers dependency ordering, concurrency caps, failure
containment, and DAG validation. The probes below encode §9 requirements that
are NOT yet implemented and are EXPECTED TO FAIL:

  1. conditional edge traversal          (WorkflowEdge.condition)
  2. path_scope ownership conflicts      (§9 parallel-isolation requirement)
  3. fan_out / fan_in node vocabulary    (§9 fan-out/fan-in + synthesis)
  4. integration nodes carry provenance  (§9 exit gate: fan-in provenance)
  5. node_timeout_seconds enforcement    (§9 time limits)

Implement the behavior, flip the probe to passing, and keep it. Never delete
these to make the suite green.
"""

from __future__ import annotations

import asyncio
import inspect
import time
from typing import get_args

import pytest

from sia.core.scheduler import DAGScheduler
from sia.schemas.workflow import NodeType, WorkflowSpec


def _spec(nodes: list[dict], **kw) -> WorkflowSpec:
    return WorkflowSpec(workflow_id="wf-probe", name="probe", nodes=nodes, **kw)


def _node(nid: str, *, deps: list[str] | None = None, persona: str = "coder",
          ntype: str = "agent", path_scope: list[str] | None = None) -> dict:
    return {
        "id": nid,
        "type": ntype,
        "persona": persona,
        "title": nid,
        "depends_on": deps or [],
        "path_scope": path_scope,
    }


async def _run(spec: WorkflowSpec, executor=None) -> dict:
    async def _emit(t, **p):
        return None

    async def _default_exec(node):
        await asyncio.sleep(0.01)
        return f"done:{node.id}"

    sched = DAGScheduler(
        spec,
        node_executor=executor or _default_exec,
        emit=_emit,
    )
    return await sched.run()


def test_gap_conditional_edges_gate_dependent_nodes():
    """§9: conditional transitions must be explicit and evaluated - an edge
    whose condition evaluates false must skip (or reroute) its target."""
    params = inspect.signature(DAGScheduler.__init__).parameters
    assert "condition_evaluator" in params, (
        "DAGScheduler has no condition_evaluator hook: WorkflowEdge.condition "
        "is stored but never evaluated (PHASE_2_PLAN.md §9)"
    )


async def test_gap_overlapping_path_scope_is_never_written_concurrently():
    """§9: 'no branch silently overwrites another' - two concurrently eligible
    nodes whose path_scope overlaps must be rejected up-front or serialized."""
    spec = _spec(
        [
            _node("a", path_scope=["src/"]),
            _node("b", path_scope=["src/"]),
        ],
        concurrency={"max_parallel_agents": 2},
    )
    inflight: set[str] = set()
    max_seen = 0

    async def exec_rec(node):
        nonlocal max_seen
        inflight.add(node.id)
        max_seen = max(max_seen, len(inflight))
        await asyncio.sleep(0.05)
        inflight.discard(node.id)
        return f"done:{node.id}"

    # Spec-level rejection OR serialization are both acceptable outcomes;
    # silent concurrent writes are not.
    try:
        await asyncio.wait_for(_run(spec, executor=exec_rec), timeout=10)
        assert max_seen == 1, (
            f"overlapping path_scope nodes ran concurrently (max_in_flight={max_seen}) "
            "(PHASE_2_PLAN.md §9)"
        )
    except AssertionError:
        raise
    except Exception as err:
        raise AssertionError(
            f"scheduler neither rejected nor serialized overlapping scopes: {err}"
        ) from err


def test_gap_fanout_and_fanin_node_types_exist():
    """§9: fan-out/fan-in with synthesis must be first-class vocabulary."""
    vocab = set(get_args(NodeType))
    missing = {"fan_out", "fan_in"} - vocab
    assert not missing, (
        f"NodeType lacks {missing}: research lanes/synthesis cannot be expressed "
        "(PHASE_2_PLAN.md §9)"
    )


async def test_gap_integration_node_carries_upstream_provenance():
    """§9 exit gate: 'all fan-in outputs retain provenance'. An integration
    result must reference the upstream artifacts/results it merged."""
    spec = _spec(
        [
            _node("a"),
            _node("b"),
            _node("c", deps=["a", "b"], ntype="integration", persona="coder"),
        ],
        concurrency={"max_parallel_agents": 2},
    )

    async def exec_rec(node):
        return f"out:{node.id}"

    results = await asyncio.wait_for(_run(spec, executor=exec_rec), timeout=10)
    integ = results["c"]
    assert integ.status == "completed"
    assert integ.outputs.get("inputs"), (
        "integration node produced no upstream provenance in outputs "
        "(PHASE_2_PLAN.md §9 exit gate)"
    )


async def test_gap_node_timeout_seconds_are_enforced():
    """§9: execution under time limits - node_timeout_seconds must convert a
    hung node into a failed NodeResult instead of an eternal wait."""
    spec = _spec([_node("slow")], concurrency={"max_parallel_agents": 1})
    spec.concurrency.node_timeout_seconds = 1

    async def hang_exec(node):
        await asyncio.sleep(60)

    started = time.monotonic()
    try:
        results = await asyncio.wait_for(_run(spec, executor=hang_exec), timeout=10)
        elapsed = time.monotonic() - started
        assert elapsed < 8, f"hung node not timed out after {elapsed:.1f}s"
        assert results["slow"].status == "failed", (
            "node_timeout_seconds exceeded but node was not failed "
            "(PHASE_2_PLAN.md §9)"
        )
    except TimeoutError:
        pytest.fail(
            "scheduler hung past outer 10s guard: node_timeout_seconds unenforced "
            "(PHASE_2_PLAN.md §9)"
        )


# -- ox-alpha review completion (2026-08-24): probes below finish the
# -- interrupted review; same convention - expected to fail until implemented.

def test_gap_empty_workflow_is_rejected():
    """§6 WS5 invariant carried into §9: empty plans are invalid and invoke no
    workers. A zero-node WorkflowSpec currently validates clean and topo-orders
    to [], so an empty graph would sail through 'every executable graph
    validates' (workflow.py validate() gap note, 2026-08-24)."""
    with pytest.raises(ValueError, match="no nodes"):
        WorkflowSpec(workflow_id="wf-empty", nodes=[])
