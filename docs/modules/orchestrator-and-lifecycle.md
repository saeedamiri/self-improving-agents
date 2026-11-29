# Orchestrator & Run Lifecycle

Audience: builders and verifiers working on `src/sia/core/orchestrator.py`, `phases.py`, `runtime.py`.

## Purpose

This module owns everything between "a goal string arrives" and "a run reaches
a terminal status" for one `run_id`: sandbox/workspace setup, planning,
compiling the plan into a `WorkflowSpec`, driving the `DAGScheduler`, running
the per-subtask build/test/diagnose/fix/verify state machine, parking for the
human approval gate, deploying, and firing the best-effort learning step.
`orchestrator.py` is the stateful conductor (one `Orchestrator` instance holds
all live runs, pause/cancel/resume control, and the watchdog).
`phases.py` holds the actual LLM-driven phase bodies (`research_phase`,
`test_phase`, `diagnose_phase`, `verify_phase`) as plain functions over a
`TeamRuntime` + `Subtask`, so a phase's behavior is fully determined by the
active `TeamSpec` rather than by per-role Python classes. `runtime.py`
(`TeamRuntime`) is the binding/resolution layer: it turns a `RoleBinding` from
the `TeamSpec` into a live `BaseAgent` + `ToolExecutor`, and exposes the
persona/prompt-compilation helpers every phase depends on
(`src/sia/core/runtime.py:62-244`).

## Key files

- `src/sia/core/orchestrator.py` — the `Orchestrator` class: run start/pause/resume/cancel/watchdog, the `execute()` run-lifecycle coroutine, the human-gate loop, subtask scheduling via `_run_subtasks`, the quality loop (`_quality_loop`/`_build_only`/`_route_failure`), review-bundle/patch writing, and `_learn`.
- `src/sia/core/phases.py` — stateless phase functions (`research_phase`, `test_phase`, `diagnose_phase`, `verify_phase`) that the orchestrator's quality loop actually calls; these are the maintained implementation.
- `src/sia/core/runtime.py` — `TeamRuntime`: resolves `RoleBinding`s to `BaseAgent`/`ToolExecutor` instances, compiles persona system prompts and coder context, and (separately, see Known Gotchas) carries its own near-duplicate `test_phase`/`diagnose_phase`/`verify_phase`/`coder_build`/`continue_coder_fix` methods that nothing in production calls.
- `src/sia/core/scheduler.py` (`DAGScheduler`, `NodeResult`) — not read in full for this doc, but is the generic executor `_run_subtasks` hands the compiled `WorkflowSpec` to; referenced at `src/sia/core/orchestrator.py:1144-1156`.
- `src/sia/core/events.py` (`EventLog`) — every lifecycle transition below is emitted through `log.emit(...)` / the `emit`/`emit_with_stats` closures defined in `execute()` (`src/sia/core/orchestrator.py:354-361`, `473-480`).

## How it works

Walkthrough of `Orchestrator.execute()` (`src/sia/core/orchestrator.py:339-754`), in the order things actually happen:

1. **Team resolution** — resolves the active `TeamSpec` (resume vs. explicit `team` vs. default `standard`), expands an `auto` shorthand via `expand_auto_team`, and persists it (`orchestrator.py:372-403`).
2. **Sandbox + workspace** — `create_sandbox` provisions the run's sandbox/workspace, pytest is best-effort installed, and an evaluation fixture or an ingested repository (`_ingest_repository`, `orchestrator.py:816-866`) seeds the workspace (`orchestrator.py:415-442`). Repo ingestion also creates an immutable git baseline commit used later for patch generation.
3. **Config manifest** — a redacted, hashed config snapshot is emitted as `run.config` for reproducibility (`orchestrator.py:444-452`).
4. **Runtime construction** — `ToolExecutor`, `DbSessionManager`, `SkillsLibrary`, and the run's `TeamRuntime` are built (`orchestrator.py:454-470`).
5. **Planning** — either restored from the durable store on resume (`orchestrator.py:490-512`), or produced by `PlannerAgent.plan()` after an optional bounded clarification round (`orchestrator.py:516-577`), or replaced entirely by a caller-supplied `WorkflowSpec` (`orchestrator.py:578-603`). Plan graphs are persisted via `store.save_plan_graph` for restart-resume.
6. **Human-gate loop** (`orchestrator.py:610-707`) — runs for up to `max_rounds = settings.limits.max_improvement_rounds` (`src/sia/config.py:36`, default 2) iterations:
   a. `_run_subtasks(...)` executes the whole plan/workflow through the `DAGScheduler` (`orchestrator.py:613-627`, scheduler invoked at `979-1172`).
   b. The run is marked `awaiting_approval`, a unified-diff patch and a hashed, immutable review bundle are written (`orchestrator.py:629-659`, bundle writer at `910-945`), and an `approval.requested` event is emitted.
   c. The coroutine blocks on an `asyncio.Future` set by `Orchestrator.decide()` until a human calls approve/reject/improve/cancel via the API (`orchestrator.py:222-228`, awaited at `660-662`).
   d. `approve` → `deploy()` runs (`orchestrator.py:687-692`); `reject`/`cancel` → terminal status set and loop breaks; `improve` → feedback is folded into `change_requests`, routed back into every non-researcher coder's session (`_route_change_requests`, `orchestrator.py:966-977`), and the loop repeats — unless `round_no == max_rounds`, in which case it force-terminates as `rejected` (`approval.exhausted`, `orchestrator.py:697-700`).
