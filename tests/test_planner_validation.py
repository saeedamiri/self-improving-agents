"""Stage 1 WS5 tests: strict whole-graph plan validation.

Invalid plans must be rejected BEFORE any worker is invoked, and valid forward
dependencies are preserved and topologically ordered rather than erased.
"""

import pytest

from sia.agents.planner import PlanValidationError, validate_graph
from sia.schemas import Subtask, TaskGraph


def _graph(*subtasks: Subtask, goal: str = "g") -> TaskGraph:
    return TaskGraph(goal=goal, subtasks=list(subtasks))


def test_empty_plan_rejected():
    with pytest.raises(PlanValidationError, match="no subtasks"):
        validate_graph(_graph())


def test_duplicate_ids_rejected():
    with pytest.raises(PlanValidationError, match="duplicate"):
        validate_graph(
            _graph(
                Subtask(id="s1", title="a", acceptance_criteria=["x"]),
                Subtask(id="s1", title="b", acceptance_criteria=["y"]),
            )
        )


def test_unknown_dependency_rejected_not_erased():
    graph = _graph(Subtask(id="s1", title="a", depends_on=["ghost"], acceptance_criteria=["x"]))
    with pytest.raises(PlanValidationError, match="unknown id 'ghost'"):
        validate_graph(graph)


def test_self_dependency_rejected():
    with pytest.raises(PlanValidationError, match="depends on itself"):
        validate_graph(_graph(Subtask(id="s1", title="a", depends_on=["s1"], acceptance_criteria=["x"])))


def test_missing_acceptance_criteria_rejected():
    with pytest.raises(PlanValidationError, match="acceptance criteria"):
        validate_graph(_graph(Subtask(id="s1", title="a")))


def test_forward_dependency_preserved_and_ordered():
    """A dependency on a LATER-declared subtask is valid; topo sort handles it."""
    from sia.agents.planner import order_subtasks

    graph = _graph(
        Subtask(id="s2", title="second", depends_on=["s1"], acceptance_criteria=["b done"]),
        Subtask(id="s1", title="first", acceptance_criteria=["a done"]),
    )
    validate_graph(graph)
    assert order_subtasks(graph) == ["s1", "s2"]


def test_cycle_rejected_by_order_subtasks():
    from sia.agents.planner import order_subtasks

    graph = _graph(
        Subtask(id="a", title="a", depends_on=["b"]),
        Subtask(id="b", title="b", depends_on=["a"]),
    )
    with pytest.raises(PlanValidationError, match="circular"):
        order_subtasks(graph)


async def test_invalid_plan_invokes_no_workers(tmp_path):
    """Orchestrator-level: an invalid plan fails the run without any coder/tester call."""
    from tests.fakes import FakeLLM
    from tests.test_orchestrator_e2e import _execute

    llm = FakeLLM([
        {
            "task_id": "t1",
            "goal": "g",
            "subtasks": [{"id": "s1", "title": "work", "acceptance_criteria": []}],
        }
    ])
    store, events, run_id = await _execute(tmp_path, llm, [])

    assert store.runs[run_id]["status"] == "failed"
    # only the planner was called - no coder/tester/verifier activity
    assert {role for _, role in llm.calls} == {"planner"}
    failure = next(e for e in events if e["type"] == "run.failed")
    assert "invalid plan" in failure["error"]
