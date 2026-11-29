"""SEAM-09: the deterministic build gate sits beneath the LLM evaluators.

WP-07C's acceptance criterion, exercised through the REAL composition -
production orchestrator, scheduler, quality loop and journal, with the model
boundary scripted. This reproduces exactly what happened on run
`20260830-083636-7739c2`: a coder replaces a module with prose, and a tester
that never ran anything declares it passing.

Before the gate, that reached `approval.requested` and a human was shown
non-compiling code as completed work. The invariant asserted here is that it
cannot any more, and that the refusal is deterministic - no model votes on it.
"""

from __future__ import annotations

from helpers import drive_run, event_types, make_settings
from tests.fakes import FakeLLM


def _plan() -> dict:
    return {
        "task_id": "t1",
        "goal": "add a docstring to auth.py",
        "subtasks": [
            {
                "id": "s1",
                "title": "add a module docstring",
                "acceptance_criteria": ["auth.py explains the middleware"],
                "depends_on": [],
            }
        ],
    }


#: The literal shape of the defect that shipped: prose written into a .py file.
_PROSE_NOT_PYTHON = (
    "# Module-level docstring for auth.py\n\n"
    "This module contains the shared-token middleware, which is responsible "
    "for validating and managing shared tokens used for authentication.\n"
)


def _coder_writes_prose() -> list[dict]:
    return [
        {
            "thought": "add the docstring",
            "tool": {
                "name": "write_file",
                "args": {"path": "auth.py", "content": _PROSE_NOT_PYTHON},
            },
        },
        {"thought": "done", "done": True, "summary": "docstring added"},
    ]


def _evaluator_waves_it_through() -> list[dict]:
    """A tester that never executes anything, then claims success."""
    return [
        {"thought": "looks right", "done": True},
        {"passed": True, "summary": "the docstring explains the middleware"},
    ]


async def test_non_compiling_code_cannot_reach_the_human_gate(tmp_path):
    """The invariant: a tester's 'pass' cannot carry unparseable code to a human.

    Fix iterations are capped at zero so the escalation path is reached
    deterministically without scripting an open-ended debugger conversation -
    the assertion is about the gate's verdict, not about how many rounds the
    loop is willing to spend.
    """
    settings = make_settings(tmp_path)
    settings.limits.max_fix_iterations = 0

    llm = FakeLLM(
        [
            _plan(),
            *_coder_writes_prose(),
            *_evaluator_waves_it_through(),
        ]
    )
    _orch, events, run_id, settings = await drive_run(
        tmp_path, llm, "add a docstring to auth.py", [], settings=settings
    )
    types = event_types(events)

    # The invariant this package exists for.
    assert "approval.requested" not in types, (
        "code that does not parse reached the human gate"
    )

    gate_events = [e for e in events if e["type"] == "build_gate.completed"]
    assert gate_events, "the gate must run and leave evidence"
    assert all(not e["passed"] for e in gate_events)
    assert any("auth.py" in e["findings"] for e in gate_events), (
        "the failing file must be named in the journal"
    )

    # The tester said yes; the gate overrode it, and said so.
    overrides = [e for e in events if e["type"] == "build_gate.override"]
    assert overrides, "an LLM pass over broken code must be recorded as overridden"

    # It routed through the normal bounded path rather than crashing.
    assert "run.finished" in types
    assert any(t in types for t in ("escalation.requested", "run.failed")), (
        f"exhausting the fix budget must escalate, not silently succeed: {types}"
    )
    assert run_id


async def test_valid_code_is_unaffected_by_the_gate(tmp_path):
    """A floor must not become a hurdle: correct work still reaches the gate."""
    llm = FakeLLM(
        [
            _plan(),
            {
                "thought": "write real python",
                "tool": {
                    "name": "write_file",
                    "args": {
                        "path": "auth.py",
                        "content": '"""Shared-token middleware."""\n\nTOKEN = "x"\n',
                    },
                },
            },
            {"thought": "done", "done": True, "summary": "docstring added"},
            {"thought": "check", "done": True},
            {"passed": True, "summary": "valid module with a docstring"},
            {"thought": "independent check", "done": True},
            {"passed": True, "failures": []},
        ]
    )
    _orch, events, _run_id, _settings = await drive_run(
        tmp_path, llm, "add a docstring to auth.py", [("approve", "")]
    )
    types = event_types(events)

    assert "approval.requested" in types, "valid code must still reach the gate"
    gate_events = [e for e in events if e["type"] == "build_gate.completed"]
    assert gate_events and all(e["passed"] for e in gate_events)
    assert not [e for e in events if e["type"] == "build_gate.override"]
    assert "deploy.started" in types
