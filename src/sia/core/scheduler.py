"""Generic DAG scheduler for workflow specs (Phase 2 Stage 4).

Executes workflow nodes as they become ready (PHASE_2_PLAN.md §9):

- respects dependency ordering; invalid graphs never reach execution
- enforces max_parallel_agents concurrency cap and per-node time limits
- enforces per-node budgets: budget_overrides["timeout_seconds"] and
  budget_overrides["retry_budget"] (bounded failure loops) - see _run_one
- rejects workflows above concurrency.max_total_nodes up-front
- serialises overlapping path_scope owners AND same-lane (lane_id) nodes -
  parallel branches never silently overwrite each other's territory
- human_gate nodes park the workflow for an operator decision supplied via
  resolve_gate(); they never run through the worker executor
- conditional transitions ride the condition_evaluator hook keyed by target
  node id (WorkflowEdge.condition marks the edge conditional in the spec)
- integration and fan_in nodes retain upstream provenance in outputs["inputs"]
- cancellation: cancel() stops unstarted nodes from launching, cancels
  in-flight work, and records every affected node as "cancelled"
- emits lifecycle events via the provided emitter

EXPLICITLY DEFERRED from this stage (scope decision 2026-08-24, recorded for
the Stage-4 completion entry; PHASE_2_PLAN.md §9 bullets 5-8):
- research-lane DEPTH beyond lane serialization: distinct questions, source
  classes, counterevidence requirements, freshness budgets, shared output
  schemas, citation verification;
- access-controlled lexical/semantic/metadata/structural retrieval and any
  agentic query refinement (RAG machinery + baselines);
- bounded speculative plans/implementations compared by protected evaluators
  with early stopping and candidate records.
Full per-builder git worktrees + independent leases are also deferred
(shared-worktree isolation ships via path_scope/lane_id serialization).
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass, field
from typing import Any

from sia.schemas.workflow import WorkflowSpec


@dataclass
class NodeResult:
    node_id: str
    status: str  # completed | failed | skipped | cancelled
    summary: str = ""
    error: str = ""
    outputs: dict[str, Any] = field(default_factory=dict)
    timed_out: bool = False


class WorkflowSchedulerError(RuntimeError):
    pass


class WorkflowLimitExceeded(WorkflowSchedulerError, ValueError):
    """The workflow exceeds a declared bound (e.g. max_total_nodes)."""


async def _noop(phase: str) -> None:
    pass


class DAGScheduler:
    def __init__(
        self,
        spec: WorkflowSpec,
        *,
        node_executor: Callable[[Any], Awaitable[str]],
        emit: Callable[[str, dict], Awaitable[None]],
        checkpoint: Callable[[str], Awaitable[None]] | None = None,
        condition_evaluator: Callable[[str, dict[str, NodeResult]], bool] | None = None,
        precomputed: dict[str, NodeResult] | None = None,
        fatal_exceptions: tuple[type[BaseException], ...] = (),
    ) -> None:
        self.spec = spec
        self._execute_node = node_executor
        self._emit = emit
        self._checkpoint = checkpoint or _noop
        self._condition_evaluator = condition_evaluator
        self._fatal_exceptions = fatal_exceptions
        self.results: dict[str, NodeResult] = {}
        self._precomputed = dict(precomputed or {})
        self._running: dict[str, asyncio.Task] = {}
        self._gate_decisions: dict[str, tuple[bool, str]] = {}
        self._cancel_requested = False
        self._fatal_error: BaseException | None = None

    # -- operator controls ------------------------------------------------------

    def cancel(self) -> None:
        """Request cancellation of the whole workflow.

        Unstarted nodes will never launch; in-flight node tasks are cancelled;
        parked human gates unwind. Affected nodes end up with status
        "cancelled". Safe to call from sync code while run() is awaited
        elsewhere.
        """
        self._cancel_requested = True
        for task in list(self._running.values()):
            if not task.done():
                task.cancel()

    def resolve_gate(
        self, node_id: str, *, approved: bool = True, feedback: str = ""
    ) -> bool:
        """Supply the operator decision for a parked human_gate node.

        Approving lets the workflow continue past the gate; rejecting marks
        the gate "skipped", which contains all downstream dependents. Returns
        False when node_id is not a human_gate node in this spec.
        """
        node = self.spec.node_map().get(node_id)
        if node is None or node.type != "human_gate":
            return False
        self._gate_decisions[node_id] = (bool(approved), feedback)
        return True

    # -- ownership helpers ------------------------------------------------------

    def _active_ownership(self) -> tuple[set[str], set[str]]:
        """Path scopes and lane ids currently owned by in-flight nodes."""
        scopes: set[str] = set()
        lanes: set[str] = set()
        for nid in self._running:
            node = self.spec.node_map().get(nid)
            if node is None:
                continue
            if node.path_scope:
                scopes.update(s.lower().rstrip("/") for s in node.path_scope)
            if node.lane_id:
                lanes.add(node.lane_id)
        return scopes, lanes

    def _owns_conflict(self, node, scopes: set[str], lanes: set[str]) -> bool:
        if node.lane_id and node.lane_id in lanes:
            return True
        if node.path_scope and scopes:
            own = {s.lower().rstrip("/") for s in node.path_scope}
            if own & scopes:
                return True
        return False

    # -- main loop ----------------------------------------------------------------

    async def run(self) -> dict[str, NodeResult]:
        """Execute all nodes respecting dependencies, caps, budgets and gates."""
        if len(self.spec.nodes) > self.spec.concurrency.max_total_nodes:
            # Defense in depth: the schema validator rejects this at
            # construction too, but the cap may be tightened afterwards.
            raise WorkflowLimitExceeded(
                f"workflow exceeds max_total_nodes cap "
                f"({len(self.spec.nodes)} > {self.spec.concurrency.max_total_nodes})"
            )
        order = self.spec.topo_order()
        by_id = self.spec.node_map()
        self.results.update(self._precomputed)
        max_concurrent = max(1, self.spec.concurrency.max_parallel_agents)

        while self._running or any(nid not in self.results for nid in order):
            if self._cancel_requested and not self._running:
                break  # nothing left in flight; finalize below
            scopes, lanes = self._active_ownership()

            for nid in order:
                if self._cancel_requested:
                    break
                if nid in self.results or nid in self._running:
                    continue
                node = by_id[nid]

                # Containment: failed/skipped/cancelled upstream -> skip dependent.
                if any(
                    d in self.results and self.results[d].status != "completed"
                    for d in node.depends_on
                ):
                    await self._emit("workflow.skipped", node_id=nid,
                                     work_order_id=nid, reason="upstream failure")
                    self.results[nid] = NodeResult(node_id=nid, status="skipped",
                                                   error="upstream failure")
                    continue

                # All deps must be completed before launch.
                if not all(
                    d in self.results and self.results[d].status == "completed"
                    for d in node.depends_on
                ):
                    continue

                # Conditional transitions: evaluator decides per target node
                # (edges carrying WorkflowEdge.condition surface here).
                if self._condition_evaluator is not None and not self._condition_evaluator(nid, self.results):
                    await self._emit("workflow.condition_false", node_id=nid,
                                     work_order_id=nid)
                    self.results[nid] = NodeResult(node_id=nid, status="skipped",
                                                   summary="condition evaluated false")
                    continue

                # Path-scope / lane ownership: serialize overlapping owners.
                if self._owns_conflict(node, scopes, lanes):
                    continue  # try again next tick when the owner finishes

                if len(self._running) >= max_concurrent:
                    break  # concurrency cap reached

                await self._checkpoint(f"workflow:{nid}")
                if node.type == "human_gate":
                    await self._emit("workflow.node_started", node_id=nid,
                                     work_order_id=nid,
                                     title=node.title, node_type=node.type)
                    coro = self._park_at_gate(nid, node)
                else:
                    await self._emit("workflow.node_started", node_id=nid,
                                     work_order_id=nid,
                                     title=node.title, node_type=node.type)
                    coro = self._run_one(nid, node)
                self._running[nid] = asyncio.create_task(coro)
                # The launched node now owns its scope/lane for the rest of
                # this pass - later siblings in the same pass must see it.
                if node.path_scope:
                    scopes.update(s.lower().rstrip("/") for s in node.path_scope)
                if node.lane_id:
                    lanes.add(node.lane_id)
                # Pace same-wave launches: spreading container/session spawns
                # apart avoids a thundering herd on the sandbox and keeps the
                # door open for operator signals (cancel, gate decisions)
                # between launches.
                await asyncio.sleep(self.spec.concurrency.launch_stagger_seconds)

            if not self._running:
                if self._cancel_requested:
                    break
                pending = [nid for nid in order if nid not in self.results]
                if pending:
                    raise WorkflowSchedulerError(
                        f"scheduler deadlock: no progress possible for {sorted(pending)}"
                    )
                break

            done_tasks, _pending_tasks = await asyncio.wait(
                self._running.values(), return_when=asyncio.FIRST_COMPLETED,
            )
            for finished_task in done_tasks:
                nid = None
                for k, v in list(self._running.items()):
                    if v is finished_task:
                        nid = k
                        break
                if nid is None:
                    continue
                del self._running[nid]
                try:
                    result = finished_task.result()
                except asyncio.CancelledError:
                    result = NodeResult(node_id=nid, status="cancelled",
                                        error="cancelled by operator")
                except Exception as err:  # noqa: BLE001 - failures are data
                    if self._fatal_exceptions and isinstance(err, self._fatal_exceptions):
                        self._fatal_error = err
                    result = NodeResult(node_id=nid, status="failed",
                                        error=f"{type(err).__name__}: {err}")
                self.results[nid] = result
                await self._emit("workflow.node_finished", node_id=nid,
                                 work_order_id=nid,
                                 status=result.status,
                                 summary=result.summary[:300],
                                 **({"error": result.error[:300]} if result.error else {}))

            if self._cancel_requested and not self._fatal_error:
                await self._emit("workflow.cancelled",
                                 completed=sum(
                                     1 for r in self.results.values()
                                     if r.status == "completed"))

            if self._fatal_error is not None:
                await self._drain_after_fatal(order)
                raise self._fatal_error

        # Cancellation sweep: anything that never started is cancelled, so the
        # result map accounts for every node in the spec.
        if self._cancel_requested:
            for nid in order:
                if nid not in self.results:
                    await self._emit("workflow.node_cancelled", node_id=nid,
                                     work_order_id=nid,
                                     reason="workflow cancelled before start")
                    self.results[nid] = NodeResult(
                        node_id=nid, status="cancelled",
                        error="workflow cancelled before start")
        return self.results

    async def _drain_after_fatal(self, order: list[str]) -> None:
        """A fatal exception aborts the whole workflow: stop and reap everything."""
        for task in list(self._running.values()):
            if not task.done():
                task.cancel()
        if self._running.values():
            await asyncio.gather(*list(self._running.values()),
                                 return_exceptions=True)
        self._running.clear()
        for nid in order:
            if nid not in self.results:
                self.results[nid] = NodeResult(node_id=nid, status="cancelled",
                                               error="aborted by fatal node failure")

    # -- node execution ------------------------------------------------------------

    async def _park_at_gate(self, nid: str, node: Any) -> NodeResult:
        """Human gates park instead of executing; an operator decision (or a
        cancellation) resolves them."""
        await self._emit("workflow.gate_waiting", node_id=nid, work_order_id=nid,
                         title=node.title)
        while nid not in self._gate_decisions:
            if self._cancel_requested:
                return NodeResult(node_id=nid, status="cancelled",
                                  error="cancelled while awaiting operator decision")
            await asyncio.sleep(0.02)
        approved, feedback = self._gate_decisions.pop(nid)
        await self._emit("workflow.gate_resolved", node_id=nid, work_order_id=nid,
                         approved=approved)
        if approved:
            return NodeResult(node_id=nid, status="completed",
                              summary=f"human gate approved{': ' + feedback[:200] if feedback else ''}",
                              outputs={"decision": {"approved": True, "feedback": feedback}})
        return NodeResult(node_id=nid, status="skipped",
                          summary=f"human gate rejected{': ' + feedback[:200] if feedback else ''}",
                          outputs={"decision": {"approved": False, "feedback": feedback}})

    async def _run_one(self, nid: str, node: Any) -> NodeResult:
        """Execute one node under its resolved budget_overrides: bounded
        failure-loop retries (retry_budget), per-node time limit
        (timeout_seconds), typed timeout exit state."""
        base_timeout = self.spec.concurrency.node_timeout_seconds
        overrides = node.budget_overrides or {}
        effective_timeout = float(overrides.get("timeout_seconds", base_timeout))
        retries = int(overrides.get("retry_budget", node.retry_budget))
        attempts = max(1, retries + 1)
        last_failure: NodeResult | None = None

        for attempt in range(1, attempts + 1):
            try:
                summary = await asyncio.wait_for(
                    self._execute_node(node), timeout=effective_timeout
                )
            except asyncio.CancelledError:
                raise
            except self._fatal_exceptions:
                raise
            except TimeoutError:
                last_failure = NodeResult(
                    node_id=nid, status="failed", timed_out=True,
                    error=f"node timed out after {effective_timeout:g}s")
            except Exception as err:  # noqa: BLE001 - failures are data
                last_failure = NodeResult(node_id=nid, status="failed",
                                          error=f"{type(err).__name__}: {err}")
            else:
                result = NodeResult(node_id=nid, status="completed",
                                    summary=str(summary))
                self._attach_merge_metadata(node, result)
                return result
            if attempt < attempts:
                await self._emit("workflow.node_retry", node_id=nid,
                                 work_order_id=nid,
                                 attempt=attempt + 1, max_attempts=attempts,
                                 error=(last_failure.error or "")[:200])

        assert last_failure is not None  # loop only exits via success or failure
        return last_failure

    def _attach_merge_metadata(self, node: Any, result: NodeResult) -> None:
        """Fan-in provenance + integration inputs + fan-out routing info."""
        if node.type == "fan_out":
            result.outputs["fanout_targets"] = sorted(self.spec.dependents_of(node.id))
        if node.type in ("integration", "fan_in"):
            inputs: dict[str, Any] = {}
            for dep_id in node.depends_on:
                dep_result = self.results.get(dep_id)
                if dep_result:
                    inputs[dep_id] = {
                        "status": dep_result.status,
                        "summary": dep_result.summary[:500],
                        "timed_out": dep_result.timed_out,
                    }
            result.outputs["inputs"] = inputs


def precomputed_completed(node_ids: Iterable[str], note: str = "") -> dict[str, NodeResult]:
    """Convenience for resume paths: seed already-finished nodes as completed."""
    return {nid: NodeResult(node_id=nid, status="completed",
                            summary=note or "already completed") for nid in node_ids}
