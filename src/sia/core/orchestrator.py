"""Orchestrator: goal -> plan -> quality loop per subtask -> human gate -> deploy.

Per-subtask pipeline (quality loop):
  coder builds (session kept alive) -> tester writes/runs checks ->
  on failure: debugger isolates -> FixRouter routes fix back into the SAME coder
  session -> re-test, capped at limits.max_fix_iterations ->
  verifier independently confirms.

Run-level pipeline:
  all subtasks verified -> run parks in `awaiting_approval` -> human decides via
  API/dashboard: approve (deploy phase runs), reject, or request changes
  (feedback routed back into coder sessions, whole pipeline re-runs, capped at
  limits.max_improvement_rounds).

Researcher-role subtasks run once without the test cycle.
Every step streams events to the EventBroker for live UI.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import shutil
import subprocess
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

#: Directories that must never be copied into a workspace, walked, or shown to a
#: model. One set, used by every walk in this module - WP-07A found the cost of
#: having two: `_ingest_repository` excluded `.git/` while the listing that built
#: the coder's repository map did not, so the map contained nothing but git
#: plumbing. Keep this the single source of truth.
IGNORED_WORKSPACE_DIRS = frozenset({
    ".git", "__pycache__", "node_modules", ".venv", "venv", ".pytest_cache",
    "runs", "media", ".ruff_cache", ".mypy_cache",
})

#: Credential-bearing FILES that must never be copied into a workspace or shown
#: to a model. WP-07B: ingestion excluded directories but not files, so `.env` -
#: gitignored precisely because it holds secrets - was copied verbatim into every
#: run workspace, where the coder role holds `read_file`. `.gitignore` offers no
#: protection: ingestion copies from the working directory, not from git.
#:
#: Name-based, deliberately. Scanning file *contents* for secrets is a much
#: larger problem with a much worse false-positive profile; names cover the
#: realistic case and the result is verifiable by listing the workspace.
EXCLUDED_SECRET_FILES = frozenset({
    ".env", ".netrc", "_netrc", ".npmrc", ".pypirc", ".dockercfg",
    "credentials", "credentials.json", "client_secret.json",
    ".htpasswd", ".pgpass",
})

#: Suffixes that mark a file as key material regardless of its stem.
EXCLUDED_SECRET_SUFFIXES = frozenset({".pem", ".key", ".p12", ".pfx", ".jks", ".keystore"})

#: `.env.example` and friends carry no secrets and losing them breaks legitimate
#: setup tasks, so they are explicitly readmitted.
_SAFE_ENV_SUFFIXES = ("example", "sample", "template", "dist", "defaults")


def is_secret_filename(name: str) -> bool:
    """True when a file name marks it as credential material.

    Matches `.env` and its variants (`.env.local`, `.env.production`), key
    material by suffix, SSH private keys, and the common credential files -
    while readmitting `.env.example` and its equivalents.
    """
    lowered = name.lower()
    if lowered in EXCLUDED_SECRET_FILES:
        return True
    if lowered.startswith(".env"):
        tail = lowered[len(".env"):].lstrip(".")
        return tail not in _SAFE_ENV_SUFFIXES
    if any(lowered.endswith(suffix) for suffix in EXCLUDED_SECRET_SUFFIXES):
        return True
    return lowered.startswith(("id_rsa", "id_ed25519"))


def ingest_rejection(src: Path, allowed_roots: list[Path]) -> str | None:
    """Why this path may not be ingested, or None if it may.

    WP-20. Symlinks are resolved on both sides before comparing, so a link
    planted inside an allowed root cannot point outside it. An empty
    `allowed_roots` refuses everything: deny-by-default is the safe failure for
    a control whose absence is an arbitrary-read primitive.

    Returns a message rather than raising so callers can emit it as evidence -
    an operator whose legitimate path is refused has to be able to see why.
    """
    if not allowed_roots:
        return (
            "repository ingestion is not configured: no ingest.allowed_roots in "
            "config/settings.yaml, so no directory may be ingested (WP-20)"
        )
    try:
        resolved = src.resolve(strict=True)
    except (OSError, RuntimeError) as err:  # broken link, cycle, permission
        return f"repository path could not be resolved: {err}"

    for root in allowed_roots:
        try:
            root_resolved = Path(root).expanduser().resolve(strict=True)
        except (OSError, RuntimeError):
            continue  # a configured root that does not exist simply matches nothing
        if resolved == root_resolved or resolved.is_relative_to(root_resolved):
            return None

    roots = ", ".join(str(r) for r in allowed_roots)
    return (
        f"repository path is outside the permitted roots: {resolved}. "
        f"Allowed: {roots}. Add it to ingest.allowed_roots in "
        "config/settings.yaml if this is intended (WP-20)."
    )


def list_workspace_files(workspace: Path) -> list[str]:
    """Relative POSIX paths of the real files in a workspace, sorted.

    Uses `os.walk` with in-place `dirnames[:]` pruning rather than
    `Path.rglob("*")`. This is not a micro-optimisation: rglob has no way to
    skip descending into a directory, so it fully enumerates `.venv`, `.git`
    and `node_modules` before any ignore check can run. Measured on this repo,
    a pruned walk lists ~420 files in 0.08s where rglob had not finished after
    five minutes.
    """
    out: list[str] = []
    for dirpath, dirnames, filenames in os.walk(workspace):
        dirnames[:] = [d for d in dirnames if d not in IGNORED_WORKSPACE_DIRS]
        rel_dir = Path(dirpath).relative_to(workspace)
        for name in filenames:
            # WP-07B, defence in depth: a credential file can reach a workspace
            # by a route ingestion does not control (a build step, an earlier
            # run). Never advertise one in the model's repository map.
            if is_secret_filename(name):
                continue
            rel = rel_dir / name if str(rel_dir) != "." else Path(name)
            out.append(str(rel).replace("\\", "/"))
    return sorted(out)

from sia.agents.base import AgentLoopExhausted
from sia.agents.planner import PlannerAgent, order_subtasks
from sia.agents.skill_manager import SkillManagerAgent
from sia.config import Settings
from sia.core import phases
from sia.core.broker import EventBroker
from sia.core.deployer import deploy
from sia.core.events import EventLog
from sia.core.git_services import GitIntegrationService
from sia.core.router import format_fix_request
from sia.core.runtime import TeamRuntime, build_subtask_prompt
from sia.core.scheduler import DAGScheduler, NodeResult
from sia.core.sessions_db import DbSessionManager
from sia.core.store import Store
from sia.llm.claude_cli import RunToken, bind_run_token
from sia.llm.client import LLMClient, StructuredOutputError
from sia.sandbox.base import Sandbox, create_sandbox
from sia.schemas import (
    ChatMessage,
    Envelope,
    FixProposal,
    FoundBug,
    Subtask,
    TaskGraph,
    TestReport,
    Verdict,
)
from sia.schemas.team import TeamSpec
from sia.schemas.workflow import ConcurrencyConfig, WorkflowNode, WorkflowSpec
from sia.skills import SkillsLibrary
from sia.tools import ToolExecutor


def _subtask_from_node(node: WorkflowNode) -> Subtask:
    """Project a WorkflowSpec node onto the Subtask shape the executor uses."""
    return Subtask(
        id=node.id,
        title=node.title or node.id,
        description=node.description,
        assigned_role=node.persona or "coder",
        acceptance_criteria=list(node.acceptance_criteria),
        depends_on=list(node.depends_on),
        path_scope=list(node.path_scope) if node.path_scope else None,
    )


class Orchestrator:
    def __init__(
        self,
        settings: Settings,
        store: Store,
        broker: EventBroker,
        *,
        llm: LLMClient | None = None,
    ) -> None:
        self._settings = settings
        self._store = store
        self._broker = broker
        self._llm = llm or LLMClient(settings)
        self._tasks: dict[str, asyncio.Task] = {}
        self._decisions: dict[str, asyncio.Future] = {}
        self._controls: dict[str, dict[str, bool]] = {}
        # Live generic-scheduler per run (Stage 4): lets the operator resolve
        # human_gate nodes parked inside a workflow-driven execution.
        self._workflow_schedulers: dict[str, DAGScheduler] = {}
        # Claude auth tokens of runs in flight, so the gate can drop one and an
        # "improve" decision can supply one. Popped when the run's task ends.
        self._run_tokens: dict[str, RunToken] = {}
        if llm is None and hasattr(self._store, "breaker_snapshot"):
            from sia.core.breaker import DurableCircuitBreaker

            self._llm.breaker = DurableCircuitBreaker(self._store)

    # -- public API ----------------------------------------------------------

    def start(
        self,
        goal: str,
        fixture: str | None = None,
        repo_path: str | None = None,
        allow_clarification: bool = False,
        team: TeamSpec | None = None,
        workflow: WorkflowSpec | None = None,
        claude_token: str | None = None,
    ) -> str:
        stamp = datetime.now(UTC).strftime("%Y%m%d-%H%M%S")
        run_id = f"{stamp}-{uuid.uuid4().hex[:6]}"
        holder = RunToken(claude_token)
        self._run_tokens[run_id] = holder
        task = asyncio.create_task(
            self._with_run_token(
                holder,
                self.execute(
                    run_id, goal, fixture=fixture, repo_path=repo_path,
                    allow_clarification=allow_clarification, team=team,
                    workflow=workflow,
                ),
            )
        )
        self._tasks[run_id] = task
        task.add_done_callback(lambda _t: self._release_run(run_id))
        return run_id

    @staticmethod
    async def _with_run_token(holder: RunToken, coro):
        # Runs inside the new task, so the binding is that task's alone.
        bind_run_token(holder)
        return await coro

    def _release_run(self, run_id: str) -> None:
        self._tasks.pop(run_id, None)
        holder = self._run_tokens.pop(run_id, None)
        if holder is not None:
            holder.clear()

    # -- operator control plane (Stage 2) ---------------------------------------

    def _control(self, run_id: str) -> dict[str, bool]:
        return self._controls.setdefault(run_id, {"paused": False, "cancelled": False})

    async def pause(self, run_id: str) -> bool:
        if run_id not in self._tasks:
            return False
        self._control(run_id)["paused"] = True
        # Acknowledge to the operator immediately: durable status + event now,
        # actual suspension happens at the next cooperative checkpoint.
        try:
            await self._store.set_run_status(run_id, "pausing")
        except Exception:  # noqa: BLE001 - ack is best-effort
            pass
        try:
            EventLog(self._settings.run_root / run_id / "events.jsonl").emit(
                "pause.acknowledged", actor="operator"
            )
        except Exception:  # noqa: BLE001
            pass
        return True

    def resume(self, run_id: str) -> bool:
        ctl = self._controls.get(run_id)
        if ctl is None or not ctl["paused"]:
            return False
        ctl["paused"] = False
        return True

    def cancel(self, run_id: str) -> bool:
        ctl = self._control(run_id)
        ctl["cancelled"] = True
        future = self._decisions.get(run_id)
        if future is not None and not future.done():
            future.set_result(("cancel", "cancelled by operator"))
        return True

    def _step_gate(self, run_id: str, emit):
        """Per-action-step cooperative pause/cancel hook for BaseAgent loops."""

        async def gate(step: int) -> None:
            await self._checkpoint(run_id, emit, f"step:{step}")

        return gate

    async def resume_restarted(self, run_id: str) -> bool:
        """Restart-resume entry point (Stage 2 exit gate).

        Loads the persisted plan graph + work-order progress from the durable
        store, skips already-completed work orders, expires stale attempts, and
        re-runs only what remains. Returns False when there is nothing resumable.
        """
        row = await self._store.get_run(run_id)
        graph_dict = await self._store.get_plan_graph(run_id) if hasattr(self._store, "get_plan_graph") else None
        if row is None or graph_dict is None:
            return False
        if row["status"] not in ("interrupted", "paused", "running", "failed", "awaiting_approval"):
            return False
        if hasattr(self._store, "expire_stale_attempts"):
            try:
                expired = await self._store.expire_stale_attempts(older_than_minutes=0)
                if expired:
                    print(f"[orchestrator] lease expiry: {expired} stale attempt(s) failed")
            except Exception as err:  # noqa: BLE001
                print(f"[orchestrator] lease expiry skipped: {err}")
        task = asyncio.create_task(self.execute(
            run_id,
            goal=row.get("goal") or "",
            fixture=None,          # workspace content already on disk
            repo_path=None,
            resume=True,
        ))
        self._tasks[run_id] = task
        task.add_done_callback(lambda _t: self._tasks.pop(run_id, None))
        return True

    async def _checkpoint(self, run_id: str, emit, phase: str = "") -> None:
        """Cooperative cancellation/pause point between agent phases."""
        if hasattr(self._store, "touch_heartbeat"):
            try:
                await self._store.touch_heartbeat(run_id, phase)
            except Exception:  # noqa: BLE001 - heartbeat is best-effort
                pass
        ctl = self._controls.get(run_id)
        if ctl is None:
            return
        if ctl["paused"]:
            await emit("run.paused", reason="operator request")
            await self._store.set_run_status(run_id, "paused")
            while ctl["paused"] and not ctl["cancelled"]:
                await asyncio.sleep(0.5)
            if not ctl["cancelled"]:
                await emit("run.resumed")
                await self._store.set_run_status(run_id, "running")
        if ctl["cancelled"]:
            raise RunCancelled("cancelled by operator")

    def decide(
        self, run_id: str, action: str, feedback: str = "", *, claude_token: str | None = None
    ) -> bool:
        """Resolve a pending approval gate. Returns False if no gate is open.

        `claude_token` re-arms the run's Claude login for whatever the decision
        triggers - an "improve" round, or the learning step after approve or
        reject. The token was dropped when the run parked at this gate.
        """
        future = self._decisions.get(run_id)
        if future is None or future.done():
            return False
        holder = self._run_tokens.get(run_id)
        if holder is not None and claude_token:
            holder.set(claude_token)
        future.set_result((action, feedback))
        return True

    def decide_workflow_gate(
        self, run_id: str, node_id: str, *, approved: bool = True, feedback: str = ""
    ) -> bool:
        """Resolve a human_gate node parked inside a workflow-driven run."""
        scheduler = self._workflow_schedulers.get(run_id)
        if scheduler is None:
            return False
        return scheduler.resolve_gate(node_id, approved=approved, feedback=feedback)

    async def recover_gate(self, run_id: str, action: str) -> bool:
        """Terminalize a gate orphaned by a server restart (no live future).

        approve/reject can be applied directly from the stored state; 'improve'
        cannot (sandbox+sessions are gone), so it stays rejected-by-409.
        """
        if action not in ("approve", "reject"):
            return False
        row = await self._store.get_run(run_id)
        if not row or row.get("status") != "awaiting_approval":
            return False
        terminal = "completed" if action == "approve" else "rejected"
        await self._store.set_run_status(run_id, terminal)
        log = EventLog(self._settings.run_root / run_id / "events.jsonl")
        for event_type, payload in (
            ("approval.received", {"action": action, "recovered": True}),
            ("run.finished", {"status": terminal}),
        ):
            event = log.emit(event_type, **payload)
            await self._broker.publish(run_id, event)
        return True

    @property
    def active_runs(self) -> list[str]:
        return list(self._tasks)

    @property
    def runs_awaiting_approval(self) -> list[str]:
        return [rid for rid, fut in self._decisions.items() if not fut.done()]

    # -- watchdog (Stage 2) ------------------------------------------------------

    async def _watchdog_tick(self) -> None:
        """One watchdog sweep over live runs. Never raises."""
        for run_id in list(self._tasks):
            try:
                task = self._tasks.get(run_id)
                if task is None or task.done():
                    continue
                ctl = self._controls.get(run_id)
                if ctl and ctl.get("paused"):
                    continue
                if not hasattr(self._store, "get_heartbeat"):
                    continue
                try:
                    hb = await self._store.get_heartbeat(run_id)
                except Exception:  # noqa: BLE001
                    continue
                if hb is None:
                    continue
                _, updated_at = hb
                if updated_at.tzinfo is None:
                    # Defensive: naive timestamps would read as future-UTC here
                    # and disable staleness detection entirely.
                    updated_at = updated_at.replace(tzinfo=UTC)
                age = (datetime.now(UTC) - updated_at).total_seconds()
                threshold = self._settings.limits.watchdog_stale_seconds
                if age > threshold:
                    ctl = self._control(run_id)
                    ctl["paused"] = True
                    log = EventLog(self._settings.run_root / run_id / "events.jsonl")
                    event = log.emit(
                        "watchdog.triggered",
                        reason=f"stale heartbeat {int(age)}s > {threshold}s",
                        last_phase=str(hb[0]),
                    )
                    try:
                        await self._broker.publish(run_id, event)
                    except Exception as err:  # noqa: BLE001
                        print(f"[watchdog] broker publish failed: {err}")
                    try:
                        await self._store.set_run_status(run_id, "paused")
                    except Exception:  # noqa: BLE001
                        pass
            except Exception as err:  # noqa: BLE001 - one bad run must not kill the sweep
                print(f"[watchdog] run {run_id} check failed: {err}")

    def ensure_watchdog(self) -> None:
        """Start the deterministic watchdog loop once (idempotent).

        Every 30s it checks each live running task: if no heartbeat has been
        recorded for longer than limits.watchdog_stale_seconds, the run is
        paused with reason 'watchdog: stale heartbeat' and a structured event
        is emitted. The operator can then resume (fresh lease) or cancel.
        """
        if getattr(self, "_watchdog_task", None) and not self._watchdog_task.done():
            return

        async def _loop() -> None:
            while True:
                await asyncio.sleep(30)
                try:
                    await self._watchdog_tick()
                except Exception as err:  # noqa: BLE001 - loop must be immortal
                    print(f"[watchdog] tick failed: {err}")

        self._watchdog_task = asyncio.create_task(_loop())

    # -- run lifecycle ---------------------------------------------------------

    async def execute(
        self,
        run_id: str,
        goal: str,
        fixture: str | None = None,
        repo_path: str | None = None,
        allow_clarification: bool = False,
        resume: bool = False,
        team: TeamSpec | None = None,
        workflow: WorkflowSpec | None = None,
    ) -> None:
        log = EventLog(self._settings.run_root / run_id / "events.jsonl")
        sandbox: Sandbox | None = None
        status = "failed"

        async def emit(event_type: str, **payload: Any) -> None:
            event = log.emit(event_type, **payload)
            await self._broker.publish(run_id, event)

        async def llm_trace(event_type: str, **fields: Any) -> None:
            # Central Stage-1/WS3 instrumentation (also feeds the watchdog:
            # provider activity counts as progress).
            await emit(event_type, **fields)
            if hasattr(self._store, "touch_heartbeat"):
                try:
                    await self._store.touch_heartbeat(run_id, "llm")
                except Exception:  # noqa: BLE001
                    pass

        self._llm.trace_hook = llm_trace
        change_requests = ""
        planning_clarifications: list[str] = []

        # Stage 3: resolve the active TeamSpec (data, not code).
        from sia.core.teams import expand_auto_team, load_team_spec

        if resume:
            persisted = (
                await self._store.get_team_spec(run_id)
                if hasattr(self._store, "get_team_spec") else None
            )
            self._team = (
                TeamSpec.model_validate(persisted) if persisted else load_team_spec("standard")
            )
        elif team is not None:
            self._team = team
        else:
            self._team = load_team_spec("standard")
        # AUTO shorthand (§8): an `auto: true` spec expands into the minimum
        # sufficient concrete profile for THIS goal before anything runs.
        expanded = expand_auto_team(self._team, goal)
        if expanded is not self._team:
            await emit("team.auto_selected",
                       shorthand=self._team.name, selected=expanded.name)
            self._team = expanded
        await emit("team.selected", name=self._team.name,
                   role_count=len(self._team.roles))
        await emit("team.resolved", name=self._team.name,
                   roles=[{"id": r.id, "base": r.base, "tools": r.tools}
                          for r in self._team.roles])
        if hasattr(self._store, "save_team_spec") and not resume:
            try:
                await self._store.save_team_spec(run_id, self._team.model_dump(mode="json"))
            except Exception as team_err:  # noqa: BLE001
                print(f"[orchestrator] team persistence skipped: {team_err}")
        resumed_graph: TaskGraph | None = None
        skip_completed: set[str] = set()
        try:
            if resume:
                await self._store.set_run_status(run_id, "running")
                await emit("run.resumed_after_restart", run_id=run_id)
            else:
                await self._store.create_run(run_id, goal=goal)
                await self._store.set_run_status(run_id, "running")
                await emit("run.created", goal=goal)

            sandbox, workspace = await create_sandbox(self._settings, run_id)
            await emit("sandbox.ready", mode=type(sandbox).__name__, workspace=str(workspace))

            # Test-runner preparation: slim images lack pytest. Best-effort so
            # offline/local mode still works (unittest remains available).
            try:
                prep = await sandbox.exec("pip install --quiet pytest", timeout_seconds=180)
                await emit("sandbox.prepared", pip_exit=prep.exit_code)
            except Exception as prep_err:  # noqa: BLE001
                await emit("sandbox.prepared", pip_exit="error", detail=str(prep_err)[:200])

            # Evaluation fixture seeding (Stage 1 / evals corpus, plan Ãƒâ€šÃ‚Â§15.1)
            if fixture and not resume:
                fixture_ws = Path("evals/fixtures") / fixture / "workspace"
                if not fixture_ws.is_dir():
                    raise RuntimeError(f"unknown evaluation fixture '{fixture}'")
                copied = 0
                for src_file in fixture_ws.rglob("*"):
                    if src_file.is_file():
                        dest = workspace / src_file.relative_to(fixture_ws)
                        dest.parent.mkdir(parents=True, exist_ok=True)
                        shutil.copy2(src_file, dest)
                        copied += 1
                await emit("fixture.loaded", fixture=fixture, files_copied=copied)

            # Stage 2: repository ingestion with immutable git baseline
            if repo_path and not resume:
                await self._ingest_repository(repo_path, workspace, emit)

            # Stage 1 / WS4: reproducible-run manifest (redacted; no secret VALUES).
            config_manifest = self._build_config_manifest()
            manifest_hash = _sha256_json(config_manifest)
            await emit(
                "run.config",
                manifest_hash=manifest_hash,
                sia_commit=_sia_git_commit(),
                config=config_manifest,
            )

            tools = ToolExecutor(
                sandbox,
                protected_paths=self._protected_paths(fixture),
                invocation_store=(
                    self._store if hasattr(self._store, "record_invocation") else None
                ),
                run_id=run_id,
            )
            sessions = DbSessionManager(self._store, run_id=run_id)
            skills = SkillsLibrary(self._settings.skills_dir)
            self._runtime = TeamRuntime(
                self._team, llm=self._llm, settings=self._settings,
                sandbox=sandbox, store=self._store, run_id=run_id,
                protected_paths=self._protected_paths(fixture),
                skills_library=skills, step_gate=self._step_gate(run_id, emit),
            )
            self._runtime.set_sessions(sessions)
            stats = {"test_rounds": 0, "bugs_found": 0, "fixes_applied": 0}

            async def emit_with_stats(event_type: str, **payload: Any) -> None:
                if event_type == "test.started":
                    stats["test_rounds"] += 1
                elif event_type == "bug.found":
                    stats["bugs_found"] += len(payload.get("bugs", [])) or 1
                elif event_type == "fix.applied":
                    stats["fixes_applied"] += 1
                await emit(event_type, **payload)

            await self._checkpoint(run_id, emit, "planning")
            planner = PlannerAgent(
                self._llm,
                tools,
                emitter=emit,
                step_checkpoint=self._step_gate(run_id, emit),
            )

            if resume:
                # Durable resume: plan graph comes from the store, not the LLM.
                graph_dict = None
                if hasattr(self._store, "get_plan_graph"):
                    graph_dict = await self._store.get_plan_graph(run_id)
                if not graph_dict:
                    raise RuntimeError("resume requested but no persisted plan graph")
                resumed_graph = TaskGraph.model_validate(
                    graph_dict if isinstance(graph_dict, dict) else json.loads(graph_dict)
                )
                graph = resumed_graph
                completed = set()
                if hasattr(self._store, "list_work_orders"):
                    try:
                        rows = await self._store.list_work_orders(run_id)
                        completed = {
                            w["work_order_id"] for w in rows if w.get("status") == "completed"
                        }
                    except Exception:  # noqa: BLE001
                        pass
                skip_completed = completed
                await emit("plan.restored", subtask_count=len(graph.subtasks),
                           already_completed=len(skip_completed))
            else:
                pass  # planning happens below (clarification check may run first)

            if not resume and workflow is None:
                # Stage 2: bounded clarification before planning (operator opt-in)
                if allow_clarification:
                    from sia.agents.planner import ClarificationCheck

                    check = await self._llm.complete_structured(
                        ClarificationCheck,
                        [
                            ChatMessage(role="system", content=(
                                "Decide whether the goal below is critically ambiguous. "
                                "needs_clarification=true ONLY if answers would materially change the plan."
                            )),
                            ChatMessage(role="user", content=f"Goal: {goal}"),
                        ],
                        role="planner",
                    )
                    if check.needs_clarification and check.questions:
                        await self._store.set_run_status(run_id, "awaiting_clarification")
                        await emit("clarification.requested", questions=check.questions)
                        future_c: asyncio.Future = asyncio.get_running_loop().create_future()
                        self._decisions[run_id] = future_c
                        c_action, c_answer = await future_c
                        self._decisions.pop(run_id, None)
                        if c_action == "cancel":
                            raise RunCancelled("cancelled during clarification")
                        await emit("clarification.answered", answers=(c_answer or "")[:1000])
                        await self._store.add_message(
                            Envelope(sender="human", recipient="planner", type="review.clarify",
                                     payload={"answers": c_answer}, ),
                            run_id=run_id,
                        )
                        planning_clarifications.append(c_answer)
                    else:
                        await emit("clarification.none")

                combined_clarifications = "\n".join(
                    [c for c in (planning_clarifications + [change_requests] if change_requests else planning_clarifications)
                     if c]
                )
                goal_spec = await planner.plan(goal, clarifications=combined_clarifications)
                graph = goal_spec.task_graph
                if graph is None:
                    raise RuntimeError("planner returned GoalSpec without a task graph")
                await emit(
                    "plan.created",
                    graph=graph.model_dump(),
                    subtask_count=len(graph.subtasks),
                    risk_class=goal_spec.risk_class,
                    goal_id=goal_spec.goal_id,
                )
                if hasattr(self._store, "save_plan_graph"):
                    await self._store.save_plan_graph(run_id, graph.model_dump())
                await self._store.add_message(
                    Envelope(
                        sender="planner",
                        recipient="router",
                        type="plan.created",
                        payload={"graph": graph.model_dump()},
                        task_id=graph.task_id,
                    ),
                    run_id=run_id,
                )
            if workflow is not None:
                # Stage 4: an approved saved or inline WorkflowSpec replaces
                # the planner - the graph runs through the generic scheduler.
                # (Restart-resume of workflow runs restores this synthesized
                # graph; per-node types are replay metadata, not persisted.)
                by_id = {n.id: _subtask_from_node(n) for n in workflow.nodes}
                graph = TaskGraph(
                    task_id=workflow.workflow_id, goal=goal,
                    subtasks=list(by_id.values()),
                )
                order = workflow.topo_order()
                skip_completed = set()
                if resume and hasattr(self._store, "list_work_orders"):
                    # Same durability contract as plan-mode resume: completed
                    # work orders are never re-executed after a restart.
                    try:
                        rows = await self._store.list_work_orders(run_id)
                        skip_completed = {
                            w["work_order_id"]
                            for w in rows if w.get("status") == "completed"
                        }
                    except Exception:  # noqa: BLE001 - best-effort, planner path matches
                        pass
                await emit("workflow.loaded", workflow_id=workflow.workflow_id,
                           node_count=len(workflow.nodes),
                           already_completed=len(skip_completed))
            else:
                order = order_subtasks(graph)
                by_id = {s.id: s for s in graph.subtasks}

            # Human-gate loop: build/verify everything, park for a decision,
            # re-run on change requests until approved/rejected/exhausted.
            max_rounds = self._settings.limits.max_improvement_rounds
            human_feedback_all: list[str] = []
            for round_no in range(max_rounds + 1):
                await self._run_subtasks(
                    run_id=run_id,
                    graph_task_id=graph.task_id,
                    order=order,
                    by_id=by_id,
                    tools=tools,
                    sessions=sessions,
                    workspace=workspace,
                    emit=emit_with_stats,
                    human_requests=change_requests,
                    skills=skills,
                    goal=goal,
                    skip_completed=skip_completed,
                    workflow_override=workflow,
                )

                await self._checkpoint(run_id, emit)
                await self._store.set_run_status(run_id, "awaiting_approval")
                files = sorted(
                    str(p.relative_to(workspace)).replace("\\", "/")
                    for p in workspace.rglob("*")
                    if p.is_file()
                )
                # Stage 2: patch artifact vs the repository baseline
                patch = None
                try:
                    patch = await self._write_patch(workspace, round_no)
                except Exception as patch_err:  # noqa: BLE001 - non-git workspaces have no patch
                    print(f"[orchestrator] patch generation skipped: {patch_err}")
                # Stage 1 / WS4: immutable review bundle bound to this gate.
                bundle_hash, bundle_path = self._write_review_bundle(
                    run_id=run_id,
                    round_no=round_no,
                    workspace=workspace,
                    files=files,
                    graph=graph,
                    manifest_hash=manifest_hash,
                )
                await emit(
                    "approval.requested",
                    round=round_no,
                    files=files,
                    max_rounds=max_rounds,
                    review_bundle=bundle_path,
                    review_bundle_sha256=bundle_hash,
                    **({"patch": patch} if patch else {}),
                )
                # A parked run can wait days for a person; it holds no Claude
                # token while it does. The decision brings a fresh one.
                token_holder = self._run_tokens.get(run_id)
                if token_holder is not None:
                    token_holder.clear()
                future: asyncio.Future = asyncio.get_running_loop().create_future()
                self._decisions[run_id] = future
                action, feedback = await future
                self._decisions.pop(run_id, None)
                await emit(
                    "approval.received",
                    action=action,
                    round=round_no,
                    feedback=(feedback or "")[:1000],
                    review_bundle=bundle_path,
                    review_bundle_sha256=bundle_hash,
                )
                await self._store.add_message(
                    Envelope(
                        sender="human",
                        recipient="planner",
                        type=f"review.{action}",
                        payload={"feedback": feedback},
                        task_id=graph.task_id,
                    ),
                    run_id=run_id,
                )

                if action == "cancel":
                    status = "cancelled"
                    await emit("run.cancelled", reason=str(feedback or "operator cancelled at gate"))
                    break
                if action == "approve":
                    deploy_result = await deploy(
                        self._settings, run_id, workspace, emit=emit
                    )
                    status = "completed" if deploy_result.ok else "deploy_failed"
                    break
                if action == "reject":
                    status = "rejected"
                    break
                # action == "improve"
                if round_no == max_rounds:
                    await emit("approval.exhausted", round=round_no)
                    status = "rejected"
                    break
                await emit("improvement.started", round=round_no + 1, feedback=feedback[:1000])
                await self._store.set_run_status(run_id, "running")
                human_feedback_all.append(feedback)
                change_requests = (
                    (change_requests + "\n" + feedback).strip() if change_requests else feedback
                )
                self._route_change_requests(sessions, by_id, feedback)

            # Self-improvement: distill the finished run into a skill proposal.
            # Never allowed to break the run itself.
            if self._settings.learning_enabled and status in ("completed", "rejected"):
                try:
                    await self._learn(
                        run_id=run_id,
                        goal=goal,
                        status=status,
                        stats=stats,
                        human_feedback_all=human_feedback_all,
                        change_requests=change_requests,
                        skills=skills,
                        tools=tools,
                        emit=emit,
                    )
                except Exception as learn_err:  # noqa: BLE001 - learning is best-effort
                    print(f"[orchestrator] learning failed for {run_id}: {learn_err}")
        except RunCancelled as err:
            status = "cancelled"
            try:
                await emit("run.cancelled", reason=str(err))
            except Exception as emit_err:  # noqa: BLE001 - cancellation path must not raise
                print(f"[orchestrator] cancel-emit failed for {run_id}: {emit_err}")
        except asyncio.CancelledError:
            # External task cancellation (loop shutdown / supervisor kill).
            # A real process death cannot run cleanup - so we persist an
            # 'interrupted' marker and let the startup-sweep + resume-restart
            # path own recovery.
            status = "interrupted"
            try:
                await emit("run.interrupted", reason="task cancelled mid-flight")
                await self._store.set_run_status(run_id, status)
            except Exception as emit_err:  # noqa: BLE001
                print(f"[orchestrator] interrupt-mark failed for {run_id}: {emit_err}")
            raise
        except Exception as err:  # noqa: BLE001 - run failures stream to the client
            status = "failed"
            import traceback
            print(f"[orchestrator] EXCEPTION: {type(err).__name__}: {err}")
            traceback.print_exc()
            try:
                await emit("run.failed", error=f"{type(err).__name__}: {err}")
            except Exception as emit_err:  # noqa: BLE001 - never mask the original failure
                print(f"[orchestrator] failed to emit run.failed: {emit_err}")
        finally:
            await self._finalize(run_id, sandbox, status, emit)

    # -- learning ------------------------------------------------------------

    async def _learn(
        self,
        *,
        run_id: str,
        goal: str,
        status: str,
        stats: dict,
        human_feedback_all: list[str],
        change_requests: str,
        skills,
        tools: ToolExecutor,
        emit,
    ) -> None:
        manager = SkillManagerAgent(self._llm, tools, emitter=emit)
        digest = {
            "goal": goal,
            "status": status,
            "test_rounds": stats["test_rounds"],
            "bugs_found": stats["bugs_found"],
            "fixes_applied": stats["fixes_applied"],
            "human_feedback": " | ".join(human_feedback_all)[:800],
            "failures": ([change_requests] if change_requests else []),
        }
        proposal = await manager.propose(digest)
        if not proposal.should_learn or not proposal.skills:
            await emit("skill.none", rationale=proposal.rationale[:300])
            return
        payload = {
            "run_id": run_id,
            "rationale": proposal.rationale,
            "skills": [s.model_dump() for s in proposal.skills],
        }
        proposal_id = skills.save_proposal(payload)
        await emit(
            "skill.proposed",
            proposal_id=proposal_id,
            names=[s.name for s in proposal.skills],
            roles=[s.role for s in proposal.skills],
        )

    # -- Stage 2: repository ingestion & patches --------------------------------

    def _protected_paths(self, fixture: str | None) -> list[str]:
        """Protected evaluator files declared by the active fixture manifest."""
        if not fixture:
            return []
        manifest_path = Path("evals/fixtures") / fixture / "manifest.json"
        if not manifest_path.exists():
            return []
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8-sig"))
        except (OSError, json.JSONDecodeError):
            return []
        protected: list[str] = []
        for evaluator in manifest.get("protected_evaluators", []):
            protected.extend(evaluator.get("protected_files", []))
        return protected

    async def _ingest_repository(self, repo_path: str, workspace: Path, emit) -> None:
        """Copy a local repository into the workspace and record a git baseline.

        Excludes VCS/build/runtime junk from the copy; if git is available the
        workspace becomes a git repo with an immutable baseline commit,
        enabling patch delivery at the human gate.
        """
        src = Path(repo_path)
        if not src.is_dir():
            raise RuntimeError(f"repository path does not exist or is not a directory: {repo_path}")

        # WP-20: refuse anything outside the configured roots BEFORE touching
        # the filesystem. Without this, `repo_path` plus the workspace read-back
        # endpoints compose into arbitrary file read for anyone holding the
        # access token.
        allowed = list(getattr(self._settings, "ingest", None).allowed_roots) \
            if getattr(self._settings, "ingest", None) else []
        rejection = ingest_rejection(src, allowed)
        if rejection is not None:
            await emit("repo.rejected", source=str(src), reason=rejection)
            raise RuntimeError(rejection)

        # WP-08 dogfooding finding (2026-08-27), two layered bugs found by
        # actually running this against SIA's own repo, not by inspection:
        #
        # 1. Missing exclusions: this repo's own runtime output directories
        #    (runs/ - every prior run's workspace, growing with every
        #    repo_path run against this same repo; media/ - recorded tour
        #    videos) were never excluded, making each run's ingestion bigger
        #    than the last.
        # 2. The walk itself used Path.rglob("*"), which has no pruning -
        #    it fully enumerates EVERY file inside excluded directories
        #    (.venv, .git, node_modules) before the ignore check ever runs,
        #    since pathlib can't skip descending into a directory mid-walk.
        #    Confirmed directly: `find … -prune` (which never descends into
        #    excluded dirs) enumerates this repo's real 421 files in 0.08s;
        #    Python's rglob was still not done after 5+ minutes on the same
        #    tree. Fixed with os.walk()'s standard in-place `dirnames[:] =`
        #    pruning trick, which - unlike rglob - never opens the excluded
        #    directories at all.
        #
        # A third, related bug (fixed alongside): the whole copy ran
        # synchronously with zero await points, blocking the entire asyncio
        # event loop - not just this run's progress, but every concurrent
        # HTTP request - for the copy's full duration. Now runs in a worker
        # thread via asyncio.to_thread.
        ignore_names = IGNORED_WORKSPACE_DIRS

        def _copy_tree() -> tuple[int, int]:
            copied = 0
            withheld = 0
            for dirpath, dirnames, filenames in os.walk(src):
                dirnames[:] = [d for d in dirnames if d not in ignore_names]
                rel_dir = Path(dirpath).relative_to(src)
                dest_dir = workspace / rel_dir
                dest_dir.mkdir(parents=True, exist_ok=True)
                for name in filenames:
                    # WP-07B: never copy credential material into a workspace an
                    # agent can read. .gitignore does not protect us here - this
                    # copies from the working directory, not from git.
                    if is_secret_filename(name):
                        withheld += 1
                        continue
                    shutil.copy2(Path(dirpath) / name, dest_dir / name)
                    copied += 1
            return copied, withheld

        copied, withheld = await asyncio.to_thread(_copy_tree)
        await emit("repo.loaded", source=str(src), files_copied=copied)
        if withheld:
            # Counts only - never names or contents. Silent exclusion is its own
            # failure mode: a task that fails for want of a config file has to be
            # diagnosable, and the operator needs to know to use the secret
            # broker instead of expecting the file to be there.
            await emit(
                "repo.secrets_withheld",
                count=withheld,
                reason="credential-bearing filenames are never copied into a workspace",
            )

        git_dir = workspace / ".git"
        if not git_dir.exists():
            for args in (
                ["git", "init"],
                ["git", "add", "-A"],
                ["git", "commit", "--no-gpg-sign", "-m", "SIA baseline (immutable source revision)"],
            ):
                proc = await asyncio.create_subprocess_exec(
                    *args,
                    cwd=workspace,
                    stdout=asyncio.subprocess.DEVNULL,
                    stderr=asyncio.subprocess.PIPE,
                )
                _, err = await proc.communicate()
                if proc.returncode != 0 and b"nothing to commit" not in (err or b""):
                    print(f"[orchestrator] git baseline step failed ({args}): {err}")
                    return
        head = await asyncio.create_subprocess_exec(
            "git", "rev-parse", "HEAD",
            cwd=workspace,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )
        out, _ = await head.communicate()
        base_commit = out.decode().strip() if head.returncode == 0 else "unknown"
        await emit("repo.baseline", commit=base_commit)

    async def _write_patch(self, workspace: Path, round_no: int) -> dict:
        """Unified diff of uncommitted changes vs the baseline commit."""
        patch_path = (
            Path(self._settings.run_root)
            / workspace.parent.name
            / f"patch-round{round_no}.diff"
        )
        patch_path.parent.mkdir(parents=True, exist_ok=True)
        proc = await asyncio.create_subprocess_exec(
            "git", "diff", "HEAD",
            cwd=workspace,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        out, _err = await proc.communicate()
        diff_text = out.decode("utf-8", errors="replace")
        patch_path.write_text(diff_text, encoding="utf-8")
        sha = hashlib.sha256(diff_text.encode("utf-8")).hexdigest()
        return {
            "path": str(patch_path),
            "sha256": sha,
            "bytes": len(diff_text.encode("utf-8")),
            "empty": not diff_text.strip(),
        }

    # -- Stage 1 / WS4 helpers -------------------------------------------------

    def _build_config_manifest(self) -> dict:
        """Redacted resolved configuration. Provider entries carry api_key_env
        NAMES, never secret values."""
        s = self._settings
        return {
            "providers": {k: v.model_dump() for k, v in s.providers.items()},
            "roles": {k: v.model_dump() for k, v in s.roles.items()},
            "sandbox": s.sandbox.model_dump(),
            "limits": s.limits.model_dump(),
            "deploy": s.deploy.model_dump(),
            "skills_dir": str(s.skills_dir),
            "learning_enabled": s.learning_enabled,
            "run_root": str(s.run_root),
        }

    def _write_review_bundle(
        self,
        *,
        run_id: str,
        round_no: int,
        workspace: Path,
        files: list[str],
        graph,
        manifest_hash: str,
    ) -> tuple[str, str]:
        """Immutable snapshot bound to this human gate.

        Returns (sha256, written path). The hash covers the exact artifact
        hashes + plan + config manifest; approving binds the decision to it.
        """
        file_entries = []
        for rel in files:
            p = workspace / rel
            digest = hashlib.sha256(p.read_bytes()).hexdigest()
            file_entries.append({"path": rel, "sha256": digest, "bytes": p.stat().st_size})
        bundle = {
            "schema_version": 1,
            "run_id": run_id,
            "round": round_no,
            "config_manifest_hash": manifest_hash,
            "plan": graph.model_dump(),
            "files": file_entries,
            "created": datetime.now(UTC).isoformat(),
        }
        payload = json.dumps(bundle, indent=2, ensure_ascii=False, sort_keys=True)
        bundle_hash = hashlib.sha256(payload.encode("utf-8")).hexdigest()
        review_dir = Path(self._settings.run_root) / run_id / "review"
        review_dir.mkdir(parents=True, exist_ok=True)
        path = review_dir / f"round{round_no}.json"
        path.write_text(payload, encoding="utf-8")
        return bundle_hash, str(path)

    async def _finalize(self, run_id: str, sandbox: Sandbox | None, status: str, emit) -> None:
        """Persist terminal state reliably - even on cancellation paths."""
        if sandbox is not None:
            try:
                await sandbox.teardown()
            except Exception as err:  # noqa: BLE001
                print(f"[orchestrator] teardown issue for {run_id}: {err}")
        for attempt in range(3):
            try:
                await self._store.set_run_status(run_id, status)
                await emit("run.finished", status=status)
                return
            except Exception as fin_err:  # noqa: BLE001 - retry; DB may be briefly busy
                print(f"[orchestrator] finalize attempt {attempt + 1} failed for {run_id}: {fin_err}")
                await asyncio.sleep(0.5 * (attempt + 1))
        print(f"[orchestrator] could NOT persist terminal status '{status}' for {run_id}")

    # -- subtask execution -----------------------------------------------------

    def _route_change_requests(
        self, sessions: DbSessionManager, by_id: dict[str, Subtask], feedback: str
    ) -> None:
        message = (
            "HUMAN REVIEW FEEDBACK - the work needs changes.\n\n"
            f"{feedback}\n\n"
            "Apply the requested changes now using your tools, verify they work, "
            "then set done=true with a summary of what you changed."
        )
        for sid, subtask in by_id.items():
            if subtask.assigned_role != "researcher":
                sessions.append("coder", sid, ChatMessage(role="user", content=message))

    async def _run_subtasks(
        self,
        *,
        run_id: str,
        graph_task_id: str,
        order: list[str],
        by_id: dict[str, Subtask],
        tools: ToolExecutor,
        sessions: DbSessionManager,
        workspace,
        emit,
        human_requests: str = "",
        skills: SkillsLibrary | None = None,
        goal: str = "",
        skip_completed: set[str] | None = None,
        workflow_override: WorkflowSpec | None = None,
    ) -> None:
        """Execute the planned subtasks through the generic DAG scheduler.

        PHASE_2_PLAN.md §9 exit gate: "every executable graph validates and
        runs through the generic scheduler". The plan graph is compiled into a
        WorkflowSpec and handed to DAGScheduler, which orders dependencies,
        runs independent subtasks concurrently under the configured
        concurrency/time bounds, contains failed lanes, and supports operator
        cancellation. Per-subtask semantics (work orders, attempts, sessions,
        quality loop, events) are unchanged.
        """
        skills = skills or SkillsLibrary(self._settings.skills_dir)
        skip = skip_completed or set()
        # WP-07A: this listing becomes the coder's "REPOSITORY MAP". It must
        # exclude the baseline .git/ this orchestrator itself creates, or the
        # sorted order puts git objects ahead of every real path and the map
        # the model sees contains no source file at all. Off the event loop for
        # the same reason _ingest_repository is.
        files_before = await asyncio.to_thread(list_workspace_files, workspace)
        for sid in sorted(skip):
            if sid in by_id:
                await emit("subtask.skipped.already_completed", subtask_id=sid,
                           work_order_id=sid)

        workflow_spec = workflow_override or self._compile_workflow(
            order, by_id, graph_task_id
        )
        precomputed = {
            sid: NodeResult(node_id=sid, status="completed",
                            summary="already completed (resumed round)")
            for sid in skip if sid in by_id
        }
        first_error: list[BaseException] = []

        async def execute_node(node) -> str:
            """One work order: bookkeeping in, phase dispatch, bookkeeping out."""
            sid = node.id
            subtask = by_id[sid]
            await emit("subtask.started", subtask_id=sid, title=subtask.title,
                       work_order_id=sid)
            attempt_id = 0
            if hasattr(self._store, "upsert_work_order"):
                try:
                    await self._store.upsert_work_order(
                        run_id=run_id, work_order_id=sid,
                        agent_instance=subtask.assigned_role,
                        title=subtask.title, status="in_progress",
                    )
                except Exception:  # noqa: BLE001 - bookkeeping is best-effort
                    pass
            if hasattr(self._store, "start_attempt"):
                try:
                    attempt_id = await self._store.start_attempt(
                        run_id=run_id, work_order_id=sid,
                        agent_instance=subtask.assigned_role,
                    )
                except Exception:  # noqa: BLE001
                    attempt_id = 0

            try:
                node_type = "agent"
                spec_node = None
                if workflow_override is not None:
                    spec_node = workflow_override.node_map().get(sid)
                    if spec_node is not None:
                        node_type = spec_node.type
                if node_type in ("integration", "fan_in"):
                    # Deterministic merge point (§9): no LLM work. The
                    # integrator's deterministic git services consolidate the
                    # shared workspace into a snapshot commit when it is a
                    # repository, and an optional whole-product check command
                    # runs in the sandbox - a failing check fails this node
                    # and contains everything downstream. Provenance from
                    # every dependency is attached by the scheduler itself
                    # (outputs["inputs"]).
                    summary = await self._execute_integration_node(
                        spec_node=spec_node,
                        workspace=workspace,
                        tools=tools,
                        emit=emit,
                    )
                else:
                    _binding, base = self._runtime.resolve_binding(subtask.assigned_role)
                    if base == "researcher":
                        summary = await phases.research_phase(
                            self._runtime, subtask=subtask, run_id=run_id, emitter=emit,
                            attempt_step_gate=self._step_gate(run_id, emit),
                        )
                    elif not self._team.quality_loop.enabled:
                        # Simple profile: build only - deterministic acceptance is
                        # the coder's own verification; no LLM test/verify rounds.
                        summary = await self._build_only(
                            run_id=run_id, subtask=subtask, sessions=sessions, emit=emit,
                            goal=goal, workspace_files=files_before,
                        )
                    else:
                        summary = await self._quality_loop(
                            run_id=run_id,
                            subtask=subtask,
                            sessions=sessions,
                            emit=emit,
                            human_requests=human_requests,
                            skills=skills,
                            goal=goal,
                            workspace_files=files_before,
                            workspace=workspace,
                            attempt_step_gate=self._step_gate(run_id, emit),
                        )
            except BaseException as err:
                first_error.append(err)
                if hasattr(self._store, "upsert_work_order"):
                    try:
                        await self._store.upsert_work_order(
                            run_id=run_id, work_order_id=sid,
                            agent_instance=subtask.assigned_role,
                            title=subtask.title, status="failed",
                        )
                    except Exception:  # noqa: BLE001
                        pass
                raise

            files = sorted(str(p.relative_to(workspace)) for p in workspace.rglob("*") if p.is_file())
            if hasattr(self._store, "upsert_work_order"):
                try:
                    await self._store.upsert_work_order(
                        run_id=run_id, work_order_id=sid,
                        agent_instance=subtask.assigned_role,
                        title=subtask.title, status="completed",
                    )
                    if attempt_id and hasattr(self._store, "end_attempt"):
                        await self._store.end_attempt(
                            run_id=run_id, work_order_id=sid,
                            attempt_id=attempt_id, status="succeeded",
                        )
                except Exception:  # noqa: BLE001
                    pass
            await emit("subtask.completed", subtask_id=sid, summary=str(summary), files=files,
                       work_order_id=sid)
            await self._store.add_message(
                Envelope(
                    sender=subtask.assigned_role,
                    recipient="planner",
                    type="subtask.completed",
                    payload={"summary": str(summary)},
                    task_id=graph_task_id,
                    subtask_id=sid,
                ),
                run_id=run_id,
            )
            return str(summary)

        scheduler = DAGScheduler(
            workflow_spec,
            node_executor=execute_node,
            emit=emit,
            checkpoint=lambda phase: self._checkpoint(run_id, emit, phase),
            precomputed=precomputed,
            fatal_exceptions=(RunCancelled,),
        )
        self._workflow_schedulers[run_id] = scheduler
        try:
            results = await scheduler.run()
        finally:
            self._workflow_schedulers.pop(run_id, None)

        failed_nodes = [
            nid for nid in order
            if nid not in skip and results.get(nid) is not None
            and results[nid].status == "failed"
        ]
        if failed_nodes:
            # Preserve sequential-era semantics: a failing subtask fails the
            # run with its original error (escalation bundles were already
            # emitted inside the quality loop). The scheduler has by then
            # contained the blast radius: dependents were skipped, independent
            # lanes finished.
            err = first_error[0] if first_error else RuntimeError(
                f"subtask '{failed_nodes[0]}' failed"
            )
            raise err

    def _compile_workflow(
        self, order: list[str], by_id: dict[str, Subtask], task_id: str
    ) -> WorkflowSpec:
        """Compile the planned subtask graph into a validated WorkflowSpec.

        Isolation wiring (PHASE_2_PLAN.md §9 / EG5): explicit path scopes from
        the planner pass through untouched - the scheduler serializes any
        overlap. Subtasks without scopes that share a role are placed on the
        same lane, so same-role workers form one serialized stream instead of
        interleaving over the shared workspace. Cross-role independent work
        still runs concurrently. Full per-node git worktrees remain deferred.
        """
        nodes: list[WorkflowNode] = []
        role_counts: dict[str, int] = {}
        for sid in order:
            sub = by_id[sid]
            if not sub.depends_on:
                role_counts[sub.assigned_role] = role_counts.get(sub.assigned_role, 0) + 1
        for sid in order:
            sub = by_id[sid]
            scoped = [s.strip() for s in (sub.path_scope or []) if s and s.strip()]
            # Shared lane only when this role actually has parallel-ready
            # siblings AND the planner gave no explicit territory.
            lane = (
                f"role:{sub.assigned_role}"
                if not scoped and role_counts.get(sub.assigned_role, 0) > 1
                else None
            )
            nodes.append(
                WorkflowNode(
                    id=sid,
                    type="agent",
                    persona=sub.assigned_role,
                    title=sub.title,
                    description=sub.description,
                    acceptance_criteria=list(sub.acceptance_criteria),
                    depends_on=[d for d in sub.depends_on if d != sid],
                    lane_id=lane,
                    path_scope=scoped or None,
                )
            )
        return WorkflowSpec(
            workflow_id=f"wf-{task_id}",
            name="compiled-plan",
            nodes=nodes,
            concurrency=ConcurrencyConfig(
                max_parallel_agents=self._settings.limits.max_parallel_subtasks,
                node_timeout_seconds=self._settings.limits.subtask_timeout_seconds,
                max_total_nodes=max(50, len(nodes)),
            ),
        )

    async def _execute_integration_node(
        self,
        *,
        spec_node: Any,
        workspace,
        tools: ToolExecutor,
        emit,
    ) -> str:
        """Deterministic consolidation for integration/fan_in nodes (§9).

        1. When the workspace is a git repository (repo-based runs receive an
           immutable baseline from _ingest_repository), the integrator's
           deterministic git services snapshot the consolidated state. Empty
           snapshots are skipped, so repeated passes stay idempotent.
        2. An optional node-level whole-product check command runs in the
           sandbox over the consolidated workspace; non-zero exit fails the
           node (typed evidence via ToolResult), containing dependents.
        """
        parts: list[str] = []
        git_dir = workspace / ".git" if hasattr(workspace, "__truediv__") else None
        if git_dir is not None and Path(git_dir).exists():
            service = GitIntegrationService(workspace)
            try:
                message = (
                    f"sia integration[{spec_node.id}]: consolidate upstream outputs"
                    if spec_node is not None
                    else "sia integration: consolidate upstream outputs"
                )
                commit = await asyncio.to_thread(service.commit_all, message)
                if commit:
                    parts.append(f"git snapshot {commit[:10]}")
                else:
                    parts.append("worktree already clean")
            except Exception as err:  # noqa: BLE001 - integration evidence, not a crash
                parts.append(f"git snapshot skipped ({type(err).__name__}: {str(err)[:120]})")
        else:
            parts.append(
                f"collected {len(spec_node.depends_on) if spec_node is not None else 0} upstream output(s)"
            )

        command = spec_node.check_command if spec_node is not None else None
        if command:
            joined = " ".join(str(c) for c in command)
            result = await tools.execute(
                "run_cmd", {"cmd": joined},
                request_id=f"integration:{spec_node.id}" if spec_node is not None else "integration",
            )
            passed = bool(result.ok) and result.exit_code == 0 and not result.timed_out
            await emit(
                "workflow.integration_check",
                node_id=spec_node.id if spec_node is not None else "",
                command=joined[:300],
                exit_code=result.exit_code,
                passed=passed,
            )
            head = (result.stderr or result.stdout or "").strip()[:200]
            parts.append(
                f"whole-product check {'passed' if passed else 'FAILED'} ({joined[:80]})"
                + (f" - {head}" if not passed and head else "")
            )
            if not passed:
                raise RuntimeError(
                    f"whole-product check failed for "
                    f"'{spec_node.id if spec_node is not None else '?'}': "
                    f"exit={result.exit_code}"
                )
        return "; ".join(parts)

    # -- quality loop ----------------------------------------------------------

    async def _build_only(
        self,
        *,
        run_id, subtask, sessions, emit,
        goal: str = "", workspace_files: list[str] | None = None,
    ) -> str:
        """Simple profile: single build pass, no LLM test/verify rounds.

        Deterministic acceptance remains the coder's own run_cmd verification;
        the human gate still reviews everything.
        """
        runtime = self._runtime
        existing_rows = await sessions.load_messages("coder", subtask.id)
        if existing_rows is not None:
            history = sessions.adopt("coder", subtask.id, existing_rows)
        else:
            seed = [
                ChatMessage(role="system", content=runtime.persona_system(
                    "coder", runtime.specs_for("coder"))),
                ChatMessage(role="user", content=build_subtask_prompt(subtask, files=[])),
            ]
            history = sessions.get("coder", subtask.id, seed=seed)
        agent_coder = runtime.make_agent("coder", emit)
        claim = await agent_coder.run_loop(
            history, llm_role=runtime.llm_role("coder"),
            run_id=run_id, subtask_id=subtask.id,
        )
        claim = str(claim)
        await sessions.flush()
        await emit(
            "quality.skipped",
            subtask_id=subtask.id,
            work_order_id=subtask.id,
            reason="team profile has no LLM quality loop",
        )
        return f"built (no quality loop): {claim}"

    async def _quality_loop(
        self,
        *,
        run_id, subtask, sessions, emit,
        human_requests: str = "", skills: SkillsLibrary | None = None,
        goal: str = "", workspace_files: list[str] | None = None,
        workspace: Path | None = None,
        attempt_step_gate: Any = None,
    ) -> str:
        """Bounded quality state machine (Stage 1 / Workstream 6), interpreted
        from the active TeamSpec (Stage 3): personas, tool bundles, step caps
        and budgets all come from data.

        Counts FIXES, not test rounds. Every applied fix - including the final
        permitted one - is re-tested. Tester and verifier failures enter the same
        diagnose -> routed-fix -> retest path with their evidence intact. Budget
        exhaustion while still failing emits a structured escalation bundle.
        """
        skills = skills or SkillsLibrary(self._settings.skills_dir)
        runtime = self._runtime
        max_fixes = max(
            0, min(self._team.quality_loop.max_fix_iterations,
                   self._settings.limits.max_fix_iterations)
        )
        step_gate = attempt_step_gate or self._step_gate(run_id, emit)

        # Resume support: adopt the persisted coder session (full replay; the
        # bounded recovery packet builder is available on DbSessionManager).
        existing_rows = await sessions.load_messages("coder", subtask.id)
        if existing_rows is not None:
            history = sessions.adopt("coder", subtask.id, existing_rows)
        else:
            seed = [
                ChatMessage(role="system", content=runtime.persona_system(
                    "coder", runtime.specs_for("coder"))),
                ChatMessage(role="system", content=(
                    "COMPILED CONTEXT - your authoritative working set for this task:\n"
                    + runtime.compile_coder_context(
                        goal=goal, subtask=subtask,
                        workspace_files=workspace_files or [],
                        human_requests=human_requests,
                    )
                )),
                ChatMessage(role="user", content=build_subtask_prompt(subtask, files=[])),
            ]
            history = sessions.get("coder", subtask.id, seed=seed)
        agent_coder = runtime.make_agent("coder", emit)
        claim = await agent_coder.run_loop(
            history, llm_role=runtime.llm_role("coder"),
            run_id=run_id, subtask_id=subtask.id,
        )
        claim = str(claim)
        await sessions.flush()

        fixes_used = 0
        while True:
            await self._checkpoint(run_id, emit)
            await emit("test.started", subtask_id=subtask.id, iteration=fixes_used + 1,
                       work_order_id=subtask.id)
            try:
                report = await phases.test_phase(
                    runtime,
                    subtask=subtask,
                    run_id=run_id,
                    previous_failures=previous_failures_text(fixes_used),
                    coder_claim=claim,
                    human_requests=human_requests,
                    iteration=fixes_used + 1,
                    emitter=emit,
                    step_checkpoint=step_gate,
                )
            except StructuredOutputError as err:
                report = TestReport(
                    passed=False,
                    summary=f"tester failed to produce a valid report ({err})",
                    bugs=[FoundBug(title="tester report generation failed", details=str(err)[:300])],
                )
            except AgentLoopExhausted as err:
                # Tester burned its whole step budget without finishing: degrade
                # to a failed round so the bounded fix path can respond.
                report = TestReport(
                    passed=False,
                    summary=f"tester exhausted its step budget ({err})",
                    bugs=[FoundBug(title="tester loop exhausted", details=str(err)[:300])],
                )
            await emit(
                "test.completed",
                subtask_id=subtask.id,
                work_order_id=subtask.id,
                iteration=fixes_used + 1,
                passed=report.passed,
                summary=report.summary,
                bug_count=len(report.bugs),
            )

            # WP-07C: a deterministic floor beneath the LLM evaluators. An agent
            # reporting success only requests a transition; code that does not
            # parse cannot be "verified" no matter how confident the tester is.
            # Runs on every round so a fix that breaks syntax is caught too, and
            # only over the files changed since the baseline, so a file the
            # repository already had can never fail the agent's work.
            from sia.core.build_gate import check_changes  # local: avoids import cycle

            if workspace is not None:
                gate = await asyncio.to_thread(check_changes, workspace)
                await emit(
                    "build_gate.completed",
                    subtask_id=subtask.id,
                    work_order_id=subtask.id,
                    iteration=fixes_used + 1,
                    passed=gate.ok,
                    scope=gate.scope,
                    files_checked=len(gate.checked),
                    files_unsupported=len(gate.unsupported),
                    findings=[f.path for f in gate.findings],
                )
                if not gate.ok:
                    if report.passed:
                        # Deterministic truth overrides a model's opinion, and
                        # the override is recorded, never silently applied.
                        await emit(
                            "build_gate.override",
                            subtask_id=subtask.id,
                            work_order_id=subtask.id,
                            iteration=fixes_used + 1,
                            reason="tester passed code that does not parse",
                        )
                    report = TestReport(
                        passed=False,
                        summary=gate.summary(),
                        bugs=[
                            FoundBug(title=title, details=details)
                            for title, details in (
                                f.as_bug() for f in gate.findings[:5]
                            )
                        ],
                    )

            if not report.passed:
                failures = [f"{b.title}: {b.details}" for b in report.bugs] or [report.summary]
                source = "tester"
                evidence = report
            elif not self._team.verify:
                # TeamSpec disables independent LLM verification (verify=false,
                # e.g. economy-style profiles): a tester pass closes the loop.
                # Deterministic acceptance evidence and the human gate remain.
                await emit(
                    "verification.skipped",
                    subtask_id=subtask.id,
                    work_order_id=subtask.id,
                    reason="team spec has verify disabled",
                )
                return f"passed after {fixes_used} fix(es): {report.summary}"
            else:
                # Tester passed - independent verification before accepting.
                try:
                    verdict = await phases.verify_phase(
                        runtime,
                        subtask=subtask,
                        run_id=run_id,
                        test_summary=report.summary,
                        human_requests=human_requests,
                        emitter=emit,
                        step_checkpoint=step_gate,
                    )
                except StructuredOutputError:
                    verdict = Verdict(
                        passed=False,
                        failures=["verifier could not produce a valid verdict (model output invalid)"],
                    )
                except AgentLoopExhausted as err:
                    verdict = Verdict(
                        passed=False,
                        failures=[f"verifier exhausted its step budget ({err})"],
                    )
                await emit(
                    "verification.completed",
                    subtask_id=subtask.id,
                    work_order_id=subtask.id,
                    passed=verdict.passed,
                    failures=verdict.failures,
                )
                if verdict.passed:
                    return f"verified after {fixes_used} fix(es): {report.summary}"
                failures = verdict.failures or ["verifier rejected the work"]
                source = "verifier"
                evidence = _failing_report(failures)

            # Shared failure handling - tester and verifier enter identically.
            if fixes_used >= max_fixes:
                await emit(
                    "escalation.requested",
                    subtask_id=subtask.id,
                    work_order_id=subtask.id,
                    source=source,
                    failures=failures,
                    fixes_used=fixes_used,
                    max_fixes=max_fixes,
                )
                raise QualityEscalation(
                    f"subtask '{subtask.title}' still failing after {fixes_used} fix(es); "
                    f"{source} failures: {'; '.join(failures)[:400]}"
                )

            await self._route_failure(
                run_id=run_id,
                subtask=subtask,
                failures=failures,
                evidence=evidence,
                sessions=sessions,
                history=history,
                emit=emit,
                iteration=fixes_used + 1,
                source=source,
            )
            fixes_used += 1

    async def _route_failure(
        self, *, run_id, subtask, failures, evidence: TestReport, sessions, history,
        emit, iteration, source: str,
    ) -> None:
        await emit("bug.found", subtask_id=subtask.id, iteration=iteration,
                   work_order_id=subtask.id,
                   bugs=[{"title": f, "details": ""} for f in failures],
                   source=source)
        try:
            proposal = await phases.diagnose_phase(
                self._runtime,
                subtask=subtask,
                evidence=evidence,
                run_id=run_id,
                emitter=emit,
                step_checkpoint=self._step_gate(run_id, emit),
            )
        except StructuredOutputError as err:
            # Diagnosis unavailable - route the raw failure to the coder anyway.
            proposal = FixProposal(
                root_cause=f"automatic diagnosis failed ({err})",
                fix_spec="Address the failing criteria described above directly.",
            )
        except AgentLoopExhausted as err:
            proposal = FixProposal(
                root_cause=f"automatic diagnosis exhausted its budget ({err})",
                fix_spec=(
                    "Investigate the failing checks yourself from the failure "
                    "details above, apply a minimal fix, and re-run them."
                ),
            )
        await emit("fix.proposed", subtask_id=subtask.id, iteration=iteration,
                   work_order_id=subtask.id,
                   root_cause=proposal.root_cause)
        await self._store.add_message(
            Envelope(sender="debugger", recipient="coder", type="fix.proposal",
                     payload=proposal.model_dump(), subtask_id=subtask.id),
            run_id=run_id,
        )
        # Route the fix back into the SAME coder session (context continuity)
        failure_report = _failing_report(failures)
        sessions.append(
            "coder",
            subtask.id,
            ChatMessage(role="user", content=format_fix_request(failure_report, proposal)),
        )
        agent_coder = self._runtime.make_agent("coder", emit)
        claim = await agent_coder.run_loop(
            history, llm_role=self._runtime.llm_role("coder"),
            run_id=run_id, subtask_id=subtask.id,
        )
        await sessions.flush()
        await emit("fix.applied", subtask_id=subtask.id, iteration=iteration, summary=str(claim)[:300],
                   work_order_id=subtask.id)


class QualityEscalation(RuntimeError):
    """Raised when the bounded quality budget is exhausted while still failing."""


class RunCancelled(RuntimeError):
    """Raised at cooperative checkpoints when the operator cancels a run."""


def _skills_ctx_debugger(settings: Settings) -> str:
    from sia.skills import SkillsLibrary

    return SkillsLibrary(settings.skills_dir).context_for_role("debugger")


def _sha256_json(obj: Any) -> str:
    payload = json.dumps(obj, sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _sia_git_commit() -> str | None:
    """Best-effort source revision of the running SIA codebase."""
    try:
        repo_root = Path(__file__).resolve().parents[2]
        out = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=repo_root,
            capture_output=True,
            timeout=15,
            check=False,
        )
        if out.returncode == 0:
            return out.stdout.decode("utf-8", errors="replace").strip()
    except Exception as err:  # noqa: BLE001 - provenance is best-effort
        print(f"[orchestrator] sia git commit unavailable: {err}")
    return None


def _failing_report(failures: list[str]) -> TestReport:
    return TestReport(
        passed=False,
        summary="; ".join(failures),
        bugs=[FoundBug(title=f) for f in failures],
    )


def previous_failures_text(fixes_used: int) -> str:
    return "" if fixes_used == 0 else (
        "A previous round failed; the coder claims to have fixed it. "
        "Verify the fixes specifically."
    )
