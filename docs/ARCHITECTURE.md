# SIA Architecture (as-built, through Phase 2 Stage 9 + Phase-0/1 work packages)

Status: reflects the committed system as of **2026-11-29**. Phase 1 and Phase 2
Stages 1–9 are built and exit-gate verified; the productization and hardening
packages `WP-01`–`WP-07D`, `WP-17`, `WP-19`, `WP-19A`, and `WP-20` are built
and described here (`WP-08` is an ongoing dogfooding program rather than a
single shipped feature). Nothing in
this document is forward-looking — anything not yet implemented is called out
explicitly as such. This document goes big picture first, then layer by layer.

**Companion documents:** [`SYSTEM_FLOWCHART.md`](SYSTEM_FLOWCHART.md) is the
same architecture as diagrams (start there if you prefer pictures);
[`../AGENTS.md`](../AGENTS.md) is the orientation map — what is real, what is
not, and what is next; [`modules/`](modules/README.md) holds the per-module
deep references you should read before editing any of this.

---

## 1. Big picture

SIA is a **governed execution engine for LLM work**. Everything the system
does — building software or running an office — is expressed as validated
data (specs), executed by one generic scheduler, gated by deterministic
policy, and recorded as durable evidence.

```
                        ┌──────────────────────────────────────────┐
   DASHBOARD (React)    │  feed · approvals · workflow editor ·     │
                        │  orgs/security · skills · models ·        │
                        │  autonomy · settings · metrics            │
                        └───────────────▲────────────────────────--┘
                                        │ REST + WebSocket (replay+live)
                                        │ shared-token auth (WP-01)
                        ┌───────────────┴──────────────────────────┐
   SERVER (FastAPI)     │  runs · teams · workflows · organizations │
                        │  support ops · secrets · connectors ·     │
                        │  action ledger · repos(GitHub) ·          │
                        │  improvement · models · autonomy ·        │
                        │  settings · /healthz (public)             │
                        └───────────────▲──────────────────────────┘
                                        │
                        ┌───────────────┴──────────────────────────┐
   ORCHESTRATION        │  Orchestrator: ingest → plan/compile →    │
                        │  DAGScheduler → quality phases → gates →  │
                        │  deploy → learning                        │
                        │  SupportRunner: ticket queues             │
                        └───▲───────────────▲───────────────▲──────┘
                            │               │               │
              ┌─────────────┴───┐   ┌───────┴──────┐  ┌─────┴──────────┐
   WORKERS    │ generic agents  │   │ integration  │  │ human gates    │
              │ (BaseAgent +    │   │ nodes (deter-│  │ (park until    │
              │  tool grants)   │   │ ministic)    │  │  operator      │
              └───────┬─────────┘   └──────────────┘  │  decides)      │
                      │                               └────────────────┘
        ┌─────────────┼──────────────┬──────────────────┬──────────────┐
   TOOLS   fs/exec/web (sandbox)     domain tools       connectors     documents
        │                             (support world)    (simulated|    (search_
        ▼                                                 HTTP|GitHub)   documents)
   SANDBOXES   Docker container | local worktree

   CONTROL PLANE (deterministic, never model-judged):
     policy validation · egress scopes · secret broker · signed approvals ·
     action ledger (idempotency/compensation) · circuit breakers · watchdog ·
     promotion gates · budget governors · access-token middleware

   GOVERNED IMPROVEMENT PLANES (all: mine → evaluate on frozen evidence →
   deterministic gate → human approval → canary → exact rollback):
     skills (Stage 7) · role models (Stage 8) · autonomy programs (Stage 9)

   STATE:
     PostgreSQL (runs/messages/sessions/work orders/attempts/breakers)
     events.jsonl per run (append-only, redacted, replayable)
     external-actions ledger · config/{teams,orgs,connectors} registries
     config/runtime_settings.json (WP-05) · config/models/active.json
     evals/fixtures corpus · skills library (git-versioned)
```

The four design invariants (from `PHASE_2_PLAN.md` §3) hold everywhere:

