"""Stage 4 EXIT-GATE gap probes (PHASE_2_PLAN.md §9).

Encodes the six exit-gate gaps documented in src/sia/core/scheduler.py
(Zcode review, 2026-08-24). All probes here are EXPECTED TO FAIL until the
corresponding capability lands:

  EG1 cancellation of unstarted nodes mid-workflow
  EG2 budget_overrides enforcement (token/cost/tool-call budgets)
  EG3 human_gate nodes park for an operator decision
  EG4 bounded failure-loop retries per node
  EG6 integration backed by deterministic git services

(EG5 isolated branches/worktrees + independent leases needs a design pass
before it can be probed - tracked in the scheduler header note.)

ox-alpha review completion (2026-08-24) adds:

  EG2b concurrency.max_total_nodes cap enforcement (dead config today)
  EG7 typed timeout exit state (timeout classification currently lost to a
      TypeError raised inside NodeResult construction - see scheduler.py
      _run_one TimeoutError handler)
  EG8 fan_in nodes retain upstream provenance (only type=="integration"
      collects outputs.inputs today)
  EG9 DAGScheduler/WorkflowSpec wired into the orchestrator run pipeline
      (today no real run ever reaches the generic scheduler)

Do not delete these to make the suite green - implement, flip, keep.
"""

from __future__ import annotations

import asyncio
import inspect
from typing import Any

from sia.core.scheduler import DAGScheduler
from sia.schemas.workflow import WorkflowNode, WorkflowSpec


def _wf(nodes: list[WorkflowNode], *, max_parallel: int = 2) -> WorkflowSpec:
    return WorkflowSpec(
        workflow_id="eg-probe",
        name="exit-gate",
        nodes=nodes,
        concurrency={"max_parallel_agents": max_parallel},
    )


def _node(nid: str, **over: Any) -> WorkflowNode:
    base = {"id": nid, "title": nid}
    base.update(over)
    return WorkflowNode(**base)


async def _run(spec: WorkflowSpec, executor, sched: DAGScheduler | None = None):
    async def _emit(t, **p):
        return None

    s = sched if sched is not None else DAGScheduler(
        spec, node_executor=executor, emit=_emit
    )
    return await asyncio.wait_for(s.run(), timeout=10), s


def test_eg1_scheduler_supports_cancelling_unstarted_nodes():
    """EG1: an operator/API must be able to stop a running workflow; nodes not
    yet started end up cancelled/skipped instead of launching afterwards."""
    # Repair (builder, 2026-08-24): the probe raised
    # TypeError("unsupported operand type(s) for |: 'collections.OrderedDict'
    # and 'set'") BEFORE its assertion could run - signature().parameters is a
    # mapping and cannot union a set literal regardless of the scheduler's API.
    # Wrapped the mapping in set(); the assertion below is unchanged.
    params = set(inspect.signature(DAGScheduler.__init__).parameters) | {
        name for name in ("cancel", "cancel_requested")
        if (hasattr(DAGScheduler, "cancel") or hasattr(DAGScheduler, "cancel_requested"))
    }
    assert (
        hasattr(DAGScheduler, "cancel")
        or "cancellation_token" in params
        or "cancel_event" in params
    ), (
        "DAGScheduler exposes no cancellation mechanism "
        "(PHASE_2_PLAN.md §9 / scheduler EG1)"
    )


