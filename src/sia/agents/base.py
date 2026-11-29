"""BaseAgent: structured action loop over LLM + sandbox tools.

The protocol deliberately uses JSON-in-prompt instead of native function calling so
that weak/free models (Ollama local, Zen free tier) behave uniformly across providers.

Histories are caller-owned lists of ChatMessage so the orchestrator can keep a
session per (role, subtask) and route follow-up work back into the same context.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Awaitable, Callable
from typing import Any

from pydantic import BaseModel

from sia.agents.models import AgentAction
from sia.llm.client import LLMClient, StructuredOutputError
from sia.schemas import ChatMessage
from sia.tools import ToolExecutor

Emitter = Callable[[str, dict[str, Any]], Awaitable[None]]


async def _noop_emitter(event_type: str, *args: Any, **kwargs: Any) -> None:
    return None


class AgentLoopExhausted(RuntimeError):
    pass


class BaseAgent:
    role = "base"

    def __init__(
        self,
        llm: LLMClient,
        tools: ToolExecutor,
        *,
        emitter: Emitter | None = None,
        max_steps: int = 12,
        step_checkpoint: Callable[[int], Awaitable[None]] | None = None,
    ) -> None:
        self._llm = llm
        self._tools = tools
        self._emit = emitter or _noop_emitter
        self.max_steps = max_steps
        # Optional cooperative pause/cancel hook invoked between action steps so
        # operator pauses take effect within seconds instead of at phase borders.
        self._step_checkpoint = step_checkpoint

    async def decide(self, history: list[ChatMessage], llm_role: str) -> AgentAction:
        return await self._llm.complete_structured(AgentAction, history, role=llm_role)

    async def run_loop(
        self,
        history: list[ChatMessage],
        *,
        llm_role: str | None = None,
        run_id: str = "",
        subtask_id: str = "",
        final_schema: type[BaseModel] | None = None,
    ) -> str | BaseModel:
        """Run the action loop against an existing history (mutated in place).

        If final_schema is given, one extra structured call turns the full working
        history into a typed report after the agent declares done.
        """
        role_name = llm_role or self.role
        duplicate_streak = 0
        last_call: tuple[str, str] | None = None
        no_tool_streak = 0
        format_failures = 0
        self.last_steps = 0
        for step in range(1, self.max_steps + 1):
            self.last_steps = step
            if self._step_checkpoint is not None:
                await self._step_checkpoint(step)
            try:
                action = await self.decide(history, role_name)
            except StructuredOutputError as err:
                format_failures += 1
                if format_failures >= 3:
                    await self._emit(
                        "agent.stalled",
                        run_id=run_id,
                        subtask_id=subtask_id,
                        work_order_id=subtask_id or None,
                        agent=self.role,
                        steps_without_progress=format_failures,
                    )
                    return f"(stalled: could not produce valid action JSON after {format_failures} attempts: {err})"
                history.append(
                    ChatMessage(
                        role="user",
                        content=(
                            "ERROR: your last reply was not valid JSON for the action schema. "
                            "Reply again with ONLY one JSON object, exactly one of:\n"
                            '{"thought": "...", "tool": {"name": "run_cmd", "args": {"cmd": "python main.py"}}}\n'
                            '{"thought": "...", "done": true, "summary": "..."}'
                        ),
                    )
                )
                continue
            format_failures = 0
            await self._emit(
                "agent.action",
                run_id=run_id,
                subtask_id=subtask_id,
                work_order_id=subtask_id or None,
                agent=self.role,
                step=step,
                thought=action.thought,
                tool=action.tool.model_dump() if action.tool else None,
                done=action.done,
            )
            history.append(
                ChatMessage(role="assistant", content=json.dumps(action.model_dump(exclude_none=True)))
            )
            if action.done:
                if final_schema is None:
                    return action.summary or "(no summary)"
                return await self._llm.complete_structured(
                    final_schema,
                    history
                    + [
                        ChatMessage(
                            role="user",
                            content=(
                                "Based on everything above, produce the final report now. "
                                "Judge honestly; failed verifications belong in bugs."
                            ),
                        )
                    ],
                    role=role_name,
                )
            if action.tool is None:
                no_tool_streak += 1
                result = (
                    "ERROR: your reply had neither a tool nor done=true. Reply with ONLY a JSON "
                    "object in exactly one of these shapes:\n"
                    '1) Call a tool: {"thought": "...", "tool": {"name": "run_cmd", "args": {"cmd": "python main.py"}}}\n'
                    '2) Finish: {"thought": "...", "done": true, "summary": "what you accomplished"}'
                )
                if no_tool_streak >= 3:
                    await self._emit(
                        "agent.stalled",
                        run_id=run_id,
                        subtask_id=subtask_id,
                        work_order_id=subtask_id or None,
                        agent=self.role,
                        steps_without_progress=no_tool_streak,
                    )
                    return f"(stalled without explicit completion; last thought: {action.thought})"
            else:
                no_tool_streak = 0
                tool_result = await self._tools.execute(
                    action.tool.name, action.tool.args, request_id=uuid.uuid4().hex
                )
                await self._emit(
                    "tool.result",
                    run_id=run_id,
                    subtask_id=subtask_id,
                    work_order_id=subtask_id or None,
                    agent=self.role,
                    step=step,
                    tool=action.tool.name,
                    **tool_result.to_event(),
                )
                result = tool_result.render_for_model()
                current = (action.tool.name, json.dumps(action.tool.args, sort_keys=True))
                duplicate_streak = duplicate_streak + 1 if current == last_call else 0
                last_call = current
                if duplicate_streak >= 2:
                    result += (
                        "\n\nSYSTEM NOTE: you have repeated this exact call and got the same "
                        "result. Repeating it again is forbidden. Decide from the information "
                        "you already have; if the work satisfies the criteria, set done=true."
                    )
            history.append(ChatMessage(role="user", content=f"Tool result:\n{result}"))
        raise AgentLoopExhausted(f"{self.role} exceeded {self.max_steps} steps")

    async def run_task(
        self,
        system_prompt: str,
        task_prompt: str,
        *,
        llm_role: str | None = None,
        run_id: str = "",
        subtask_id: str = "",
        final_schema: type[BaseModel] | None = None,
        skills_context: str = "",
    ) -> str | BaseModel:
        """One-shot task with a fresh session. Use run_loop for resumable sessions."""
        history: list[ChatMessage] = [
            ChatMessage(role="system", content=system_prompt),
        ]
        if skills_context.strip():
            history.append(
                ChatMessage(
                    role="system",
                    content=(
                        "Playbooks learned from previous runs - apply them when relevant:\n"
                        + skills_context
                    ),
                )
            )
        history.append(ChatMessage(role="user", content=task_prompt))
        return await self.run_loop(
            history,
            llm_role=llm_role,
            run_id=run_id,
            subtask_id=subtask_id,
            final_schema=final_schema,
        )
