"""Per-(role, subtask) conversation sessions.

The whole point of SIA's error-correction loop is that fixes are routed back to the
coder who already has context. Sessions make that possible: the orchestrator keeps
one message history per agent role per subtask and reuses it across fix iterations.
"""

from __future__ import annotations

from sia.schemas import ChatMessage

SessionKey = tuple[str, str]  # (role, subtask_id)


class SessionManager:
    def __init__(self) -> None:
        self._sessions: dict[SessionKey, list[ChatMessage]] = {}

    def get(self, role: str, subtask_id: str, seed: list[ChatMessage] | None = None) -> list[ChatMessage]:
        key: SessionKey = (role, subtask_id)
        if key not in self._sessions:
            self._sessions[key] = list(seed or [])
        return self._sessions[key]

    def append(self, role: str, subtask_id: str, message: ChatMessage) -> None:
        self.get(role, subtask_id).append(message)

    def has(self, role: str, subtask_id: str) -> bool:
        return (role, subtask_id) in self._sessions

    def reset(self, role: str, subtask_id: str, seed: list[ChatMessage] | None = None) -> None:
        self._sessions[(role, subtask_id)] = list(seed or [])