7. **Learning** — if `settings.learning_enabled` and the run ended `completed`/`rejected`, `_learn()` distills a digest into a `SkillManagerAgent` proposal, best-effort and never allowed to fail the run (`orchestrator.py:711-725`, `758-796`).
8. **Finalization** — `_finalize()` tears down the sandbox and retries persisting the terminal status up to 3 times (`orchestrator.py:947-962`), always run from a `finally` block so cancellation/interruption/exceptions all reach a durable terminal state.

**Per-subtask quality loop** (invoked once per DAG node from `execute_node` inside `_run_subtasks`, `orchestrator.py:1028-1142`):
- Researcher-role subtasks run once, no test cycle: `phases.research_phase` (`orchestrator.py:1078-1081`, body in `phases.py:16-41`).
- If `team.quality_loop.enabled` is false, subtasks go through `_build_only` — one coder pass, no LLM test/verify (`orchestrator.py:1085-1088`, `1296-1331`).
- Otherwise `_quality_loop` runs (`orchestrator.py:1090-1100`, body `1333-1504`): coder builds → `phases.test_phase` (`orchestrator.py:1392-1402`) → on failure, bounded fix loop via `_route_failure`→`phases.diagnose_phase`→same-session coder retry (`orchestrator.py:1506-1559`); on tester pass, `phases.verify_phase` runs unless `team.verify` is false, in which case verification is explicitly skipped with a `verification.skipped` event (`orchestrator.py:1431-1441`). Fix count (not test-round count) is capped by `max_fixes` (`orchestrator.py:1352-1355`); exceeding it raises `QualityEscalation` after emitting `escalation.requested` (`orchestrator.py:1478-1491`).
- Integration/fan_in workflow nodes bypass all of this and run `_execute_integration_node` instead — a deterministic git-snapshot + optional whole-product check command, no LLM involved (`orchestrator.py:1226-1292`).

## Builder notes

