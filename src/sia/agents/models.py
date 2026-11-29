"""Pydantic contracts for the agent <-> executor action protocol."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field


class ToolCall(BaseModel):
    # Tool names are open-ended: the executor owns permission (grants +
    # typed denials) and existence ("unknown tool"). Hard-coding the tool
    # universe here would block domain plugins from defining their own tools.
    name: str
    args: dict[str, Any] = Field(default_factory=dict)


class AgentAction(BaseModel):
    """One decision step of an agent: either call a tool or declare completion."""

    thought: str = ""
    tool: ToolCall | None = None
    done: bool = False
    summary: str = ""
