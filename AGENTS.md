# AGENTS.md — Technical Orientation for Contributors and Coding Agents

Read this first. It maps what this repository is, what it can and cannot do
today, which doc answers which engineering question, and the architectural
invariants every change must preserve.

Last verified against the code: **2026-11-29**.

---

## 1. What this is, in one paragraph

**SIA (Self-Improving Agents) is a governed execution engine for LLM work.**
Everything the system does is expressed as **validated specs** (`TaskGraph`,
`TeamSpec`, `WorkflowSpec`, `OrganizationSpec`), executed by **one generic DAG
scheduler**, gated by **deterministic control code that is never
model-judged**, and recorded as **append-only, redacted evidence** you can
replay after the fact.

Two application shapes ride the same engine:

- **Software work** — a goal becomes a plan, parallel workers build, a
  deterministic build gate checks syntax, a tester checks acceptance criteria,
  a debugger's fixes route back into the *same* worker session, an independent
  verifier re-checks, a human approves, then it deploys.
- **Non-software operations** — describe an organization in plain language,
  get a compiled `OrganizationSpec`, and generic workers process a live ticket
  queue with refunds and sensitive communications gated by signed,
  artifact-bound approval tokens.

There are **no per-role Python classes**. A "Coder" is a role binding in a
spec, instantiated as a generic `BaseAgent` with a persona and a tool grant.

See [`docs/SYSTEM_FLOWCHART.md`](docs/SYSTEM_FLOWCHART.md) for the visual
version of all of the above.

---

## 2. Where to go for what

| Your question | Read this |
|---|---|
| How does the system work, as built? | [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) |
| Show me the shape of it, visually | [`docs/SYSTEM_FLOWCHART.md`](docs/SYSTEM_FLOWCHART.md) |
| How do I install and use it? | [`docs/USER_GUIDE.md`](docs/USER_GUIDE.md) · [`README.md`](README.md) |
| What is the security & self-hosting model? | [`docs/SECURITY_AND_DEPLOYMENT_NOTE.md`](docs/SECURITY_AND_DEPLOYMENT_NOTE.md) · [`SECURITY.md`](SECURITY.md) |
| I am about to modify module X | [`docs/modules/README.md`](docs/modules/README.md) — per-module deep references with Builder notes, Verifier checklists, and Known gotchas |
| How do I contribute? | [`CONTRIBUTING.md`](CONTRIBUTING.md) |

**Note on `skills/`:** `skills/` at the repo root is **SIA's own runtime
playbook library** — the self-improvement artifact it produces and retrieves
for worker prompts. Developer and contributor documentation lives in
`docs/modules/`.

---

## 3. What is implemented today

| Area | Capability |
|---|---|
| **Execution** | Planner → parallel DAG-scheduled subtasks → deterministic build gate + capped quality loop (build/test/diagnose/fix in the *same* session) → independent verifier → human gate → deploy (`dry_run` / `local_copy`) |
| **Evidence** | Schema-versioned, redacted, append-only `runs/<id>/events.jsonl` (including redacted spilled artifacts/previews) with monotonic `seq` surviving restarts; dual-view typed tool results; every LLM attempt/retry/route recorded; immutable review bundles; `scripts/replay_report.py` reconstructs any run from durable records alone |
| **Durability** | Durable sessions under four-part identity, pause/resume/cancel/clarify, watchdog auto-pause, provider circuit breakers in Postgres, crash recovery across process restarts |
| **Teams** | `TeamSpec`-as-data profiles (`auto` / `simple` / `economy` / `standard` / `advanced`), NL team compilation, tool denial enforced at the tool layer, deterministic validation before any worker starts |
| **Workflows** | `WorkflowSpec` graph vocabulary (`agent` / `integration` / `human_gate` / `fan_out` / `fan_in`), concurrency and budget caps, parking gates, deterministic git-backed integration nodes, registry + dashboard editor on the same spec the scheduler executes |
| **Organizations** | Plain language → validated `OrganizationSpec` with clarification and structural safety floors; customer-support domain plugin with policy enforced as *data* at the tool layer; ticket queues through the generic scheduler |
| **Security** | Secret broker wired to process-wide `default_redactor()` (values never returned by any API), HMAC signed artifact-bound single-use approvals, deny-by-default egress guard checked before I/O, idempotent append-only action ledger with compensation, canary with complete rollback, deny-by-default `ingest.allowed_roots`, credential-file exclusion on repo ingestion, allowlisted local sandbox env |
| **Self-improvement** | Episode mining → failure clustering → frozen eval suites (held-out / regression / irrelevant splits) → deterministic promotion gate (safety scanners, duplicate consolidation, suite-hash tamper detection) → canary → byte-exact rollback |
| **Model tuning** | Governed datasets (consent, licensing, redaction, decontamination, project and time separation), reproducible adapter builds, identical-envelope champion/challenger on the frozen suite, approval + canary promotion with instant fallback, evidence-backed NO-GO |
| **Autonomy** | Deterministically mined proposals under strict eligibility, multi-day governed programs with hard budgets that pause instead of overrunning, byte-exact checkpoints, self-pausing periodic human review, hash-chained immutable lineage, drift / quality / safety / cost monitors |
| **Integrations** | GitHub connector (PAT auth; patch → PR via request / approve / execute), simulated ↔ real HTTP connector parity, TF-IDF document ingestion with citation provenance (`search_documents` tool) |
| **Operations** | Shared-token auth (`SIA_ACCESS_TOKEN`) on HTTP and WebSocket with `/healthz` exempt, Docker image, runtime-configurable provider keys and role routes (no restart), local Ollama defaults, selectable Claude via local CLI (run-scoped token), plain-language error surfacing, five self-playing product tours at `?demo=1` |