1. **Specifications, not prose, drive execution.** Plans, teams, workflows,
   and organizations are all compiled into versioned Pydantic specs that
   deterministic validators accept or reject *before* any worker starts.
2. **Evidence outranks confidence.** An agent saying "done" only requests a
   transition; completion requires evaluator evidence linked in durable
   records.
3. **Control services are not agents.** Scheduling, transitions, leases,
   permission checks, budgets, cancellation, approval verification, ordering,
   and rollback are plain deterministic code.
4. **Every runtime choice is versioned.** Registries are approved YAML;
   re-saving bumps versions and invalidates prior approvals; runs record what
   executed.

---

## 2. Execution identity & lifecycle

A run is identified by `run_id`; inside it, work units carry the four-part
identity `(org_id, run_id, agent_instance, work_order)` plus attempt ids.
Lifecycle of a standard coder run:

```
POST /api/runs {goal, repo_path?, mode/team/workflow?}
  → orchestrator.execute(run_id)
     → [optional] repo ingestion (copy, git baseline commit)
     → [optional] clarification check → awaiting_clarification ⇄ answers
     → plan: Planner LLM → TaskGraph (strict validation; invalid ⇒ zero workers)
            OR workflow input → synthesized graph (planner skipped)
     → compile to WorkflowSpec → DAGScheduler.run()
          - dependency-ready nodes launch concurrently (cap, stagger)
          - path_scope / lane_id ownership serialized (no silent overwrite)
          - node = one work order: bookkeeping → quality phases → bookkeeping
          - integration/fan_in nodes: deterministic merge + provenance
            (+ git snapshot commit + whole-product check via git_services)
          - human_gate nodes park; resolve via API/UI decision
          - failures contained: dependents skipped, lanes isolated
     → review bundle (diff + hashes) → approval.requested → HUMAN GATE
          approve | improve(+feedback → another round) | reject
     → deployer dry_run/local_copy (only after approval)
     → learning: SkillManager proposal (best-effort) → skill.proposed
     → run.finished(status)
```

Every arrow above emits redacted events to `runs/<run_id>/events.jsonl`
(schema-versioned envelope: event_id, monotonic seq that survives restarts,
ts, type, actor, org/run ids, causal parent) — the same stream fans out live
to WebSocket clients.

## 3. The quality loop (state machine)

Per subtask, interpreted from the team spec's flags:

```
build → deterministic build gate (syntax/parse check on changed files)
  fail & fixes_used < cap  → diagnose → routed fix (SAME session) → rebuild
  pass                     → evaluate(test)
    fail & fixes_used < cap  → diagnose → routed fix (SAME session) → re-evaluate
    fail & fixes_used == cap → structured escalation.requested
    pass                     → verify (independent re-check)
         verify fails        → typed failure → bounded diagnose/fix/evaluate
         verify passes       → human gate
```

Fixes are counted (not test rounds); the final permitted fix IS retested;
regression evidence passes through diagnosis unmodified. The deterministic
build gate (`WP-07C`) ensures non-parsing code cannot pass through LLM
evaluators to the human gate. Researcher personas run outside this loop
(exempt lane).

## 4. Teams, workers, tools

