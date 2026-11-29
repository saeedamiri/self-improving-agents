"""Generalist team runtime (Phase 2 Stage 3): specs in, workers out.

A validated TeamSpec fully determines worker personas, tool bundles, step caps,
model overrides and quality policy. The runtime resolves bindings and executes
quality-loop PHASES; the orchestrator owns loop policy. No Python branches per
role remain: specialization = capability bundle, not persona code.
"""

from __future__ import annotations

import json
from typing import Any

from sia.agents.base import BaseAgent
from sia.agents.prompts import (
    CODER_SYSTEM,
    DEBUGGER_SYSTEM,
    RESEARCHER_SYSTEM,
    SUBTASK_PROMPT,
    TESTER_SYSTEM,
    VERIFIER_SYSTEM,
)
from sia.config import Settings
from sia.core.context import compile_context
from sia.llm.client import StructuredOutputError
from sia.schemas import (
    FixProposal,
    Subtask,
    TestReport,
    Verdict,
)
from sia.schemas.team import RoleBinding, TeamSpec
from sia.tools import ToolExecutor

_PERSONA_PROMPTS = {
    "coder": CODER_SYSTEM,
    "tester": TESTER_SYSTEM,
    "debugger": DEBUGGER_SYSTEM,
    "verifier": VERIFIER_SYSTEM,
    "researcher": RESEARCHER_SYSTEM,
}


def persona_system(base: str, tool_specs: str) -> str:
    template = _PERSONA_PROMPTS.get(base)
    if template is None:
        raise ValueError(f"unknown persona '{base}'")
    return template.format(tool_specs=tool_specs)


def build_subtask_prompt(subtask, files: list[str]) -> str:
    criteria = "\n".join(f"- {c}" for c in subtask.acceptance_criteria) or "- (none specified)"
    return SUBTASK_PROMPT.format(
        subtask_id=subtask.id,
        title=subtask.title,
        description=subtask.description or "(none)",
        criteria=criteria,
        files=", ".join(files) if files else "(workspace is empty)",
    )


