"""Core data schemas shared across agents. Pydantic v2 models double as LLM structured-output contracts."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any, Literal

from pydantic import BaseModel, Field


def new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:10]}"


def utcnow() -> datetime:
    return datetime.now(UTC)


# ---------------------------------------------------------------------------
# Chat / LLM plumbing
# ---------------------------------------------------------------------------

ChatRole = Literal["system", "user", "assistant", "tool"]


class ChatMessage(BaseModel):
    role: ChatRole
    content: str


class Usage(BaseModel):
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0


class LLMResponse(BaseModel):
    content: str
    provider: str
    model: str
    usage: Usage = Field(default_factory=Usage)
    latency_ms: int = 0


# ---------------------------------------------------------------------------
# Inter-agent messages (the bus payload unit)
# ---------------------------------------------------------------------------

class Envelope(BaseModel):
    id: str = Field(default_factory=lambda: new_id("msg"))
    ts: datetime = Field(default_factory=utcnow)
    sender: str
    recipient: str
    type: str  # e.g. subtask.assign, bug.report, fix.proposal
    payload: dict[str, Any] = Field(default_factory=dict)
    task_id: str | None = None
    subtask_id: str | None = None


# ---------------------------------------------------------------------------
# Planning
# ---------------------------------------------------------------------------

class Subtask(BaseModel):
    id: str = Field(default_factory=lambda: new_id("sub"))
    title: str
    description: str = ""
    assigned_role: str = "coder"
    acceptance_criteria: list[str] = Field(default_factory=list)
    depends_on: list[str] = Field(default_factory=list)
    # Stage 4 isolation (PHASE_2_PLAN.md §9): files/dirs this subtask
    # exclusively owns when it runs in parallel with siblings. The scheduler
    # serializes overlapping owners; the planner is prompted to emit scopes
    # for independent parallel work.
    path_scope: list[str] | None = None


class TaskGraph(BaseModel):
    task_id: str = Field(default_factory=lambda: new_id("task"))
    goal: str
    subtasks: list[Subtask] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# Quality loop
# ---------------------------------------------------------------------------

Severity = Literal["blocker", "major", "minor"]


class BugReport(BaseModel):
    bug_id: str = Field(default_factory=lambda: new_id("bug"))
    subtask_id: str
    title: str
    severity: Severity = "major"
    repro_steps: list[str] = Field(default_factory=list)
    failing_tests: list[str] = Field(default_factory=list)
    logs_excerpt: str = ""


class FoundBug(BaseModel):
    """Bug as reported by the tester inside a TestReport."""

    title: str
    details: str = ""
    failing_command: str = ""


class TestReport(BaseModel):
    passed: bool
    summary: str = ""
    bugs: list[FoundBug] = Field(default_factory=list)


class FixProposal(BaseModel):
    bug_id: str = ""
    root_cause: str
    fix_spec: str
    touched_files: list[str] = Field(default_factory=list)


class Verdict(BaseModel):
    subtask_id: str = ""
    passed: bool
    checked_criteria: list[str] = Field(default_factory=list)
    failures: list[str] = Field(default_factory=list)
    notes: str = ""


# ---------------------------------------------------------------------------
# Improvement loop
# ---------------------------------------------------------------------------

class ExperienceReport(BaseModel):
    agent_role: str
    run_id: str | None = None
    went_well: list[str] = Field(default_factory=list)
    went_wrong: list[str] = Field(default_factory=list)
    missing_skills: list[str] = Field(default_factory=list)
    proposed_skill: str | None = None


# ---------------------------------------------------------------------------
# Stage 1 WS5 evidence contracts + Stage 2 GoalSpec (PHASE_2_PLAN §6/§7)
# ---------------------------------------------------------------------------

class Artifact(BaseModel):
    """Immutable content reference produced by an agent or tool."""

    artifact_id: str = Field(default_factory=lambda: new_id("art"))
    uri: str                       # relative path or provider URI
    sha256: str
    bytes: int = 0
    kind: str = "file"             # file | diff | log | bundle | ...
    producer: str = ""             # agent role or tool name
    base_artifact_id: str | None = None
    revision: int = 1
    created_at: str = Field(default_factory=lambda: utcnow().isoformat())


class Attempt(BaseModel):
    """One execution of one work order by one worker."""

    org_id: str = "default"
    run_id: str
    work_order_id: str
    attempt_id: int
    agent_instance: str
    status: Literal["running", "succeeded", "failed", "cancelled"] = "running"
    started_at: str = Field(default_factory=lambda: utcnow().isoformat())
    ended_at: str | None = None


class EvaluationSpec(BaseModel):
    """How one acceptance criterion is evaluated - protected when flagged."""

    evaluation_id: str = Field(default_factory=lambda: new_id("eval"))
    criterion: str
    evaluator: Literal["command", "rubric", "domain", "human"]
    command: str = ""
    threshold: str = ""            # e.g. "exit_code == 0"
    protected: bool = False
    required_evidence: list[str] = Field(default_factory=list)


class EvaluationResult(BaseModel):
    observation: str = ""
    state: Literal["pass", "fail", "uncertain"]
    evidence_refs: list[str] = Field(default_factory=list)  # artifact ids / paths
    evaluator_version: str = "1"
    exit_code: int | None = None


class FailureBundle(BaseModel):
    """Typed failure with exact reproduction evidence - source never rewritten."""

    failure_id: str = Field(default_factory=lambda: new_id("fail"))
    source: Literal["tester", "verifier", "evaluator", "infrastructure"] = "tester"
    criterion: str = ""
    observed: str
    expected: str = ""
    commands: list[str] = Field(default_factory=list)
    logs_excerpt: str = ""
    artifact_refs: list[str] = Field(default_factory=list)
    severity: Severity = "major"


class GoalSpec(BaseModel):
    """Normalized objective (Stage 2 deliverable): what to build, for whom,
    under which constraints - with risk and budget estimates attached."""

    goal_id: str = Field(default_factory=lambda: new_id("goal"))
    objective: str
    deliverables: list[str] = Field(default_factory=list)
    constraints: list[str] = Field(default_factory=list)
    assumptions: list[str] = Field(default_factory=list)
    non_goals: list[str] = Field(default_factory=list)
    risk_class: Literal["low", "medium", "high"] = "low"
    acceptance: list[str] = Field(default_factory=list)
    budget_estimates: dict[str, float] = Field(default_factory=dict)  # e.g. {"max_llm_calls": 40}
    clarifications: list[str] = Field(default_factory=list)
    task_graph: TaskGraph | None = None