- `TeamSpec` (config/teams/*.yaml): role bindings `{id, base persona, tools,
  capabilities, model override}`, quality-loop/gates flags. Five built-in
  profiles: `auto` (default — deterministically expands to `simple` or
  `standard` per goal), `simple` and `economy` (no LLM quality loop),
  `standard`, and `advanced`. NL compiler produces drafts; nothing runs until
  approved.
- `TeamRuntime` instantiates generic `BaseAgent`s from role data — there are
  no per-role Python classes. A worker sees exactly: system prompt (persona +
  responsibilities), task prompt, and its granted tools.
- `ToolExecutor`: sandbox file/exec/web tools + plugin extra_tools with typed
  denials (`denied: not for you` vs `unknown`). Tool calls carry request_ids
  with idempotent replay protection. Results are dual-view: full truth
  persisted (auto-spilled to artifacts when large), redacted/truncated view
  rendered for the model.

## 5. Workflows (the graph vocabulary)

`WorkflowSpec` nodes: `agent | integration | human_gate | fan_out | fan_in`;
edges may carry conditions (evaluated per target). Enforced bounds:
concurrency cap, per-node timeouts (`timed_out` typed exit), retry budgets,
max_total_nodes (schema + runtime), empty graphs rejected. Cancellation marks
never-started nodes cancelled and contains dependents. The registry
(config/workflows) mirrors teams; the UI editor round-trips the same spec.

## 6. Organizations & domain plugins

- `OrganizationSpec` (config/orgs): departments, RoleSpecs (responsibilities,
  explicit tool grants, escalation targets), embedded WorkflowSpecs,
  SupportPolicy — thresholds live as DATA, never in prompts. Deterministic
  validation: duplicate/unknown refs, unstaffable personas, missing grants
  for declared capabilities, dangling escalation, policy conflicts. The NL
  compiler merges structural safety floors (refund gate, sensitive-comms gate)
  even if a draft forgets them; drafts require human approval per version.
- Plugin contract (`plugins/base.py`): persona bases, capability catalog,
  ToolDescriptors with risk classes + human-approval requirements, handler
  factory, protected evaluators.
- Support plugin (`plugins/support.py`): simulated customers/orders/KB/
  tickets; deterministic intake classification (sensitive markers, injection
  suspects, duplicate linking); customer text always fenced UNTRUSTED;
  policy enforced at the TOOL layer — refunds below threshold mint auto
  tokens, above threshold create pending human approvals; replies on
  sensitive tickets impossible without a human communication token.
  `SupportRunner` maps open tickets to scheduler nodes (lane per role stream),
  ends in a deterministic ops-report node.

## 7. Security stack (control plane)

| Piece | Guarantee |
|---|---|
| Secret broker | values keyed (org, connector, name); access only via short-lived scoped leases; values never returned by any API; server-stored values register with the process-wide `default_redactor()` so leaks mask before persistence (including spilled artifacts) |
| Signed approvals | HMAC-SHA256 tokens binding kind+subject+artifact digest, TTL, single-use; typed Forged/Expired/Replayed |
| Egress guard | deny-by-default hosts/methods/data-classes/rate, checked BEFORE any I/O |
| Action ledger | append-only JSONL attempted→succeeded/failed/replayed under idempotency keys; compensation entries linked; records redacted, carry org/actor/approval/digest |
| Connectors | simulated + real HTTP adapters share one contract (parity-tested against a real socket); staged/live mutations need env-enabled flag AND a signature matching the content digest |
| Canary | registering snapshots the prior bundle; failed probe restores it COMPLETELY |
| Repo connector (WP-06) | `RepoConnector` — a NEW contract parallel to `SupportConnector`, not an extension of it (the method shapes do not overlap). GitHub PAT auth; every mutation goes through `ExternalActionBridge.mutate`, never called directly, so opening a PR follows the same request → approve → execute path as a refund |
| Access control (WP-01) | `AccessTokenMiddleware`: with `SIA_ACCESS_TOKEN` set, every HTTP request and WebSocket upgrade must carry it; `/healthz` is the only public path and leaks nothing. Unset = fully open, preserving local dev behavior |
| Sandbox & ingestion boundaries (WP-07B/D, WP-20) | Deny-by-default repository ingestion (`ingest.allowed_roots`, symlinks resolved); credential files (`.env`, `.pem`, `.key`, etc.) excluded from ingested workspaces and repository maps; local sandbox shell receives an allowlisted environment rather than inheriting host secrets |

The uniform rule: **a consequential external action passes policy → signed
approval → egress guard → secret lease → ledger, in that order, and any one of
them fails closed before I/O happens.** See
[`SYSTEM_FLOWCHART.md`](SYSTEM_FLOWCHART.md) §4 for the same sequence as a
diagram.

## 8. Durability & recovery

Durable sessions (four-part identity) reload on resume; heartbeats + a
watchdog auto-pause stale runs; provider circuit breakers persist in
Postgres; startup sweep marks orphaned runs interrupted; `/resume-restart`
replays plans, skips completed work orders, and never duplicates recorded
side effects (demonstrated across force-killed processes). Retention pruning
(`scripts/prune_runs.py`) keeps events by default, heavy dirs prunable.

## 9. Observability planes

Events/logs (what happened, durable order), traces (causal links incl. every
LLM attempt/retry/route decision), metrics (`/api/metrics` aggregates),
evidence (immutable review bundles, patches, replay reports).
`scripts/replay_report.py` reconstructs any run from durable records alone
and verifies integrity — the demo close-out ritual.

## 10. Self-improvement: skills (Stage 7)

Two channels feed the same library, and both end at a human.

**The lightweight channel.** Terminal runs produce digests → `SkillManager`
proposes playbooks (deliberately biased toward proposing *nothing*) →
proposals queue behind a human gate → approved playbooks land in the
git-versioned skills library and are retrieved into worker prompts by role
relevance. Retrieval is **active-only**: a candidate or rolled-back playbook
never reaches a prompt.

**The measured channel** (`core/episodes.py`, `eval_suite.py`,
`promotion.py`). Real run journals are mined into episodes carrying the
verified flag, evaluator/worker failure cause, and the human decision signal.
Episodes cluster by failure mode; a cluster can author a candidate playbook.
The candidate is scored on a **frozen eval suite** with held-out, regression
and irrelevant splits, both arms in identical envelopes. Promotion then passes
a deterministic gate — safety scanners, duplicate consolidation, and
suite-hash tamper detection, which refuses a comparison run against a mutated
suite — followed by human approval, a canary, and byte-exact rollback that
removes the seat entirely.

Retrieval budget note: `SkillsLibrary.context_for_role()` injects every active
playbook for a role into *every* task that role runs, under a fixed character
cap. That is why deep module documentation lives in `docs/modules/` and not in
`skills/` — see [`modules/README.md`](modules/README.md).

> **Status, stated plainly:** the machinery above is implemented, tested and
> demonstrated end to end, but only on demo fixtures. Every episode currently
> in `skills/episodes/` is `ep-demo*`. No real production corpus has been run
> through the full promotion loop yet.

## 11. Self-improvement: role models (Stage 8)

`core/tuning/` applies the identical shape to model weights instead of
prompts. `dataset.py` builds governed training sets from **verified episodes
only**, enforcing consent, licensing, redaction, decontamination against the
eval suite, and project/time separation — a rejected run is evidence, never
training data. `registries.py` validates reproducible adapter builds;
`adapters.py` provides pluggable build backends with DPO/RL method guards;
`comparison.py` runs identical-envelope champion/challenger on the frozen
suite. Promotion requires human approval plus a canary with instant fallback,
and pins decontamination evidence to the exact suite revision the comparison
ran on — a stale or missing pin fails closed.

Promoted routes actually serve: `LLMClient` overlays the `ActivePolicyStore`
entry per role (provider plus primary model, configured fallbacks preserved,
unknown-provider overlays fail closed). It applies on the next call, and
rollback restores the prior route instantly.

## 12. Bounded autonomy (Stage 9)

`core/autonomy/` turns signals into governed, multi-day work without ever
letting the system widen its own leash.

- `proposals.py` mines improvement proposals deterministically from failure
  clusters, stale components, operational signals and org goals, under strict
  eligibility — low-risk and in-scope only; anything else is refused.
- `programs.py` runs them as governed programs with **hard budgets that pause
  rather than overrun** (only an authorized increase resumes), byte-exact
  checkpoints that survive a forced restart, self-pausing periodic human
  review that requires a *named* reviewer, repeated-failure escalation, and
  hash-chained immutable lineage.
- `monitors.py` watches drift, quality, safety, cost, intervention rate and
  policy staleness, surfacing alerts at `/api/autonomy/alerts`.
- Shadow admission is available for low-risk candidates only, and couples to
  the live `ActivePolicyStore`: an upstream route promotion makes prior
  evidence **stale**, and the next admission is refused on that basis.

There is no code path by which a program grants itself more budget, scope or
time.

## 13. Operations layer (Phase-0/1 work packages)

The productization packages that made the system showable outside a developer
laptop:

| Package | What it added |
|---|---|
| WP-01 | `server/auth.py` — shared-token middleware over HTTP and WebSocket; `/healthz` exempt |
| WP-02 | `Dockerfile.app` + compose `app` service (sandbox resolves to `local` inside the container, so no Docker-in-Docker); a real `/healthz` probe |
| WP-03 | Latency explanation in the dashboard feed for slow free/local models (note: the original `fast_roles` auto-switch on `OPENAI_API_KEY` was removed in `WP-19`; `config.py` now rejects `fast_roles` so no env var can silently select a paid model) |
| WP-05 | `core/runtime_settings.py` — file-backed provider keys and role routes changeable at runtime through `/api/settings/*`, no SSH and no restart. Deliberately file-backed rather than Postgres: `LLMClient` is constructed synchronously from ~8 call sites, and threading an async store through all of them would be a far larger change to an audited core than the goal requires. Single-operator scope; multi-tenant settings stay out until WP-12 |
| WP-06 | `plugins/connectors/github.py` — patch to pull request through the existing external-action path |
| WP-07 | Plain-language error surfacing (`web/src/plainLanguage.ts`) so a raw `circuit_open` event does not reach an operator untranslated |
| WP-07A–D | Repository-map walk pruning (`WP-07A`), credential-file exclusion from ingested workspaces (`WP-07B`), deterministic syntax/parse build gate on agent-changed files (`WP-07C`), and allowlisted sandbox subprocess environment (`WP-07D`) |
| WP-17 | `documents/store.py` — paragraph-chunked ingestion with TF-IDF relevance and real provenance (source file, line range, nearest heading), exposed as the opt-in `search_documents` tool. Deliberately dependency-light; an embedding backend can sit behind the same contract later without changing any caller. Known limitation: natural-language questions rank worse than source-phrased queries |
| WP-19 / 19A | Local Ollama defaults (`qwen2.5-coder:7b`), live provider/model discovery & switching in Settings, and selectable Claude via the local Claude Code CLI (`src/sia/llm/claude_cli.py`, subscription-billed, token supplied per run and never persisted) |
| WP-20 | Repository selection from the dashboard and deny-by-default `ingest.allowed_roots` boundary (relative roots anchored to the repository, symlinks resolved) |

**Persistence caveat:** `config/runtime_settings.json` and
`config/models/active.json` live on disk. On a hosting platform without a
persisted volume they are ephemeral — bind-mount `config/` the way
`docker-compose.yml` already bind-mounts `runs/` and `skills/`.

## 14. Known architectural gaps

Stated here so nobody rediscovers them by surprise:

- **No multi-tenancy.** `organization_id` appears nowhere in `src/`. Runs,
  sessions and skills are globally visible. Scoped to WP-12, not started.
- **Auth is one shared token.** No users, roles, RBAC or SSO.
- **The action ledger is at-least-once** under a crash between a side effect
  and its write — documented, not silently assumed away.
- **Retrieval is TF-IDF, not embeddings** (WP-17 scope decision).
- Research-lane depth and speculative plans remain deferred by recorded scope
  decisions.

## 15. Where things live

See the repository map in [`../README.md`](../README.md#repository-layout) and
the annotated version in [`../AGENTS.md`](../AGENTS.md#7-repository-map), the
visual flowcharts in [`SYSTEM_FLOWCHART.md`](SYSTEM_FLOWCHART.md), the security
model in [`SECURITY_AND_DEPLOYMENT_NOTE.md`](SECURITY_AND_DEPLOYMENT_NOTE.md),
and per-module deep references (each with a Verifier checklist and known
gotchas) in [`modules/`](modules/README.md).