- **Evidence outranks confidence, concretely here**: a coder's `run_loop` return value (`claim`) is never itself accepted as success — it only becomes the prompt input to `phases.test_phase` (`orchestrator.py:1379-1402`), and a passing tester report only becomes input to `phases.verify_phase` unless `team.verify` is explicitly disabled (`orchestrator.py:1431-1475`). The loop only returns success from `_quality_loop` at `orchestrator.py:1441` (verify disabled) or `1472` (verify passed) — never on the coder's say-so alone.
- **Fix-loop cap**: `max_fixes = max(0, min(team.quality_loop.max_fix_iterations, settings.limits.max_fix_iterations))` (`orchestrator.py:1352-1355`); `settings.limits.max_fix_iterations` defaults to 3 (`src/sia/config.py:34`). The check happens *after* a failure is recorded (`orchestrator.py:1478`), and the docstring at `orchestrator.py:1341-1349` is explicit that fixes, not test rounds, are counted, and that the final permitted fix is still retested (the loop always calls `test_phase` again after `_route_failure` — see the `while True:` structure at `1387-1504`).
- **Improvement-round cap**: `max_rounds = settings.limits.max_improvement_rounds` (default 2, `src/sia/config.py:36`), enforced in the `for round_no in range(max_rounds + 1):` loop (`orchestrator.py:612`), with hard termination at `orchestrator.py:696-700` when `round_no == max_rounds` and the human still requested changes.
- **Session continuity**: a fix is routed back into the *same* coder session, not a new one — `_route_failure` calls `sessions.append("coder", subtask.id, ...)` then reuses the same `history` object passed in from `_quality_loop` (`orchestrator.py:1546-1556`). Same pattern for human "improve" feedback: `_route_change_requests` appends to the existing per-subtask coder session rather than starting fresh (`orchestrator.py:966-977`).
- **Resume/durability invariant**: on `resume=True`, the plan graph is loaded from the store, never regenerated (`orchestrator.py:490-512`), and already-`completed` work orders are precomputed as no-op `NodeResult`s fed into the scheduler rather than re-executed (`orchestrator.py:1013-1025`). Coder sessions are similarly reloaded via `sessions.load_messages(...)`/`sessions.adopt(...)` before falling back to a fresh seed (`orchestrator.py:1308-1317`, `1360-1377`).
- **Team-spec-driven dispatch**: `TeamRuntime.resolve_binding` decides whether a subtask's `assigned_role` maps to `researcher`/quality-loop/build-only, and `execute_node` branches purely on that + `team.quality_loop.enabled`/`team.verify` (`orchestrator.py:1076-1100`) — there are intentionally no per-role Python subclasses; new personas are data (`config/teams/*.yaml`), not new branches here.
- **Cooperative cancellation**: any long-running phase must go through `self._checkpoint(run_id, emit, phase)` (`orchestrator.py:201-220`) to honor pause/cancel; it's already threaded through the quality loop (`orchestrator.py:1388`) and the scheduler (`checkpoint=lambda phase: self._checkpoint(...)`, `orchestrator.py:1148`). A new long-running step added to this module that skips this hook will not be pausable/cancellable.

## Verifier checklist

- Does every new lifecycle transition still emit through the `emit`/`emit_with_stats` closures (`orchestrator.py:354-361`, `473-480`) so it lands in `events.jsonl` via `EventLog.emit`, rather than a bare `print` or a silently-swallowed side effect?
- Per `docs/VERIFIER_AUDIT_2026-08-26.md` finding B1 (fixed): does any new work-order-scoped event still carry `work_order_id` (see `subtask.started`/`subtask.completed` at `orchestrator.py:1032-1033`, `1129-1130` for the existing pattern) rather than burying the id only in payload?
- Are both loop caps still enforced at the same two points — `max_fixes` check at `orchestrator.py:1478` (fix loop) and `round_no == max_rounds` check at `orchestrator.py:697` (improvement rounds) — and not bypassed by a new code path that calls the coder/tester/verifier directly?
- Does `_quality_loop` still respect `team.verify` (skip verification, emit `verification.skipped`, `orchestrator.py:1431-1441`) instead of unconditionally calling `phases.verify_phase`? (This was audit finding A3 — already fixed, but easy to regress if someone adds a new call path to `verify_phase`.)
- Is `runtime.py`'s own `test_phase`/`diagnose_phase`/`verify_phase`/`coder_build`/`continue_coder_fix` still unused in production (`grep` confirmed zero callers under `src/` as of this doc)? If a change starts calling one of them instead of `phases.py`'s versions, verify the two implementations were reconciled first — see Known Gotchas.
- Does a new/changed transition preserve session continuity — i.e. does it append to the existing per-subtask `history`/session rather than creating a parallel one that would desync from what's persisted via `DbSessionManager`?
- Does a change to `_run_subtasks`/`_compile_workflow` preserve the "invalid specifications invoke no workers" invariant (`docs/ARCHITECTURE.md` §1) — i.e. does `WorkflowSpec`/`TeamSpec` validation still happen before any `execute_node` call, not lazily inside it?
- Is `_finalize` still reached on every exit path (normal completion, `RunCancelled`, `asyncio.CancelledError`, generic `Exception`) — check the `try/except/finally` structure at `orchestrator.py:726-754` wasn't narrowed?
- Does a new resume-related change keep `skip_completed` semantics intact — completed work orders must never re-execute after a restart (`orchestrator.py:501-510`, `590-600`, `1013-1025`)?

## Known gotchas

**Audit finding A1 (`docs/VERIFIER_AUDIT_2026-08-26.md`) — status as of this reading: partially fixed, core risk still present.**

The audit's literal crash bug is fixed: `TeamRuntime.tester_binding()` now
exists (`src/sia/core/runtime.py:134-135`) and `TeamRuntime.test_phase`
(`runtime.py:265`) no longer raises `AttributeError`. Re-verification in the
audit doc confirms this and the pinning test now passes.

