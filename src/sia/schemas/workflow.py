"""WorkflowSpec: typed DAG of work orders with parallel lanes and gates.

A WorkflowSpec replaces the flat subtask list when a run needs parallel
execution, research fan-out, integration nodes, or conditional transitions.
The orchestrator compiles it into concurrent work orders executed by the
generic DAG scheduler under concurrency/time/cost limits.

Node types:
  agent      - one worker (coder/tester/verifier/researcher) processes it
  integration- deterministic merge of upstream outputs + whole-product checks
               (backed by sia.core.git_services when a git workspace is used)
  human_gate - parks the workflow until an operator decision arrives via
               DAGScheduler.resolve_gate(); never runs through the worker
  fan_out    - one producer whose completed output feeds multiple dependents;
               records its downstream targets in outputs["fanout_targets"]
  fan_in     - merge point that retains upstream provenance in
               outputs["inputs"] (status/summary of every dependency)

Bounded failure loops: each node carries a retry_budget (overridable per node
via budget_overrides["retry_budget"]); the scheduler re-runs a failed attempt
at most that many times before recording a typed failure.

Budgets: budget_overrides supports "timeout_seconds" (per-node time limit,
overrides concurrency.node_timeout_seconds) and "retry_budget". Both are
enforced by the scheduler (see DAGScheduler._run_one).
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import AliasChoices, BaseModel, Field, model_validator

NodeType = Literal["agent", "integration", "human_gate", "fan_out", "fan_in"]
# Personas are open-ended: Stage 3 configurable teams bind arbitrary role ids,
# so the vocabulary here only fixes the default, not the set.
AgentPersona = str


class WorkflowNode(BaseModel):
    id: str
    # `ntype` accepted as a spelling variant of `type`.
    type: NodeType = Field(
        default="agent", validation_alias=AliasChoices("type", "ntype")
    )
    persona: AgentPersona = "coder"
    title: str = ""
    description: str = ""
    acceptance_criteria: list[str] = Field(default_factory=list)
    # `deps` accepted as a spelling variant of `depends_on`.
    depends_on: list[str] = Field(
        default_factory=list,
        validation_alias=AliasChoices("depends_on", "deps"),
    )
    # Bounded failure loop (PHASE_2_PLAN.md §9): how many times the scheduler
    # may re-attempt this node after a failure before recording it as failed.
    retry_budget: int = 0
    # Parallel lane metadata. A lane_id is an ownership domain: nodes sharing
    # a lane run serialized (one worker stream, like a branch), while nodes on
    # different lanes (or without lanes) run concurrently up to the cap.
    lane_id: str | None = None
    path_scope: list[str] | None = None # files/dirs this node exclusively owns
    # Per-node budgets enforced by the scheduler:
    #   timeout_seconds - time limit for one attempt (falls back to the spec's
    #                     concurrency.node_timeout_seconds)
    #   retry_budget    - bounded failure-loop size (falls back to retry_budget)
    budget_overrides: dict[str, Any] = Field(default_factory=dict)
    # Whole-product check for integration nodes (§9): a command run in the
    # sandbox over the consolidated workspace after the merge snapshot; a
    # non-zero exit fails the node and contains its dependents.
    check_command: list[str] | None = None


class WorkflowEdge(BaseModel):
    """Explicit conditional transition between two nodes.

    Edges carry the graph vocabulary used by the chat/flowchart compilers and
    the UI round-trip; execution structure itself is expressed through
    depends_on. A non-empty `condition` marks the transition conditional: the
    scheduler consults the condition_evaluator for the target node, and a
    false evaluation skips the target (and, by containment, its dependents).
    """

    from_node: str
    to_node: str
    condition: str = ""                 # optional: only traverse when true


class ConcurrencyConfig(BaseModel):
    max_parallel_agents: int = 3
    max_total_nodes: int = 50
    node_timeout_seconds: int = 600
    # Pause between consecutive node launches within one scheduling wave.
    # Spaces out sandbox/session spawns (anti-thundering-herd) and leaves the
    # door open for operator signals (e.g. cancellation) between launches.
    launch_stagger_seconds: float = 0.03


class WorkflowSpec(BaseModel):
    workflow_id: str
    name: str = ""
    nodes: list[WorkflowNode] = Field(default_factory=list)
    edges: list[WorkflowEdge] = Field(default_factory=list)
    concurrency: ConcurrencyConfig = Field(default_factory=ConcurrencyConfig)

    def node_map(self) -> dict[str, WorkflowNode]:
        return {n.id: n for n in self.nodes}

    def dependencies_of(self, node_id: str) -> set[str]:
        node = self.node_map().get(node_id)
        return set(node.depends_on) if node else set()

    def dependents_of(self, node_id: str) -> set[str]:
        return {n.id for n in self.nodes if node_id in n.depends_on}

    def validate(self) -> list[str]:
        problems: list[str] = []
        # PHASE_2_PLAN.md §6 WS5 invariant carried into §9: invalid plans
        # (including empty ones) invoke no workers - reject them up-front.
        if not self.nodes:
            problems.append("no nodes: workflow graphs must contain at least one executable node")
        if len(self.nodes) > self.concurrency.max_total_nodes:
            problems.append(
                f"workflow exceeds max_total_nodes cap "
                f"({len(self.nodes)} > {self.concurrency.max_total_nodes})"
            )
        ids = [n.id for n in self.nodes]
        if len(set(ids)) != len(ids):
            problems.append("duplicate node ids")
        known = set(ids)
        for n in self.nodes:
            for dep in n.depends_on:
                if dep == n.id:
                    problems.append(f"self-dependency on '{n.id}'")
                elif dep not in known:
                    problems.append(f"node '{n.id}' depends on unknown '{dep}'")
        if self.nodes and not any(n.type == "agent" for n in self.nodes):
            problems.append("no executable agent nodes")
        seen_edges: set[tuple[str, str]] = set()
        for e in self.edges:
            if e.from_node not in known:
                problems.append(f"edge references unknown source '{e.from_node}'")
            if e.to_node not in known:
                problems.append(f"edge references unknown target '{e.to_node}'")
            key = (e.from_node, e.to_node)
            if key in seen_edges:
                problems.append(f"duplicate edge {e.from_node}->{e.to_node}")
            seen_edges.add(key)
        return problems

    def topo_order(self) -> list[str]:
        """Kahn's algorithm; raises ValueError on cycles."""
        remaining = {n.id: set(n.depends_on) for n in self.nodes}
        ordered: list[str] = []
        while remaining:
            ready = [nid for nid, deps in remaining.items() if not deps]
            if not ready:
                raise ValueError(f"circular dependencies among: {sorted(remaining)}")
            for nid in sorted(ready):
                ordered.append(nid)
                del remaining[nid]
            for deps in remaining.values():
                deps.difference_update(ready)
        return ordered

    @model_validator(mode="after")
    def _validate_graph(self) -> WorkflowSpec:
        problems = self.validate()
        if problems:
            raise ValueError("invalid workflow: " + "; ".join(problems))
        # cycle detection
        self.topo_order()
        return self