async def test_eg1_cancel_prevents_unstarted_nodes_from_launching():
    # ox-alpha hardening (2026-08-24): the original probe asserted that node
    # "b" - a ROOT launched in the same wave as "a" - must end cancelled or
    # skipped. That is racy: if b finishes before the cancel signal lands
    # (slow event loop under load), it legitimately stays completed. The
    # scheduler's actual §9 guarantee is: nothing that had NOT started when
    # cancel() was invoked may ever run afterwards, and dependents are
    # contained. This version asserts exactly that, deterministically.
    started: set[str] = set()

    async def exec_rec(node):
        started.add(node.id)
        await asyncio.sleep(0.05)
        return f"done:{node.id}"

    async def scenario():
        spec = _wf([_node("a"), _node("b"), _node("c", deps=["a"])])
        async def _emit(t, **p):
            return None
        sched = DAGScheduler(spec, node_executor=exec_rec, emit=_emit)

        runner = asyncio.create_task(sched.run())
        while "a" not in sched.results and not runner.done():
            await asyncio.sleep(0.005)
        in_flight_at_cancel = set(started)  # nodes whose work already began
        sched.cancel()
        await asyncio.wait_for(runner, timeout=5)

        statuses = {n: r.status for n, r in sched.results.items()}
        assert statuses, "cancel produced no result accounting at all"
        for nid, st in statuses.items():
            if nid not in in_flight_at_cancel:
                assert st in ("cancelled", "skipped"), (
                    f"node '{nid}' (never started pre-cancel) ended '{st}' "
                    f"after cancellation: {statuses} "
                    "(PHASE_2_PLAN.md §9 / scheduler EG1)"
                )
        assert statuses.get("c") in ("cancelled", "skipped"), (
            f"dependent 'c' ran after cancel: {statuses} "
            "(PHASE_2_PLAN.md §9 / scheduler EG1)"
        )

    await asyncio.wait_for(scenario(), timeout=10)


async def test_eg3_human_gate_parks_instead_of_executing():
    """EG3: human_gate nodes must NOT run through the worker executor; they
    park the workflow until a decision is supplied."""
    calls: list[str] = []

    async def exec_rec(node):
        calls.append(node.id)
        return f"done:{node.id}"

    async def scenario():
        spec = _wf(
            [_node("work"), _node("gate", ntype="human_gate", deps=["work"])]
        )
        sched = DAGScheduler(spec, node_executor=exec_rec,
                             emit=lambda t, **p: asyncio.sleep(0))

        runner = asyncio.create_task(sched.run())
        await asyncio.sleep(0.2)
        assert "gate" not in calls, (
            "human_gate node was executed by the worker executor instead of "
            "parking for an operator decision (scheduler EG3)"
        )
        sched.cancel()
        try:
            await asyncio.wait_for(runner, timeout=5)
        except Exception:  # noqa: BLE001, S110 - cancel may surface any task error
            pass

    await asyncio.wait_for(scenario(), timeout=10)


def test_eg4_workflow_node_supports_bounded_failure_loops():
    """EG4: bounded failure-loop retries belong on the node vocabulary."""
    fields = WorkflowNode.model_fields
    assert any("fail" in name or "retry" in name for name in fields), (
        f"WorkflowNode has no bounded failure-loop field; has: {sorted(fields)} "
        "(PHASE_2_PLAN.md §9 / scheduler EG4)"
    )


def test_eg2_budget_overrides_are_enforced_somewhere():
    """EG2: budget_overrides declared on every node must be read by the
    scheduler/runtime (tool-call, token or time budgets) - not dead data."""
    import subprocess
    out = subprocess.run(
        ["git", "grep", "-n", "budget_overrides", "--", "src/sia/core"],
        capture_output=True, text=True, cwd=".", check=False,
    )
    hits = [ln for ln in out.stdout.splitlines()
            if "schemas/workflow.py" not in ln and "declared" not in ln]
    assert len(hits) >= 2, (
        "budget_overrides is never read outside its declaration "
        "(PHASE_2_PLAN.md §9 / scheduler EG2)"
    )


def test_eg6_git_services_module_exists_for_integration():
    """EG6: integration nodes need deterministic git merge ordering, conflict
    records, and whole-product checks behind a service module."""
    from pathlib import Path
    assert Path("src/sia/core/git_services.py").exists(), (
        "src/sia/core/git_services.py missing: integration nodes collect "
        "summaries only, no deterministic merge/conflict records "
        "(PHASE_2_PLAN.md §9 / scheduler EG6)"
    )