However, the deeper issue the audit flagged — "the runtime's own copies
(`test_phase`/`diagnose_phase`/`verify_phase`) are an unmaintained
near-duplicate of `phases.py`" — is **still true today**. I confirmed by
grepping `src/` for any caller of `TeamRuntime.test_phase`,
`TeamRuntime.diagnose_phase`, `TeamRuntime.verify_phase`,
`TeamRuntime.coder_build`, or `TeamRuntime.continue_coder_fix`: there are
none. `orchestrator.py` exclusively calls the free functions in `phases.py`
(`phases.test_phase` at `orchestrator.py:1392`, `phases.diagnose_phase` via
`_route_failure` at `orchestrator.py:1515`, `phases.verify_phase` at
`orchestrator.py:1445`). The `TeamRuntime` methods at `runtime.py:210-352`
(`coder_build`, `continue_coder_fix`, `test_phase`, `diagnose_phase`,
`verify_phase`) are dead code that only got a minimal fix (adding the missing
`tester_binding` accessor) to stop it from crashing *if* someone starts
calling it — the two implementations were not reconciled or deduplicated.
Concretely, comparing `phases.test_phase` (`phases.py:48-90`) against
`TeamRuntime.test_phase` (`runtime.py:260-291`): the prompt construction and
`previous_failures` handling already differ (`phases.py`'s version accepts
and formats `previous_failures`/`iteration`/`step_checkpoint`; `runtime.py`'s
version has no `previous_failures` or `iteration` parameter at all and cannot
express "a previous round failed, verify this specific fix"). If anyone edits
one file's phase logic (e.g. adds a new field to the tester prompt in
`phases.py`) without touching `runtime.py`, or vice versa, the drift widens
further and the next person to (re)wire `runtime.py`'s copies into a call
path will silently reintroduce different behavior than what's actually been
tested. **Do not treat `runtime.py`'s `test_phase`/`diagnose_phase`/
`verify_phase`/`coder_build`/`continue_coder_fix` as the source of truth —
`phases.py` is.** If you need to change quality-loop phase behavior, change
`phases.py`, and either delete the dead `TeamRuntime` duplicates in the same
change or explicitly note in the PR that they were deliberately left
unsynced.

## Do not touch without

- Changing `settings.limits.max_fix_iterations` / `max_improvement_rounds` (`src/sia/config.py:34,36`) or `team.quality_loop.max_fix_iterations` without re-running `tests/integration/` and specifically any test exercising `_quality_loop`'s escalation path (`QualityEscalation` at `orchestrator.py:1488-1491`) and the improvement-round exhaustion path (`approval.exhausted`, `orchestrator.py:697-700`).
- Modifying the event envelope/schema (`EventLog.emit`, `src/sia/core/events.py`) without checking `scripts/replay_report.py` compatibility — `docs/ARCHITECTURE.md` §9 states replay reconstructs runs "from durable records alone," and audit finding B1 was specifically about event identity fields (`work_order_id`/`attempt_id`/`policy_bundle`) that replay/forensic tooling depends on.
- Changing the review-bundle shape (`_write_review_bundle`, `orchestrator.py:910-945`) or its hash without checking anything that verifies `review_bundle_sha256` against a signed approval (the audit's "Signed approvals" control-plane guarantee in `docs/ARCHITECTURE.md` §7 binds approvals to an artifact digest).
- Changing `_compile_workflow`'s lane assignment logic (`orchestrator.py:1174-1224`) without understanding the path-scope isolation contract in `docs/ARCHITECTURE.md` §1/§5 (PHASE_2_PLAN.md §9 EG5) — same-role subtasks without explicit `path_scope` are deliberately serialized onto one lane to avoid silent workspace overwrites.
- Wiring `TeamRuntime`'s dead duplicate phase methods (`runtime.py:210-352`) into any new call path without first diffing them against `phases.py`'s current implementations (see Known Gotchas) — they have already drifted on parameters like `previous_failures`/`iteration`.
- Changing `_checkpoint`/pause/cancel semantics (`orchestrator.py:129-220`) without verifying the watchdog (`_watchdog_tick`, `orchestrator.py:271-314`) and restart-resume (`resume_restarted`, `orchestrator.py:170-199`) paths still interoperate — these three mechanisms share the same `_controls`/heartbeat state.