class TeamRuntime:
    """Resolves RoleBindings into executable workers for one run."""

    def __init__(
        self,
        spec: TeamSpec,
        *,
        llm: Any,
        settings: Settings,
        sandbox: Any,
        store: Any = None,
        run_id: str = "",
        protected_paths: list[str] | None = None,
        skills_library: Any = None,
        step_gate: Any = None,
    ) -> None:
        self.spec = spec
        self.llm = llm
        self.settings = settings
        self.sandbox = sandbox
        self.store = store
        self.run_id = run_id
        self.protected_paths = protected_paths or []
        self.skills_library = skills_library
        self.step_gate = step_gate
        self._sessions = None  # set via set_sessions()
        self._executors: dict[str, ToolExecutor] = {}
        self._register_model_overrides()

    def set_sessions(self, sessions) -> None:
        self._sessions = sessions

    # -- model overrides -----------------------------------------------------

    def _register_model_overrides(self) -> None:
        """Per-role provider/model overrides flow through the settings role map."""
        roles = self.settings.roles
        for binding in self.spec.roles:
            if binding.model_override is not None:
                roles[binding.id] = binding.model_override.model_copy(deep=True)

    # -- resolution -----------------------------------------------------------

    def resolve_binding(self, assigned_role: str) -> tuple[RoleBinding | None, str]:
        exact = self.spec.role(assigned_role)
        if exact is not None:
            return exact, exact.base
        by_base = self.spec.first_by_base(assigned_role)  # type: ignore[arg-type]
        if by_base is not None:
            return by_base, by_base.base
        coders = [r for r in self.spec.roles if r.base == "coder"]
        if coders:
            return coders[0], "coder"
        return (self.spec.roles[0] if self.spec.roles else None), "coder"

    def binding_for(self, base_or_id: str) -> RoleBinding | None:
        b = self.spec.role(base_or_id)
        if b is not None:
            return b
        return self.spec.first_by_base(base_or_id)  # type: ignore[arg-type]

    def specs_for(self, base_or_id: str) -> str:
        binding = self.binding_for(base_or_id)
        assert binding is not None, f"no role '{base_or_id}' in team"
        return self.executor_for(binding).specs

    def persona_system(self, base: str, tool_specs: str) -> str:
        template = _PERSONA_PROMPTS.get(base)
        if template is None:
            raise ValueError(f"unknown persona '{base}'")
        return template.format(tool_specs=tool_specs)

    def tester_binding(self) -> RoleBinding | None:
        return self.binding_for("tester")

    def verifier_binding(self) -> RoleBinding | None:
        return self.binding_for("verifier")

    def debugger_binding(self) -> RoleBinding | None:
        return self.binding_for("debugger")

    def coder_binding(self) -> RoleBinding | None:
        return self.binding_for("coder")

    # -- executors / agents ------------------------------------------------------

    def executor_for(self, binding: RoleBinding) -> ToolExecutor:
        key = f"{binding.id}:{','.join(binding.tools)}"
        if key not in self._executors:
            self._executors[key] = ToolExecutor(
                self.sandbox,
                allow_web=binding.has_web,
                protected_paths=self.protected_paths,
                invocation_store=(
                    self.store if hasattr(self.store, "record_invocation") else None
                ),
                run_id=self.run_id,
            )
        return self._executors[key]

    def make_agent(self, base_or_id: str, emitter: Any) -> BaseAgent:
        binding = self.binding_for(base_or_id)
        if binding is None:
            raise ValueError(f"team '{self.spec.name}' has no role for '{base_or_id}'")
        tools = self.executor_for(binding)
        return BaseAgent(
            self.llm,
            tools,
            emitter=emitter,
            max_steps=binding.caps.max_steps,
            step_checkpoint=self.step_gate,
        )

    def llm_role(self, base_or_id: str) -> str:
        binding = self.binding_for(base_or_id)
        if binding is not None and binding.model_override is not None:
            return binding.id
        return base_or_id

    def skills_context(self, base: str) -> str:
        lib = self.skills_library
        return lib.context_for_role(base) if lib else ""

    # -- compiled context ------------------------------------------------------

    def compile_coder_context(
        self,
        *,
        goal: str,
        subtask: Subtask,
        workspace_files: list[str],
        human_requests: str,
    ) -> str:
        binding = self.coder_binding()
        approved_skills = self.skills_context(binding.base if binding else "coder")
        compiled = compile_context(
            goal=goal,
            work_order_title=subtask.title,
            work_order_description=subtask.description,
            acceptance_criteria=subtask.acceptance_criteria,
            repo_files=workspace_files or [],
            approved_skills=approved_skills,
            human_requests=human_requests,
        )
        return compiled.text

    # -- quality phases (spec-parameterized) ---------------------------------------

    async def coder_build(
        self,
        *,
        subtask: Subtask,
        goal: str,
        workspace_files: list[str],
        history: list,
        human_requests: str,
        run_id: str,
        emitter: Any,
    ) -> str:
        binding = self.coder_binding()
        assert binding is not None, "team has no coder"
        seed = [
            ChatMessageLike(role="system", content=persona_system(
                binding.base, self.executor_for(binding).specs)),
            ChatMessageLike(role="system", content=(
                "COMPILED CONTEXT - your authoritative working set:\n"
                + self.compile_coder_context(
                    goal=goal, subtask=subtask,
                    workspace_files=workspace_files,
                    human_requests=human_requests,
                )
            )),
            ChatMessageLike(role="user", content=build_subtask_prompt(subtask, [])),
        ]
        history.extend(seed[len(history):])
        agent = self.make_agent("coder", emitter)
        claim = await agent.run_loop(
            history,
            llm_role=self.llm_role("coder"),
            run_id=run_id,
            subtask_id=subtask.id,
        )
        return str(claim)

    async def continue_coder_fix(
        self, *, subtask: Subtask, history: list, fix_request_text: str,
        run_id: str, emitter: Any,
    ) -> str:
        history.append(ChatMessageLike(role="user", content=fix_request_text))
        agent = self.make_agent("coder", emitter)
        claim = await agent.run_loop(
            history,
            llm_role=self.llm_role("coder"),
            run_id=run_id,
            subtask_id=subtask.id,
        )
        return str(claim)

    async def test_phase(
        self, subtask: Subtask, *, run_id: str, previous_failures: str,
        coder_claim: str, human_requests: str, iteration: int, emitter: Any,
        history: list | None = None,
    ) -> TestReport:
        binding = self.tester_binding()
        assert binding is not None, "quality_loop requires a tester role"
        agent = self.make_agent("tester", emitter)
        prompt = (
            f"Subtask {subtask.id}: {subtask.title}\n"
            f"Description: {subtask.description or '(none)'}\n\n"
            f"Acceptance criteria:\n"
            + "\n".join(f"- {c}" for c in subtask.acceptance_criteria or [])
            + f"\n\nCoder's claim: {coder_claim or 'the work is complete.'}"
        )
        if human_requests:
            prompt += (
                "\n\nIMPORTANT - the human requested these changes AFTER the original "
                "criteria. Treat them as ADDITIONAL acceptance criteria (they override "
                "any conflicting original criterion):\n" + human_requests
            )
        result = await agent.run_task(
            persona_system(binding.base, self.executor_for(binding).specs),
            prompt,
            llm_role=self.llm_role("tester"),
            run_id=run_id,
            subtask_id=subtask.id,
            final_schema=TestReport,
            skills_context=self.skills_context("tester"),
        )
        assert isinstance(result, TestReport)
        return result

    async def diagnose_phase(
        self, subtask: Subtask, evidence: TestReport, *, run_id: str, emitter: Any,
    ) -> FixProposal:
        binding = self.debugger_binding()
        assert binding is not None, "quality_loop requires a debugger role"
        bugs_text = "\n".join(
            f"- {b.title}: {b.details}" + (f" (failing: {b.failing_command})" if b.failing_command else "")
            for b in evidence.bugs
        ) or f"- {evidence.summary}"
        prompt = (
            f"The tester rejected subtask {subtask.id} ({subtask.title}).\n"
            f"Acceptance criteria:\n"
            + "\n".join(f"- {c}" for c in subtask.acceptance_criteria or [])
            + f"\n\nBug reports:\n{bugs_text}\n\n"
            "Investigate the workspace code, find the root cause, then produce a FixProposal."
        )
        result = await agent_run_final(
            self.make_agent("debugger", emitter),
            persona_system(binding.base, self.executor_for(binding).specs),
            prompt,
            FixProposal,
            llm_role=self.llm_role("debugger"),
            run_id=run_id,
            subtask_id=subtask.id,
            skills_context=self.skills_context("debugger"),
        )
        assert isinstance(result, FixProposal)
        return result

    async def verify_phase(
        self, subtask: Subtask, *, run_id: str, test_summary: str,
        human_requests: str, emitter: Any,
    ) -> Verdict:
        binding = self.verifier_binding()
        assert binding is not None, "verify requires a verifier role"
        prompt = (
            f"Subtask {subtask.id}: {subtask.title}\n"
            f"Description: {subtask.description or '(none)'}\n\n"
            f"Acceptance criteria (verify each one):\n"
            + "\n".join(f"- {c}" for c in subtask.acceptance_criteria or [])
            + f"\nTester's last report: {test_summary or '(no summary)'}"
        )
        if human_requests:
            prompt += (
                "\nIMPORTANT - the human requested these changes AFTER the original "
                "criteria. Treat them as ADDITIONAL acceptance criteria (they override "
                "any conflicting original criterion):\n" + human_requests
            )
        result = await agent_run_final(
            self.make_agent("verifier", emitter),
            persona_system(binding.base, self.executor_for(binding).specs),
            prompt,
            Verdict,
            llm_role=self.llm_role("verifier"),
            run_id=run_id,
            subtask_id=subtask.id,
            skills_context=self.skills_context("verifier"),
        )
        assert isinstance(result, Verdict)
        return result


async def agent_run_final(
    agent: BaseAgent,
    system_prompt: str,
    task_prompt: str,
    schema: type,
    *,
    llm_role: str,
    run_id: str,
    subtask_id: str,
    skills_context: str = "",
):
    """One-shot task whose working history collapses into a typed report."""
    return await agent.run_task(
        system_prompt,
        task_prompt,
        llm_role=llm_role,
        run_id=run_id,
        subtask_id=subtask_id,
        final_schema=schema,
        skills_context=skills_context,
    )


# -- chat message shim -------------------------------------------------------------

try:
    from sia.schemas import ChatMessage as ChatMessageLike
except ImportError:  # pragma: no cover
    class ChatMessageLike:  # type: ignore[no-redef]
        def __init__(self, role: str, content: str) -> None:
            self.role = role
            self.content = content


# -- JSON helper kept for callers that serialize specs ------------------------------

def spec_to_json(spec: TeamSpec) -> str:
    return json.dumps(spec.model_dump(mode="json"), ensure_ascii=False, indent=2)


# -- structured-output error re-export for orchestrator convenience -----------------

_ = StructuredOutputError  # re-exported symbol used by orchestrator imports
