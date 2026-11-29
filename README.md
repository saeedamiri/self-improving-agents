# SIA — Self-Improving Agents

[![License](https://img.shields.io/badge/License-Apache_2.0-blue.svg)](LICENSE)
[![CI](https://github.com/saeedamiri/self-improving-agents/actions/workflows/ci.yml/badge.svg)](https://github.com/saeedamiri/self-improving-agents/actions/workflows/ci.yml)
[![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue.svg)](pyproject.toml)

A **governed multi-agent execution engine** where teams of LLM workers plan,
build, test, debug, verify, and deploy software collaboratively — and run
bounded non-software operations — gated by deterministic control code, human
approvals, and replayable forensic evidence.

You give it a goal (or point it at a local repository). A **Planner** compiles
a validated task graph, generic workers execute independent subtasks in
parallel inside isolated sandboxes, a **deterministic build gate** checks
syntax, a **Tester** checks acceptance criteria, a **Debugger** isolates root
causes and routes fixes back into the *same* worker session, an independent
**Verifier** re-checks the result, and a **human** approves, requests changes,
or rejects through the dashboard before anything deploys.

The same engine also runs **non-software organizations**: describe a company
in plain language, compile a validated `OrganizationSpec`, and process a live
support ticket queue where refunds and sensitive communications are enforced
at the tool layer and gated by signed, artifact-bound human approval tokens.

> **Try the interactive dashboard tour in 30 seconds (no LLM or DB needed):**
> once running, open `http://localhost:8080/?demo=1` and click **▶ Tour** for
> five self-playing walkthroughs of the real UI.

---

## How a run works

```
goal ──► Planner ──► TaskGraph (subtasks + acceptance criteria)
              │
              ▼
   generic DAG scheduler (WorkflowSpec):
   dependency-ready subtasks run CONCURRENTLY under caps,
   path-scope / lane isolation, bounded retries, typed timeouts
              │
              ▼
    per subtask, quality loop (capped):
      Coder builds ──► Build gate (parse) ──► Tester runs checks ──► fail? ──► Debugger diagnoses
              ▲                                                                     │ FixProposal
              └─────────────────── routed back into SAME worker session ◄───────────┘
                                                  │ passes
                                                  ▼
                                           Verifier re-checks independently
                                                  │ pass
                                                  ▼
        run parks in `awaiting_approval` ──► HUMAN GATE
             │ approve            │ improve (+feedback)      │ reject
             ▼                    ▼ (rebuild round, re-gate)  ▼
         Deployer              back to quality loop       run rejected
   (dry_run | local_copy)
             ▼
        run.finished ──► skill proposal (best-effort learning)
```

Key mechanics:

- **Generic execution core** — every run (coder plan, support ticket queue, or
  explicit workflow graph) compiles to one validated `WorkflowSpec` and
  executes through the same DAG scheduler. No per-role Python subclasses.
- **Session continuity** — bug fixes return to the original worker with full
  context preserved; sessions persist durably across restarts.
- **Evidence outranks confidence** — typed tool results (exit codes, timeouts,
  dual persisted-vs-model-visible views), LLM call traces, review bundles, and
  forensic replay (`scripts/replay_report.py`).
- **Deterministic control plane** — scheduling, policy validation, build gate,
  egress guard, signed approval verification, budgets, and rollback are plain
  Python, never model-judged.
- **Human gates everywhere it matters** — verified work never ships without an
  explicit decision; consequential external actions require signed,
  artifact-bound, single-use approval tokens.
- **Append-only redacted logging** — `runs/<run_id>/events.jsonl` records the
  full lifecycle (redacted before persistence, including spilled artifacts);
  PostgreSQL stores runs, messages, sessions, work orders, attempts, and
  provider circuit breakers.

---

## Tech stack

| Concern | Choice |
|---|---|
| Language | Python >= 3.11, asyncio |
| Framework | Custom lightweight core (no LangGraph/CrewAI) |
| LLM access | OpenAI-compatible client for **Ollama** (local, default), **OpenAI**, **OpenCode Zen** (`https://opencode.ai/zen/v1`), plus local **Claude Code CLI** (`claude` provider, run-scoped token); per-role model map with fallback routes |
| Structured output | Pydantic schemas + prompt-validate-retry (`complete_structured`) |
| State | PostgreSQL via asyncpg pool (JSONB payloads) + append-only JSONL event log |
| Sandbox | Docker container per run (`python:3.12-slim`), local-worktree fallback with allowlisted env |
| Server | FastAPI + WebSocket live event streaming + optional shared-token auth (`SIA_ACCESS_TOKEN`) |
| Dashboard | React 19 + Vite + TypeScript + Tailwind CSS 4, oxlint |
| Testing | pytest (+pytest-asyncio), ruff |

---

## Repository layout

```
config/settings.yaml             # providers (${ENV} refs), role->model map, limits,
                                 #   ingest.allowed_roots, sandbox/deploy config, db DSN
config/{teams,orgs,connectors}/  # versioned registries (approved YAML specs)
docker-compose.yml               # local dev PostgreSQL on host port 5434 + app service
src/sia/
  llm/{client,claude_cli,probe}.py # multi-provider client, retries, traces, fallback routes
  core/orchestrator.py           # run lifecycle: ingest -> plan -> schedule -> gates -> deploy -> learn
  core/build_gate.py             # deterministic syntax/parse gate on agent-changed files
  core/scheduler.py              # generic DAG scheduler (parallel lanes, gates, budgets)
  core/{teams,runtime,phases}.py # TeamSpec-as-data profiles + generic worker runtime
  core/workflows.py              # workflow registry (validate/save/approve/compile)
  core/organizations.py          # org registry + NL compiler with clarification
  core/support_runner.py         # ticket queues through the generic scheduler
  core/{secrets,approval_signing,action_ledger,action_control}.py  # security stack
  core/tuning/                   # governed datasets, registries, adapter builds, champion/challenger
  core/autonomy/                 # mined proposals, governed multi-day programs, budgets, monitors
  core/git_services.py           # deterministic merge ordering + conflict records
  core/{sessions,sessions_db}.py # durable sessions under four-part identity
  core/{store,broker,events,redaction,breaker}.py  # persistence, WS pub/sub, redaction
  core/runtime_settings.py       # runtime provider keys & role overrides
  documents/store.py             # document ingestion + TF-IDF retrieval with citations
  plugins/{support,base}.py      # domain-plugin contract + simulated support world
  plugins/connectors/            # simulated + real HTTP adapters, GitHub PR connector
  agents/, tools/, sandbox/      # base agent loop, planner prompts, tool executor, sandboxes
  schemas/                       # TaskGraph, TeamSpec, WorkflowSpec, OrganizationSpec, ...
server/{main.py,auth.py}         # REST + WebSocket API, shared-token auth, serves web/dist
web/                             # React dashboard (feed, workflows, orgs, skills, models, autonomy, settings)
scripts/                         # runnable end-to-end demos, forensic replay, UI tour runner
evals/fixtures/                  # versioned demo & regression fixtures
skills/                          # SIA's runtime playbook library (versioned playbooks + demo fixtures)
tests/                           # offline pytest suite + cross-stage integration tests
docs/                            # architecture, flowcharts, user guide, security guide, module docs
runs/<run_id>/                   # per-run workspace snapshots + events.jsonl (runtime, gitignored)
```

---

## Getting started

### Prerequisites

- Python >= 3.11 ([uv](https://docs.astral.sh/uv/) recommended, or venv/pip)
- Docker Desktop (for local PostgreSQL and container sandboxes; falls back to
  local sandbox execution when unavailable)
- Node.js >= 18 — required once to build the dashboard (`web/dist` is not committed)

### 1. Configure

```bash
cp .env.example .env        # optional — defaults run locally on Ollama
```

Out of the box (`config/settings.yaml`), every role defaults to **local Ollama**
(`qwen2.5-coder:7b`) — free, offline, no account, and no API key required:

```bash
ollama pull qwen2.5-coder:7b
```

To use a hosted model or a Claude subscription instead:

- Open **Settings** in the dashboard to add provider keys and switch active or
  per-role models live (no restart needed), **or** set `OPENAI_API_KEY` /
  `OPENCODE_API_KEY` in `.env` and update `roles` in `config/settings.yaml`.
- To use Claude via the local Claude Code CLI (`claude` provider), select
  `claude` in Settings and supply a per-run token (`claude setup-token`, held
  only in memory and never persisted) or rely on `claude auth login`.
- Nothing switches to a paid model automatically — a paid model is only ever
  used when explicitly selected.

### 2. Start the database and install

```bash
docker compose up -d db                      # PostgreSQL on localhost:5434 (sia/sia)
uv sync                                      # or: pip install -e .
```

### 3. Build the dashboard (first time)

```bash
cd web && npm install && npm run build && cd ..
```

(`npm run dev` provides hot-reload development against the running API.)

### 4. Run the server

```bash
uv run uvicorn server.main:app --port 8080
# or directly:
#   macOS/Linux: .venv/bin/python -m uvicorn server.main:app --port 8080
#   Windows:     .venv\Scripts\python.exe -m uvicorn server.main:app --port 8080
```

Open **http://localhost:8080**.

### Run in Docker (alternative)

Server, dashboard, and database can run containerized (`Dockerfile.app`; the
agent sandbox resolves to `local` inside the container, so no Docker-in-Docker
is required):

```bash
docker compose up -d db app      # dashboard on http://localhost:8081
```

- Provider keys come from `.env`; `SIA_SANDBOX_MODE=local` is set automatically.
- `runs/` and `skills/` are bind-mounted so artifacts and playbooks persist.
- Logs: `docker compose logs -f app`. Stop: `docker compose down`.

### 5. Submit a task

Type a goal (and optionally pick a local repository inside `ingest.allowed_roots`)
in the dashboard, or call the API directly:

```bash
curl -X POST http://127.0.0.1:8080/api/runs \
  -H "Content-Type: application/json" \
  -d '{"goal": "Create greet.py that defines greet(name) returning Hello, name!"}'
```

When the run parks at the human gate, approve, request changes, or reject from
the UI or `POST /api/runs/{id}/decision`.

---

## Runnable demos & guided tours

### Guided UI tours (no LLM or DB required)

Open `http://localhost:8080/?demo=1` and click **▶ Tour** for five self-playing
walkthroughs (Quickstart, Self-repair, Organizations & security, The flywheel,
Console grand tour). Headless verification:

```bash
uv run python scripts/tour_smoke.py [--headed]
uv run python scripts/record_tours.py           # WebM recordings -> media/tours/
```

### End-to-end capability demos

```bash
# Security stack against a real local HTTP socket (no LLM key needed)
uv run python scripts/demo_stage6.py

# Governed model tuning lifecycle (deterministic arms, no LLM key needed)
uv run python scripts/demo_stage8.py

# Bounded continuous autonomy with checkpoints & restart (no LLM key needed)
uv run python scripts/demo_stage9.py

# Cross-stage flywheel integration demo (no LLM key needed)
uv run python scripts/demo_integration.py

# Document ingestion + TF-IDF search with citations (no LLM key needed)
uv run python scripts/demo_document_search.py

# Forensic replay for any completed run
uv run python scripts/replay_report.py <run_id>
```

Live-LLM demos (`scripts/demo_stage4.py`, `demo_stage5.py`, `demo_stage7.py`)
exercise parallel workflows, plain-language organization compilation, and live
skill promotion against a configured provider and local Postgres.

---

## API overview

| Area | Endpoints |
|---|---|
| Health | `GET /healthz` (public even when `SIA_ACCESS_TOKEN` is set) |
| Runs | `POST /api/runs`, `GET /api/runs[/{id}]`, `/decision`, `/pause` · `/resume` · `/cancel` · `/resume-restart`, `/files` · `/file` · `/patch`, `POST /api/runs/draft` |
| Settings | `GET/PUT /api/settings/providers`, `GET /api/settings/providers/{name}/models`, `GET /api/settings/ingest-roots`, `GET/PUT /api/settings/roles` |
| Repos (GitHub) | `POST /api/repos/connect`, `GET /api/repos/list`, `/api/repos/{owner}/{repo}/pulls/request` · `/requests` · `/{action_id}/decision` · `/{action_id}/execute` |
| Workflow gates | `POST /api/runs/{id}/gates/{node_id}` (resolve parked `human_gate` nodes) |
| Teams | `GET/POST /api/teams`, `/approve`, `POST /api/teams/compile` (NL → `TeamSpec` draft) |
| Workflows | `GET/POST /api/workflows`, `/validate`, `/{name}`, `/{name}/approve`, `/compile` |
| Organizations | `POST /api/organizations/compile`, `GET/POST /api/organizations`, `/{name}`, `/{name}/approve` |
| Support ops | `/api/support/{org}/seed` · `/tickets` · `/approvals` (+decision) · `/report` · `/runs` · `/actions/*` |
| Security | `POST/GET /api/secrets/...` (values never returned), `GET/POST /api/connectors/...` + `/canary`, `GET /api/actions` |
| Skills & metrics | `GET /api/skills`, `/api/skills/proposals` (+decision), `GET /api/metrics` |
| Improvement | `/api/improvement/mine`, `/clusters`, `/candidates` (+evaluate/promote), `/skills/{name}/rollback` |
| Model tuning | `/api/models/datasets` (`consent_by`), `/api/models/candidates` (+`/build`, `/evaluate`, `/promote`, `/rollback`), `GET /api/models/active` |
| Autonomy | `/api/autonomy/proposals`, `/api/autonomy/programs` (+checkpoint/pause/resume/cancel/review/milestones/restore/budget), `GET /api/autonomy/alerts` |
| Live stream | `WS /ws/{run_id}` (replay + live, `seq`-deduped) |

---

## Development & testing

```bash
uv run pytest -m "not live" -q         # fast offline suite (439 passing with Postgres, incl. 18 cross-stage integration tests)
uv run ruff check src/ server/ scripts/ tests/
uv run python -m sia.llm.probe         # provider health table
cd web && npm run lint && npm run build
```

Tests marked `live` call real LLM providers or Docker and are skipped without
credentials/daemon.

---

## Known limitations

Stated plainly so nobody discovers them by surprise:

- **Self-improvement episodes in `skills/episodes/` are demo fixtures.** The
  mining, evaluation, promotion, and rollback pipeline is tested end to end,
  but has not yet been benchmarked on a large corpus of real production runs.
- **Small local models (`qwen2.5-coder:7b`)** work for planning and small
  tasks, but editing large existing files generally requires a larger local or
  hosted model.
- **Single-tenant only.** There is no multi-tenant isolation, per-user RBAC, or
  SSO; auth is a single shared token (`SIA_ACCESS_TOKEN`).
- **Retrieval is TF-IDF, not embeddings.** Natural-language queries rank lower
  than source-phrased queries until an embedding backend is plugged behind the
  same `DocumentCorpus` contract.
- **Action ledger is file-based (at-least-once)** under a crash between an
  external side effect and the post-write ledger append.
- **Default `ingest.allowed_roots: [".."]`** is convenient for local dev —
  narrow it to explicit project folders before exposing the server beyond
  localhost.

---

## Documentation

- [`AGENTS.md`](AGENTS.md) — technical orientation map, working agreements, and repository guide
- [`docs/SYSTEM_FLOWCHART.md`](docs/SYSTEM_FLOWCHART.md) — visual Mermaid flowcharts of the run lifecycle, control plane, and flywheel
- [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) — as-built architecture layer by layer
- [`docs/USER_GUIDE.md`](docs/USER_GUIDE.md) — installation, daily use, and every capability
- [`docs/SECURITY_AND_DEPLOYMENT_NOTE.md`](docs/SECURITY_AND_DEPLOYMENT_NOTE.md) — security model, data flows, and self-hosting controls
- [`docs/modules/README.md`](docs/modules/README.md) — per-module deep references with builder notes and verifier checklists
- [`SECURITY.md`](SECURITY.md) — vulnerability reporting policy
- [`CONTRIBUTING.md`](CONTRIBUTING.md) — development setup and contribution guidelines

---

## License & Background

SIA was originally developed privately and published here from a clean history
snapshot so the community can inspect, self-host, and build on the execution
engine directly.

Licensed under the [Apache License 2.0](LICENSE). See [NOTICE](NOTICE) for
attribution details.
