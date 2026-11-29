"""DB-backed session persistence keyed by the four-part execution identity.

(org_id, run_id, agent_instance, work_order_id, attempt_id)

In Phase 2A: org_id is the constant "default", agent_instance is the agent role,
work_order_id is the subtask id, attempt_id is 0 (fix rounds share one attempt).
The mapping gives every durable record the right identity shape today so Stage 3's
real instance registry slots in without another migration.

Write-through happens at flush() checkpoints (after each agent phase), so a server
restart loses at most the current step - never completed reasoning turns.
"""

from __future__ import annotations

from functools import lru_cache

from sia.core.redaction import Redactor, default_redactor
from sia.core.store import Store
from sia.schemas import ChatMessage

Key = tuple[str, str]  # (agent_instance, work_order_id)


@lru_cache(maxsize=1)
def _persistence_redactor() -> Redactor:
    """Redaction-before-persistence for session rows (plan WS1/WS2).

    The event log masks payloads before they touch disk; the durable
    ``sessions`` table must satisfy the same guarantee - a secret that
    reached live context must not also land verbatim in Postgres.
    """
    return default_redactor()


class DbSessionManager:
    def __init__(
        self,
        store: Store,
        *,
        org_id: str = "default",
        run_id: str = "",
        redactor: Redactor | None = None,
    ) -> None:
        self._store = store
        self.org_id = org_id
        self.run_id = run_id
        self._redactor = redactor or _persistence_redactor()
        self._sessions: dict[Key, list[ChatMessage]] = {}
        self._persisted_count: dict[Key, int] = {}

    async def preload(self, agent_instance: str, work_order_id: str) -> bool:
        """Load an existing session from the database. Returns True if found."""
        # attempt receive a *bounded recovery packet* — not unlimited chat history.
        # preload() replays the entire stored session verbatim, so the packet
        # semantics (work order + latest artifact + failure evidence + attempted
        # approaches, capped) are unimplemented. Also note attempt_id is collapsed
        # to "fix rounds share attempt 0" — real per-attempt identity lands in Stage 3.
        key: Key = (agent_instance, work_order_id)
        if key in self._sessions:
            return True
        rows = await self._store.load_session(
            org_id=self.org_id,
            run_id=self.run_id,
            agent_instance=agent_instance,
            work_order_id=work_order_id,
        )
        if not rows:
            return False
        self._sessions[key] = [ChatMessage(role=r, content=c) for r, c in rows]
        self._persisted_count[key] = len(rows)
        return True

    def get(
        self,
        role: str,
        subtask_id: str,
        seed: list[ChatMessage] | None = None,
    ) -> list[ChatMessage]:
        key: Key = (role, subtask_id)
        if key not in self._sessions:
            self._sessions[key] = list(seed or [])
            self._persisted_count.setdefault(key, 0)
        return self._sessions[key]

    def append(self, role: str, subtask_id: str, message: ChatMessage) -> None:
        self.get(role, subtask_id).append(message)

    def has(self, role: str, subtask_id: str) -> bool:
        return (role, subtask_id) in self._sessions

    async def load_messages(
        self, role: str, subtask_id: str
    ) -> list[ChatMessage] | None:
        """Load persisted messages WITHOUT touching in-memory state.

        Returns None when no session exists in the database."""
        key: Key = (role, subtask_id)
        if key in self._sessions:
            return self._sessions[key]
        rows = await self._store.load_session(
            org_id=self.org_id,
            run_id=self.run_id,
            agent_instance=role,
            work_order_id=subtask_id,
        )
        if not rows:
            return None
        return [ChatMessage(role=r, content=c) for r, c in rows]

    def adopt(
        self, role: str, subtask_id: str, messages: list[ChatMessage]
    ) -> list[ChatMessage]:
        """Adopt externally loaded messages as the live session."""
        key: Key = (role, subtask_id)
        self._sessions[key] = messages
        self._persisted_count[key] = len(messages)
        return messages

    async def flush(self) -> int:
        """Persist any messages not yet written. Returns number stored.

        Message content is redacted at the persistence boundary: the raw
        live context stays in memory for the running worker, but durable
        rows only ever receive the masked view.
        """
        stored = 0
        for key, messages in self._sessions.items():
            agent_instance, work_order_id = key
            already = self._persisted_count.get(key, 0)
            new = [
                (m.role, self._redactor.redact_text(m.content))
                for m in messages[already:]
            ]
            if not new:
                continue
            await self._store.append_session_messages(
                org_id=self.org_id,
                run_id=self.run_id,
                agent_instance=agent_instance,
                work_order_id=work_order_id,
                messages=new,
            )
            self._persisted_count[key] = len(messages)
            stored += len(new)
        return stored

    # -- bounded recovery packet (Stage 2 / spec lines ~441-442) -----------------

    def build_recovery_packet(
        self,
        agent_instance: str,
        work_order_id: str,
        *,
        max_chars: int = 4000,
        max_tail_messages: int = 8,
    ) -> dict:
        """Bounded summary for a replacement worker.

        Returns a capped packet (work order + attempted approaches from the tail
        + current state), NEVER the full history. ``truncated`` reports whether
        older context was dropped.
        """
        key: Key = (agent_instance, work_order_id)
        messages = self._sessions.get(key) or []

        total = len(messages)
        tail = messages[-max_tail_messages:] if max_tail_messages > 0 else []
        truncated = total > len(tail)

        approaches: list[str] = []
        latest_evidence = ""
        for msg in reversed(messages):
            content_l = msg.content[:400]
            if msg.role == "assistant" and '"done": true' in msg.content.lower():
                continue
            if msg.role == "user" and "Tool result:" in msg.content:
                if len(latest_evidence) < 300:
                    latest_evidence = msg.content.replace("Tool result:\n", "")[:300]
                continue
            if msg.role == "assistant" and '"thought"' in msg.content and len(approaches) < 5:
                approaches.append(content_l)

        header_lines = [
            f"WORK ORDER: {work_order_id}",
            f"AGENT INSTANCE: {agent_instance}",
            "STATE: a previous worker was replaced mid-task; continue its work.",
            "",
            "ATTEMPTED APPROACHES (most recent last):",
        ]
        body = "\n".join(header_lines + [f"- {a}" for a in reversed(approaches)])
        if latest_evidence:
            body += f"\n\nLATEST TOOL EVIDENCE (excerpt):\n{latest_evidence}"
        if truncated:
            body += (
                f"\n\n[{total - len(tail)} earlier message(s) omitted; "
                "inspect workspace files directly for ground truth.]"
            )

        if len(body) > max_chars:
            body = body[:max_chars] + "\n...[packet truncated]"
        return {
            "packet": body,
            "truncated": truncated,
            "source_messages": total,
            "max_chars": max_chars,
        }

    async def preload_as_recovery_packet(
        self,
        agent_instance: str,
        work_order_id: str,
        *,
        system_seed: ChatMessage | None = None,
        task_seed: ChatMessage | None = None,
    ) -> list[ChatMessage]:
        """Replacement-worker entry point: never replays the full session.

        If a persisted session exists it is collapsed into the bounded recovery
        packet; otherwise the provided seeds initialize an empty session.
        """
        key: Key = (agent_instance, work_order_id)
        rows = await self._store.load_session(
            org_id=self.org_id,
            run_id=self.run_id,
            agent_instance=agent_instance,
            work_order_id=work_order_id,
        )
        if not rows:
            seed = ([system_seed] if system_seed else []) + ([task_seed] if task_seed else [])
            self._sessions[key] = list(seed)
            self._persisted_count[key] = len(self._sessions[key])
            return self._sessions[key]

        packet_info = self.build_recovery_packet(agent_instance, work_order_id)
        recovery_user = ChatMessage(
            role="user",
            content=(
                "RECOVERY PACKET - you are replacing a previous worker.\n\n"
                + packet_info["packet"]
            ),
        )
        history: list[ChatMessage] = []
        if system_seed is not None:
            history.append(system_seed)
        history.append(recovery_user)
        if task_seed is not None:
            history.append(task_seed)
        self._sessions[key] = history
        self._persisted_count[key] = len(history)
        return history
