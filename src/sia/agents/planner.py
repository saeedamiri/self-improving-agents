"""PlannerAgent: goal -> validated TaskGraph via structured output.

Stage 1 / Workstream 5: plans are validated strictly AFTER the full graph is read.
Invalid plans (empty, duplicate ids, unknown/self dependencies, cycles, subtasks
without acceptance evidence) raise PlanValidationError - nothing is silently
erased or repaired, and no worker is ever invoked for an invalid plan.
"""

from __future__ import annotations

from pydantic import BaseModel, Field

from sia.agents.base import BaseAgent
from sia.agents.prompts import PLANNER_SYSTEM
from sia.schemas import ChatMessage, GoalSpec, TaskGraph

CLARIFY_SYSTEM = """You are the planning assistant. Before decomposing work you may
check whether the goal is critically ambiguous. Return needs_clarification=true ONLY
if missing information would materially change what should be built. Ask at most 3
concrete questions whose answers change the plan. Never ask about style or trivia."""


class ClarificationCheck(BaseModel):
    needs_clarification: bool = False
    questions: list[str] = Field(default_factory=list)


class PlanValidationError(ValueError):
    pass


def validate_graph(graph: TaskGraph) -> None:
    """Deterministic whole-graph validation. Raises PlanValidationError."""
    if not graph.subtasks:
        raise PlanValidationError("invalid plan: no subtasks")
    if not graph.goal.strip():
        raise PlanValidationError("invalid plan: empty goal")

    seen_ids: set[str] = set()
    for subtask in graph.subtasks:
        if not subtask.id or not subtask.id.strip():
            raise PlanValidationError(f"invalid plan: subtask without id ({subtask.title!r})")
        if subtask.id in seen_ids:
            raise PlanValidationError(f"invalid plan: duplicate subtask id '{subtask.id}'")
        seen_ids.add(subtask.id)
        if not subtask.title.strip():
            raise PlanValidationError(
                f"invalid plan: subtask '{subtask.id}' has no title (no work)"
            )
        if not any(c.strip() for c in subtask.acceptance_criteria):
            raise PlanValidationError(
                f"invalid plan: subtask '{subtask.id}' has no acceptance criteria "
                f"(no meaningful acceptance evidence)"
            )

    for subtask in graph.subtasks:
        for dep in subtask.depends_on:
            if dep == subtask.id:
                raise PlanValidationError(
                    f"invalid plan: subtask '{subtask.id}' depends on itself"
                )
            if dep not in seen_ids:
                raise PlanValidationError(
                    f"invalid plan: subtask '{subtask.id}' depends on unknown id '{dep}' "
                    f"(forward references must use declared ids)"
                )


class PlannerAgent(BaseAgent):
    role = "planner"

    async def clarify_check(self, goal: str) -> ClarificationCheck:
        return await self._llm.complete_structured(
            ClarificationCheck,
            [
                ChatMessage(role="system", content=CLARIFY_SYSTEM),
                ChatMessage(role="user", content=f"Goal: {goal}"),
            ],
            role=self.role,
            temperature=0.1,
        )

    async def plan(self, goal: str, clarifications: str = "") -> GoalSpec:
        """Emit a normalized GoalSpec wrapping the validated TaskGraph
        (Stage 2 deliverable: risk class, assumptions, acceptance rollup)."""
        effective_goal = goal + (
            f"\n\nOperator clarifications: {clarifications}" if clarifications else ""
        )
        graph = await self._llm.complete_structured(
            TaskGraph,
            [
                ChatMessage(role="system", content=PLANNER_SYSTEM),
                ChatMessage(role="user", content=f"Goal: {effective_goal}"),
            ],
            role=self.role,
            temperature=0.2,
        )
        validate_graph(graph)
        order_subtasks(graph)  # cycle detection; raises PlanValidationError-compatible ValueError

        criteria = [c for s in graph.subtasks for c in s.acceptance_criteria]
        return GoalSpec(
            objective=goal,
            deliverables=[s.title for s in graph.subtasks],
            acceptance=criteria,
            assumptions=["single workspace", "python stdlib unless stated otherwise"],
            non_goals=["modifying protected evaluator files"],
            risk_class="low",
            budget_estimates={"max_llm_calls": 40, "max_fix_iterations": 3},
            task_graph=graph,
        )


def order_subtasks(graph: TaskGraph) -> list[str]:
    """Topological order of subtask ids; raises on dependency cycles."""
    remaining = {s.id: set(s.depends_on) for s in graph.subtasks}
    ordered: list[str] = []
    while remaining:
        ready = [sid for sid, deps in remaining.items() if not deps]
        if not ready:
            involved = ", ".join(sorted(remaining))
            raise PlanValidationError(f"invalid plan: circular dependencies among: {involved}")
        for sid in sorted(ready):
            ordered.append(sid)
            del remaining[sid]
        for deps in remaining.values():
            deps.difference_update(ready)
    return ordered