---

## 4. Known limitations

- **No multi-tenancy.** `organization_id` isolation is not implemented in `src/`.
  Runs, sessions, and skills are globally visible within an instance.
- **Auth is a single shared token.** No per-user accounts, roles, RBAC, or SSO.
- **Self-improvement fixtures.** Episodes currently checked into
  `skills/episodes/` are demo fixtures (`ep-demo*`); the governance machinery is
  tested end to end, but not yet proven across a large real-world task corpus.
- **Small local models.** `qwen2.5-coder:7b` is the zero-cost offline default,
  but editing large existing files typically requires a larger local or hosted
  model.
- **Connectors.** Generic HTTP contract (`SupportConnector`) and GitHub PR
  connector (`RepoConnector`) are shipped; Jira/Slack/Stripe are not built yet.
- **Retrieval is TF-IDF, not embeddings.** Natural-language questions rank lower
  than source-phrased queries until an embedding backend is added behind
  `DocumentCorpus`.

---

## 5. Working agreements

1. **Honesty over completeness.** Document real limits, open gaps, and what was
   actually verified rather than smoothing over failures.
2. **Never relax a human gate.** Consequential side effects, deployments, and
   promotions must remain gated by explicit human decisions.
3. **Evidence outranks confidence.** An agent saying "done" only *requests* a
   transition. Completion requires linked evaluator evidence in durable
   records.
4. **Control services are not agents.** Scheduling, transitions, leases,
   permission checks, budgets, cancellation, approval verification, and
   rollback are deterministic Python code, never model-judged.
5. **Specs, not prose, drive execution.** Add capabilities by extending
   validated specs and validators, not by special-casing roles in Python.
6. **Pin defects with tests.** Reproduce bugs with a failing regression test
   before fixing them, and keep the test in the offline suite.
7. **Verify artifacts, not just code.** Inspect actual logged events, workspace
   listings, and sandbox output when verifying security or execution behavior.

---

## 6. Running & verifying

```bash
docker compose up -d db                                  # Postgres on :5434
uv sync                                                  # or pip install -e .
cd web && npm install && npm run build && cd ..          # first time only
uv run uvicorn server.main:app --port 8080
```

Dashboard at <http://localhost:8080> (demo tours at `?demo=1`). Defaults run
locally on Ollama (`qwen2.5-coder:7b`); configure hosted keys or switch models
live in the dashboard **Settings** dialog (no env var silently switches to a
paid model).

```bash
uv run pytest -m "not live" -q                           # 439 passing with Postgres
uv run ruff check src/ server/ scripts/ tests/           # lint
uv run python -m sia.llm.probe                           # provider health table
uv run python scripts/replay_report.py <run_id>          # forensic replay
uv run python scripts/tour_smoke.py                      # 5 self-playing UI tours
cd web && npm run lint && npm run build                  # frontend check
```

Tests marked `live` call real providers or Docker and are skipped without
credentials/daemon.

---

## 7. Repository map

```
src/sia/
  core/orchestrator.py      run lifecycle: ingest -> plan -> schedule -> gates -> deploy -> learn
  core/build_gate.py        deterministic syntax/parse gate on agent-changed files
  core/scheduler.py         generic DAG scheduler (parallel lanes, gates, budgets)
  core/{teams,runtime,phases}.py    TeamSpec profiles + generic worker runtime
  core/context.py           bounded, deterministic context compiler for worker prompts
  core/{workflows,organizations,support_runner}.py   spec registries + NL compilers
  core/{secrets,approval_signing,action_ledger,action_control}.py   security stack
  core/{episodes,eval_suite,promotion}.py            skill self-improvement governance
  core/tuning/              governed datasets, adapter builds, champion/challenger
  core/autonomy/            mined proposals, governed programs, budgets, monitors
  core/{store,broker,events,redaction,breaker,sessions*}.py   persistence & durability
  core/runtime_settings.py  runtime provider keys / role routes
  plugins/                  domain plugin contract, simulated support world
  plugins/connectors/       simulated + real HTTP adapters, github.py
  documents/store.py        document ingestion + TF-IDF retrieval with citations
  agents/, tools/, sandbox/, schemas/, llm/
server/{main.py,auth.py}    REST + WebSocket API, shared-token middleware
web/                        React dashboard (feed, workflows, orgs, skills, models, autonomy, settings)
config/                     settings.yaml + approved teams/orgs/connectors registries
skills/                     SIA's runtime playbook library
evals/fixtures/             versioned demo & regression fixtures
scripts/                    demos, forensic replay, tours, probes
docs/                       architecture, flowcharts, user guide, security guide, module docs
runs/<run_id>/              per-run workspace + events.jsonl (runtime output, gitignored)
```
