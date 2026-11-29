import pytest
from pydantic import ValidationError

from sia.schemas import (
    BugReport,
    Envelope,
    ExperienceReport,
    FixProposal,
    Subtask,
    TaskGraph,
    Verdict,
)


def test_task_graph_roundtrip():
    graph = TaskGraph(
        goal="build a todo API",
        subtasks=[
            Subtask(
                title="scaffold FastAPI app",
                acceptance_criteria=["GET /health returns 200"],
            ),
            Subtask(title="add todos CRUD", depends_on=["scaffold FastAPI app"]),
        ],
    )
    data = graph.model_dump_json()
    clone = TaskGraph.model_validate_json(data)
    assert clone.goal == graph.goal
    assert len(clone.subtasks) == 2
    assert clone.subtasks[0].id == graph.subtasks[0].id


def test_bug_report_severity_validation():
    bug = BugReport(subtask_id="sub_1", title="500 on POST", severity="blocker")
    assert bug.severity == "blocker"
    with pytest.raises(ValidationError):
        BugReport(subtask_id="sub_1", title="x", severity="catastrophic")


def test_quality_loop_models():
    fix = FixProposal(bug_id="bug_1", root_cause="None deref", fix_spec="guard None")
    verdict = Verdict(subtask_id="sub_1", passed=False, failures=["POST /todos -> 500"])
    xp = ExperienceReport(agent_role="tester", went_wrong=["flaky test harness"])
    envelope = Envelope(sender="debugger", recipient="coder", type="fix.proposal",
                        payload=fix.model_dump())
    assert fix.bug_id.startswith("bug_")
    assert not verdict.passed
    assert xp.run_id is None
    assert envelope.type == "fix.proposal"
