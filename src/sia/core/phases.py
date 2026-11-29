"""Quality/research phases executed by generic agents (Stage 3 generalist runtime).

These are the former TesterAgent/DebuggerAgent/VerifierAgent/ResearcherAgent
method bodies, converted to functions over (agent, runtime) so that worker
behavior is fully determined by RoleBinding data + persona prompts.
"""

from __future__ import annotations

from typing import Any

from sia.core.runtime import TeamRuntime
from sia.schemas import FixProposal, Subtask, TestReport, Verdict


async def research_phase(
    runtime: TeamRuntime,
    *,
    subtask: Subtask,
    run_id: str,
    emitter: Any,
    attempt_step_gate: Any = None,
) -> str:
    agent = runtime.make_agent("researcher", emitter)
    prompt = (
        f"Research task {subtask.id}: {subtask.title}\n"
        f"Description: {subtask.description or '(none)'}\n\n"
        "Acceptance criteria:\n"
        + "\n".join(f"- {c}" for c in subtask.acceptance_criteria or [])
    )
    result = await agent.run_task(
        runtime.persona_system("researcher", runtime.executor_for(
            runtime.binding_for("researcher")  # type: ignore[arg-type]
        ).specs),
        prompt,
        llm_role=runtime.llm_role("researcher"),
        run_id=run_id,
        subtask_id=subtask.id,
        skills_context=runtime.skills_context("researcher")
        )
    return str(result)


def _criteria_block(subtask: Subtask) -> str:
    return "\n".join(f"- {c}" for c in subtask.acceptance_criteria or []) or "- (none specified)"


async def test_phase(
    runtime: TeamRuntime,
    *,
    subtask: Subtask,
    run_id: str,
    previous_failures: str,
    coder_claim: str,
    human_requests: str,
    iteration: int,
    emitter: Any,
    step_checkpoint: Any = None,
) -> TestReport:
    agent = runtime.make_agent("tester", emitter)
    prompt = (
        f"Subtask {subtask.id}: {subtask.title}\n"
        f"Description: {subtask.description or '(none)'}\n\n"
        f"Acceptance criteria:\n{_criteria_block(subtask)}\n\n"
        f"Coder's claim: {coder_claim or 'the work is complete.'}"
    )
    if human_requests:
        prompt += (
            "\n\nIMPORTANT - the human requested these changes AFTER the original "
            "criteria were written. Treat them as ADDITIONAL acceptance criteria "
            "(they override any conflicting original criterion):\n" + human_requests
        )
    if previous_failures:
        prompt += (
            "\n\nA previous round failed. Verify these specific problems are now fixed:\n"
            f"{previous_failures}"
        )
    result = await agent.run_task(
        runtime.persona_system("tester", runtime.executor_for(
            runtime.binding_for("tester")  # type: ignore[arg-type]
        ).specs),
        prompt,
        llm_role=runtime.llm_role("tester"),
        run_id=run_id,
        subtask_id=subtask.id,
        final_schema=TestReport,
        skills_context=runtime.skills_context("tester"),
    )
    assert isinstance(result, TestReport)
    return result


async def diagnose_phase(
    runtime: TeamRuntime,
    *,
    subtask: Subtask,
    evidence: TestReport,
    run_id: str,
    emitter: Any,
    step_checkpoint: Any = None,
) -> FixProposal:
    agent = runtime.make_agent("debugger", emitter)
    bugs_text = "\n".join(
        f"- {b.title}: {b.details}"
        + (f" (failing: {b.failing_command})" if b.failing_command else "")
        for b in evidence.bugs
    ) or f"- {evidence.summary}"
    prompt = (
        f"The tester rejected subtask {subtask.id} ({subtask.title}).\n"
        f"Acceptance criteria:\n{_criteria_block(subtask)}\n\n"
        f"Bug reports:\n{bugs_text}\n\n"
        "Investigate the workspace code, find the root cause, then produce a FixProposal."
    )
    result = await agent.run_task(
        runtime.persona_system("debugger", runtime.executor_for(
            runtime.binding_for("debugger")  # type: ignore[arg-type]
        ).specs),
        prompt,
        llm_role=runtime.llm_role("debugger"),
        run_id=run_id,
        subtask_id=subtask.id,
        final_schema=FixProposal,
        skills_context=runtime.skills_context("debugger"),
    )
    assert isinstance(result, FixProposal)
    return result


async def verify_phase(
    runtime: TeamRuntime,
    *,
    subtask: Subtask,
    run_id: str,
    test_summary: str,
    human_requests: str,
    emitter: Any,
    step_checkpoint: Any = None,
) -> Verdict:
    agent = runtime.make_agent("verifier", emitter)
    prompt = (
        f"Subtask {subtask.id}: {subtask.title}\n"
        f"Description: {subtask.description or '(none)'}\n\n"
        f"Acceptance criteria (verify each one):\n{_criteria_block(subtask)}\n"
        f"Tester's last report: {test_summary or '(no summary)'}"
    )
    if human_requests:
        prompt += (
            "\nIMPORTANT - the human requested these changes AFTER the original "
            "criteria. Treat them as ADDITIONAL acceptance criteria (they override "
            "any conflicting original criterion):\n" + human_requests
        )
    result = await agent.run_task(
        runtime.persona_system("verifier", runtime.executor_for(
            runtime.binding_for("verifier")  # type: ignore[arg-type]
        ).specs),
        prompt,
        llm_role=runtime.llm_role("verifier"),
        run_id=run_id,
        subtask_id=subtask.id,
        final_schema=Verdict,
        skills_context=runtime.skills_context("verifier"),
    )
    assert isinstance(result, Verdict)
    return result
