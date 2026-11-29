"""TeamSpec / RoleBinding contracts (Phase 2 Stage 3 - roles as data).

A TeamSpec fully describes the worker roster and quality policy for a class of
work. The orchestrator INTERPRETS a validated spec; no Python branches per role.

Deterministic validation rejects: unknown personas/tools, duplicate or empty
role ids, empty teams, quality_loop without tester, verify without tester or
without verifier role, unsafe web grants, missing approval gate.
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field, model_validator

ToolName = Literal["write_file", "read_file", "list_files", "run_cmd", "web_search"]
Persona = Literal["coder", "tester", "debugger", "verifier", "researcher", "planner"]


class RoleCaps(BaseModel):
    max_steps: int = 12


class RoleModelOverride(BaseModel):
    provider: str
    model: str
    route: list[str] = Field(default_factory=list)


class RoleBinding(BaseModel):
    id: str                       # instance id used for sessions/work orders
    base: Persona                 # persona prompt from registry
    tools: list[ToolName] = Field(default_factory=lambda: ["read_file", "list_files"])
    sandbox: str = "default"      # profile name (Stage 2 sandbox modes)
    caps: RoleCaps = Field(default_factory=RoleCaps)
    model_override: RoleModelOverride | None = None

    @property
    def has_web(self) -> bool:
        return "web_search" in self.tools


class QualityLoopConfig(BaseModel):
    enabled: bool = True
    max_fix_iterations: int = 3


class GatesConfig(BaseModel):
    approval: bool = True         # human gate stays mandatory (non-negotiable)


class ResearchConfig(BaseModel):
    enabled: bool = False


class TeamSpec(BaseModel):
    name: str
    version: int = 1
    approved: bool = False        # named teams require explicit approval before runs
    auto: bool = False            # auto profile: system picks minimum sufficient workflow
    quality_loop: QualityLoopConfig = Field(default_factory=QualityLoopConfig)
    verify: bool = True
    research: ResearchConfig = Field(default_factory=ResearchConfig)
    gates: GatesConfig = Field(default_factory=GatesConfig)
    roles: list[RoleBinding] = Field(default_factory=list)

    # -- validation ----------------------------------------------------------

    @model_validator(mode="after")
    def _validate(self) -> TeamSpec:
        problems: list[str] = []
        ids = [r.id for r in self.roles]
        if not self.roles:
            problems.append("team has no roles")
        if len(set(ids)) != len(ids):
            dupes = sorted({i for i in ids if ids.count(i) > 1})
            problems.append(f"duplicate role ids: {dupes}")
        for r in self.roles:
            if not r.id.strip():
                problems.append("role with empty id")
            if r.base == "researcher" and not self.research.enabled:
                # researcher persona implies research lane allowed
                self.research.enabled = True
            if "web_search" in r.tools and r.base != "researcher":
                problems.append(
                    f"role '{r.id}': web_search grant is restricted to researchers"
                )
            if r.caps.max_steps < 1:
                problems.append(f"role '{r.id}': max_steps must be >= 1")
        tester = next((r for r in self.roles if r.base == "tester"), None)
        if self.quality_loop.enabled and tester is None:
            problems.append("quality_loop requires a tester role")
        if self.verify and tester is None:
            problems.append("verify requires a tester role")
        if self.verify and next(
                (r for r in self.roles if r.base == "verifier"), None) is None:
            # The quality loop calls phases.verify_phase on every tester pass;
            # a spec that declares verify=True without a verifier role would
            # start workers and only then die at first verification - exactly
            # the "invalid specifications invoke no workers" violation the
            # Stage 3 exit gate forbids.
            problems.append("verify requires a verifier role")
        if not self.gates.approval:
            problems.append("human approval gate cannot be disabled (policy)")
        if any(r.base == "planner" for r in self.roles):
            problems.append("planner is provided by the system and cannot be a team role")
        if problems:
            raise ValueError("invalid team spec: " + "; ".join(problems))
        return self

    # -- lookups ---------------------------------------------------------------

    def role(self, role_id: str) -> RoleBinding | None:
        return next((r for r in self.roles if r.id == role_id), None)

    def first_by_base(self, base: Persona) -> RoleBinding | None:
        return next((r for r in self.roles if r.base == base), None)

    def coder_roles(self) -> list[RoleBinding]:
        return [r for r in self.roles if r.base in ("coder", "researcher")]


class PlanningOutput(BaseModel):
    """Structured wrapper so the planner can ask questions OR plan."""

    needs_clarification: bool = False
    questions: list[str] = Field(default_factory=list)
    graph_data: dict[str, Any] | None = None
