"""SkillManager: distills a finished run into proposed playbook updates.

The manager sees a compact digest of the run (goal, outcome, bugs/fix rounds,
human feedback) and proposes 0..2 reusable playbooks. Proposals NEVER touch the
library directly - humans approve them via the dashboard/API (anti-degradation gate).
"""

from __future__ import annotations

from pydantic import BaseModel, Field

from sia.agents.base import BaseAgent
from sia.schemas import ChatMessage

SKILL_PROPOSAL_SYSTEM = """You are the Skill Manager of an autonomous coding team.
After each run you decide whether the team learned something worth persisting as a
playbook - a short, concrete, reusable guide that will make the NEXT run better.

Rules:
- Playbooks must capture REUSABLE lessons (pitfalls, verification tricks, planning
  patterns), not task-specific details.
- Maximum 2 playbooks per run. Prefer zero over noise: if nothing generalizable
  happened, propose none (should_learn=false).
- Each playbook: markdown, under ~50 lines, imperative tone, concrete steps.
- role: which agent should read it ("coder", "tester", "verifier", "planner",
  "debugger", or "general" for all).
- If updating an existing playbook, set action="update" and existing_name.
"""


class ProposedSkill(BaseModel):
    action: str = "create"  # create | update
    existing_name: str = ""
    name: str
    role: str = "general"
    tags: list[str] = Field(default_factory=list)
    content: str


class SkillProposal(BaseModel):
    should_learn: bool
    rationale: str = ""
    skills: list[ProposedSkill] = Field(default_factory=list)


def build_run_digest(digest: dict) -> str:
    lines = [
        f"Goal: {digest.get('goal', '')}",
        f"Outcome: {digest.get('status', '')}",
        f"Test rounds total: {digest.get('test_rounds', 0)}",
        f"Bugs found: {digest.get('bugs_found', 0)}",
        f"Fix proposals applied: {digest.get('fixes_applied', 0)}",
    ]
    if digest.get("human_feedback"):
        lines.append(f"Human feedback during review: {digest['human_feedback']}")
    if digest.get("failures"):
        lines.append("Notable failures:")
        lines.extend(f"- {f}" for f in digest["failures"][:5])
    if digest.get("subtask_summaries"):
        lines.append("Subtask summaries:")
        lines.extend(f"- {s}" for s in digest["subtask_summaries"][:5])
    return "\n".join(lines)


class SkillManagerAgent(BaseAgent):
    role = "skill_manager"

    async def propose(self, run_digest: dict) -> SkillProposal:
        """Single structured LLM call - no tools, no action loop."""
        result = await self._llm.complete_structured(
            SkillProposal,
            [
                ChatMessage(role="system", content=SKILL_PROPOSAL_SYSTEM),
                ChatMessage(role="user", content="Run digest:\n" + build_run_digest(run_digest)),
            ],
            role=self.role,
            temperature=0.2,
        )
        return result