# -- ox-alpha review completion (2026-08-24): probes below finish the
# -- interrupted review; same convention - expected to fail until implemented.


async def test_eg2b_max_total_nodes_cap_is_enforced():
    """EG2b: ConcurrencyConfig.max_total_nodes must bound execution - a
    workflow over the cap is rejected at validation or bounded by the
    scheduler, never silently executed in full."""
    async def exec_rec(node):
        return f"done:{node.id}"

    async def scenario():
        spec = _wf([_node("a"), _node("b"), _node("c")], max_parallel=3)
        spec.concurrency.max_total_nodes = 2
        try:
            results, _ = await _run(spec, exec_rec)
        except ValueError:
            return  # construction-time rejection is acceptable
        completed = {n for n, r in results.items() if r.status == "completed"}
        assert len(completed) <= 2, (
            f"max_total_nodes=2 but {len(completed)} nodes executed: "
            f"{sorted(completed)} (PHASE_2_PLAN.md §9 / EG2b dead config)"
        )

    await asyncio.wait_for(scenario(), timeout=10)


async def test_eg7_timeout_produces_typed_exit_state():
    """EG7: a node that exceeds node_timeout_seconds must fail with a TYPED
    timeout classification. Today the TimeoutError handler constructs
    NodeResult(timed_out=True) - an unexpected kwarg - so the TypeError from
    dataclass construction escapes and run() records a generic failure,
    losing §9's required typed time-limit exit state."""
    async def hang_exec(node):
        await asyncio.sleep(60)

    async def scenario():
        spec = _wf([_node("slow")])
        spec.concurrency.node_timeout_seconds = 1
        results, _ = await _run(spec, hang_exec)
        r = results["slow"]
        assert r.status == "failed"
        typed = getattr(r, "timed_out", False) or "timed out" in (r.error or "").lower()
        assert typed, (
            f"timeout lost its typed classification; error={r.error!r} "
            "(PHASE_2_PLAN.md §9 / scheduler EG7)"
        )

    await asyncio.wait_for(scenario(), timeout=15)


async def test_eg8_fan_in_node_retains_upstream_provenance():
    """EG8: §9 exit gate - 'all fan-in outputs retain provenance'. The fan_in
    NodeType exists but only type=='integration' collects outputs.inputs, so
    a fan_in node merges nothing and provenance is lost."""
    async def exec_rec(node):
        return f"out:{node.id}"

    async def scenario():
        spec = _wf(
            [
                _node("a"),
                _node("b"),
                _node("fan", ntype="fan_in", deps=["a", "b"]),
            ]
        )
        results, _ = await _run(spec, exec_rec)
        assert results["fan"].status == "completed"
        assert results["fan"].outputs.get("inputs"), (
            "fan_in node produced no upstream provenance in outputs "
            "(PHASE_2_PLAN.md §9 exit gate / scheduler EG8)"
        )

    await asyncio.wait_for(scenario(), timeout=10)


def test_eg9_dag_scheduler_is_wired_into_the_run_pipeline():
    """EG9: §9 exit gate requires real runs to execute through the generic
    scheduler ('every executable graph validates and runs through the generic
    scheduler'). DAGScheduler/WorkflowSpec exist but orchestrator.py still
    executes subtasks on the sequential Phase-1 loop; no run can reach the
    scheduler today (see Zcode note in orchestrator._run_subtasks)."""
    import inspect

    from sia.core import orchestrator

    # Strip comments so review annotations cannot satisfy the probe - only
    # executable code (imports/calls) counts as wiring.
    code = "\n".join(
        ln.split("#", 1)[0] for ln in inspect.getsource(orchestrator).splitlines()
    )
    assert "DAGScheduler" in code and "WorkflowSpec" in code, (
        "orchestrator contains no executable reference to DAGScheduler/"
        "WorkflowSpec: the generic scheduler is unreachable from real runs "
        "(PHASE_2_PLAN.md §9 exit gate / scheduler header gap list)"
    )
