# SIA User Guide

**SIA (Self-Improving Agents)** is a team of specialized AI workers that
builds software and runs bounded business operations for you — with a governed
learning pipeline for proposing, evaluating, and promoting improvements under
human approval.

You describe what you want in plain language. SIA plans the work, executes
it with parallel AI workers in isolated sandboxes, tests its own output,
fixes its own bugs, and **stops and asks you before anything consequential
happens**. Everything it does is logged, replayable, and reversible.

This guide covers installation, daily use, and every capability - including
the ones that make SIA improve itself over time.

---

## Table of contents

1. [What SIA can do](#1-what-sia-can-do)
2. [Installation](#2-installation)
3. [Your first task](#3-your-first-task)
4. [The dashboard](#4-the-dashboard)
5. [Working with runs](#5-working-with-runs)
6. [Teams: choosing how much horsepower a task gets](#6-teams)
7. [Workflows: repeatable multi-step processes](#7-workflows)
8. [Organizations: run a whole business operation](#8-organizations)
9. [Security: secrets, approvals, connectors, audit](#9-security)
10. [Skills: the self-improving playbook library](#10-skills)
11. [Models: fine-tuned AI workers as governed candidates](#11-models)
12. [Autonomy: long-running self-directed programs](#12-autonomy)
13. [Metrics, history, and forensics](#13-metrics-history-forensics)
14. [Configuration reference](#14-configuration-reference)
15. [The safety model: what SIA will never do alone](#15-the-safety-model)
16. [Troubleshooting & FAQ](#16-troubleshooting--faq)

---

## 1. What SIA can do

| Capability | What it means for you |
|---|---|
| **Software tasks** | "Create `greet.py` that returns Hello, name!" - SIA plans, codes, tests, debugs, verifies, and hands the result to you for approval |
| **Existing repositories** | Point SIA at a local repo; it works inside your code and produces reviewable patches |
| **Parallel execution** | Independent subtasks run concurrently under strict caps, then integrate deterministically |
| **Repeatable processes** | Save approved workflow graphs and re-run them on demand |
| **Business operations** | Describe a company in one paragraph; SIA compiles an organization spec and processes live work queues (e.g., customer-support tickets) with policy enforcement |
| **Secure external actions** | Refunds, HTTP calls to your systems - gated by signed human approvals, executed exactly once, fully audited |
| **Self-improvement** | Every finished run feeds governed learning: skill playbooks and fine-tuned models are *candidates* that only go live after measured uplift + your approval - and roll back instantly |
| **Bounded autonomy** | SIA can propose and conduct multi-day improvement programs on its own - under hard budgets, checkpoints, and periodic human review |

**The one rule to remember:** SIA never ships, deploys, spends, or promotes
anything without an explicit human decision recorded by name.

---

## 2. Installation

### Prerequisites

- Python 3.11+ ([uv](https://docs.astral.sh/uv/) recommended)
- Docker Desktop (for the agent sandbox + local database; SIA falls back to
  local execution automatically if Docker is unavailable)
- Node.js 18+ (needed once, to build the dashboard)

### Steps

```bash
# 1. Get the code and configure
cp .env.example .env        # add at least one provider key (see below)

# 2. Start the database and install dependencies
docker compose up -d db     # PostgreSQL on localhost:5434
uv sync                     # or: pip install -e .

# 3. Build the dashboard (first time only)
cd web && npm install && npm run build && cd ..

# 4. Start the server
.venv\Scripts\python.exe -m uvicorn server.main:app --port 8080   # Windows
.venv/bin/python -m uvicorn server.main:app --port 8080           # mac/linux
```

Open **http://localhost:8080** - that's the whole app.

> **All-in-Docker alternative:** `docker compose up -d db app` serves the
> dashboard on port **8081**, with your `.env` keys passed through.

### Choosing AI providers

SIA speaks the OpenAI protocol (plus the local Claude Code CLI) and can mix
backends per role. Keys go in `.env` or in the dashboard's **Settings** dialog
(live, no restart):

| Provider | Key | Notes |
|---|---|---|
| **Ollama** *(default)* | none needed | Fully local/private models (`ollama pull qwen2.5-coder:7b`) — free, offline, default out of the box |
| OpenCode Zen | `OPENCODE_API_KEY` | Includes free models (`*-free` suffix) alongside paid models |
| OpenAI (or any OpenAI-compatible endpoint) | `OPENAI_API_KEY` | Standard paid API — never auto-selected; only used when you choose it |
| Claude (via Claude Code CLI) | run-scoped token or `claude auth login` | Subscription-billed via the local `claude` CLI; run tokens are held in memory only and never persisted |

Which model serves which worker role is set in `config/settings.yaml` or
changed live in **Settings** (§14). Nothing switches you to a paid model
automatically.

---

## 3. Your first task

> **▶ Take the tours:** open the dashboard with `?demo=1` in the URL
> (e.g. `http://localhost:8080/?demo=1`) and press the **▶ Tour** button.
> Five scripted, self-playing walkthroughs run the real interface:
> **Quickstart** (goal → live run → your approval → deploy),
> **Self-repair** (honest test failure → same-session fix → retest),
> **Organizations & security** (ticket queue → parked refund → signed
> approval → audit ledger), **The flywheel** (failure → skill promotion →
> autonomy program), and a **Console grand tour**. The fastest way to feel
> the product in about five minutes.

Type a goal into the **New Task** box (top-left) and press Enter:

```
Create greet.py that defines greet(name) returning "Hello, name!"
```

Watch the feed: a **Planner** breaks the goal into subtasks with acceptance
criteria, workers execute them, a **Tester** checks the result against the
criteria, failures route back into the same worker's session for repair,
and an independent **Verifier** double-checks everything.

When the run reaches the gate you decide:

- **Approve** - the result ships according to your deploy setting
  (default: a packaged dry-run report).
- **Request changes ("improve")** - your note routes back to the same
  workers with full context. Capped rounds; no infinite loops.
- **Reject** - the run closes as rejected, evidence preserved.

Or submit programmatically:

```bash
curl -X POST http://127.0.0.1:8080/api/runs \
  -H "Content-Type: application/json" \
  -d '{"goal": "Fix the failing test in my repo", "repo_path": "C:/code/myrepo"}'
```

### Working on your own repository

Pick a repository directly in the dashboard's **New Task** form (or pass
`"repo_path"` via the API). Only directories inside `ingest.allowed_roots`
(`config/settings.yaml`) are permitted — ingestion is deny-by-default and
automatically excludes credential files (`.env`, `.pem`, `.key`, etc.). SIA
copies the permitted tree into an isolated run workspace, creates a git
baseline, and produces a **reviewable patch artifact** without touching your
working copy.

---

## 4. The dashboard

```
┌─────────────────────────────────────────────────────────────────────────┐
│ SIA  [Organizations] [Workflows] [Skills] [Models] [Autonomy] [Settings]│
├──────────┬──────────────────────────────────────────────────────────────┤
│ New Task │                                                              │
│ ──────── │              Live run feed                                   │
│ Runs list│   (events stream in as they happen)                          │
│          │                                                              │
└──────────┴──────────────────────────────────────────────────────────────┘
```

- **New Task + Runs list** (left): submit goals (with optional repository
  selection and team profile); every run ever submitted is listed here with a
  status badge (`running`, `paused`, `awaiting_approval`, `completed`,
  `failed`, `rejected`).
- **Run feed** (center): the full story of the selected run - every agent
  action, tool call, test result, LLM fallback, and decision, streamed
  live over WebSocket. Click any past run to replay its entire timeline.
- **Header buttons** open the governance consoles (Organizations, Workflows,
  Skills, Models, Autonomy) and live **Settings** (providers, models, per-role
  overrides, allowed ingest roots).

Statuses worth knowing:

| Status | Meaning | What you do |
|---|---|---|
| `running` | workers active | watch or Pause |
| `awaiting_clarification` | planner has questions | answer inline |
| `awaiting_approval` | verified result waiting for YOU | approve / improve / reject |
| `paused` | you paused it, or a budget hit | Resume |
| `completed` | approved + deployed/packaged | fetch artifacts |

---

## 5. Working with runs

Selecting a run gives you full control:

- **Pause / Resume / Cancel** - always available while running.
- **Clarification**: if the planner needs information, questions appear
  with an answer box; replies continue the same run.
- **Decision panel** at the gate: Approve, Request changes (+ required
  note for reject), with your name recorded as the decider.
- **Files / Patch tabs**: browse the produced workspace or read the exact
  patch for repo runs before approving.
- **Multi-step workflows** may park at internal gates too; each parked
  step shows its own decision button.

Everything above is also available over the REST API
(`POST /api/runs/{id}/decision`, `/pause`, `/resume`, `/cancel`).

---

## 6. Teams

Not every task needs the full crew. **Teams are profiles-as-data** that map
a job size onto roles, models, tools and budgets:

| Profile | Use for | Behavior |
|---|---|---|
| `simple` | small scripts, quick edits | minimal pipeline, fastest/cheapest |
| `standard` (default) | everyday feature work | plan → build → test → verify |
| `advanced` | complex multi-part goals | deeper planning, stricter verification |

Pick the mode in the New Task dropdown, pass `team_id` for a saved custom
team, or send an `inline_team` definition for one-off control.

Custom teams can be drafted from plain language (`POST /api/teams/compile`)
and, like everything consequential, require explicit approval before they
become usable. Tool access granted to a profile is enforced at the tool
executor layer - a profile without shell access physically cannot run shell
commands, and denials are logged as evidence.

---

## 7. Workflows

When a process is repeatable - "every new microservice", "weekly report" -
turn it into a **Workflow**: a saved, versioned graph of steps
(coders, testers, integrations, human gates) with lanes that run in
parallel where safe.

- Open **Workflows** in the header to edit graphs visually on the exact
  spec the scheduler executes, with deterministic validation feedback
  (cycles, bad dependencies, missing scopes) before anything runs.
- Submit a run against a saved workflow (`workflow_id`), or compile a draft
  from a plain-language description.
- Human gates inside workflows park the run mid-flight and surface a
  decision button right in the feed.
- Integration nodes merge lane outputs deterministically (ordered git-based
  merges; conflicts become reviewable records, not surprises).

---

## 8. Organizations

SIA runs non-software operations too. Open **Organizations**, describe the
company in a paragraph:

> "A small e-commerce shop. Support agents handle refunds up to $50;
> bigger refunds need manager approval; angry customers escalate to a
> senior; every external refund goes through the payments connector."

SIA compiles this into a validated **OrganizationSpec** (asking clarifying
questions when the policy has dangerous gaps), you approve it, and the
organization goes live: seed tickets and watch a mixed queue get processed
by generic workers under the compiled policy -

- refunds within policy resolve automatically;
- out-of-policy refunds park with an approval request bound to the specific
  action (signed token);
- sensitive customers escalate instead of getting template replies;
- every external effect lands in the immutable audit ledger;
- a final ops report summarizes throughput and decisions.

Organizations demonstrate the platform pattern: **policy enforced at the
tool layer**, not by asking a model to please behave.

---

## 9. Security

The security console capabilities (API-first today):

| Feature | What it does | You see it at |
|---|---|---|
| **Secret broker** | Store secrets once; workers receive short-lived leases - values are never returned, never logged, redacted if they leak into events | `/api/secrets/*` |
| **Approval tokens** | Consequential actions require a signed token naming the approver and binding the exact artifact/action; forged, expired or reused tokens are rejected before execution | `/api/actions` |
| **Action ledger** | Append-only record of every external effect with idempotency keys (crash-safe exactly-once) and compensation records | `GET /api/actions` |
| **Connectors** | Register HTTP endpoints your org may act on; simulated twin for testing; staged mutations with automatic canary-and-complete-rollback | `/api/connectors/*` |
| **Egress scopes** | Deny-by-default network policy per team/org - a valid signature cannot reach a host outside scope | connector config |

Practical setup flow: register a connector → register the secret it needs →
run your organization/workflow → approve parked external actions by name →
audit everything under Actions.

---

## 10. Skills

**Skills are the heart of self-improvement**: versioned playbooks (per
role, e.g., `coder`) that workers retrieve and follow. They come from two
sources - you writing them, and SIA proposing them from real experience.

Open **Skills** in the header to see:

- **Active playbooks** currently serving each role;
- **Proposals** mined from completed runs (with the evidence episodes that
  motivated them);
- **Candidates** under evaluation.

A proposal becomes a live skill only through the governed lifecycle:

```
mined proposal → candidate → evaluated on frozen suite → deterministic gate
→ YOUR approval → canary re-check → ACTIVE (champion bytes snapshotted)
                                              ↓ any problem
                                        byte-exact rollback
```

The gate is deterministic code, not judgment: harmful-content scan, duplicate
consolidation, held-out improvement vs the current champion, irrelevant-task
floor (anti-overfit), suite tamper detection, uncertainty rejection.
A well-supported NO-GO is a valid, recorded outcome.

Mine candidates anytime via **Improvement** endpoints
(`POST /api/improvement/mine`), evaluate, then promote with your name -
or roll back any promoted skill to its exact previous bytes.

---

## 11. Models

Beyond playbooks, SIA can fine-tune the **model weights** serving a role -
through the identical governance pipeline.

Open **Models** to see what's serving right now (tuned routes show their
instant fallback), plus dataset and candidate lineage:

1. **Datasets** - built only from VERIFIED successful episodes, with
   explicit consent recording (`consent_by`), redaction, decontamination
   against the frozen eval suites, and project/time separation so training
   data can't leak into exams. Every dataset carries a sha256 manifest.
2. **Adapter builds** - registry-validated (approved base model + license,
   pinned tokenizer, capable trainer); reproducible builds verified by sha;
   method guards (DPO requires mined preference pairs; RL requires a
   human-calibrated grader).
3. **Champion/challenger evaluation** - both arms run the frozen suite with
   identical prompts/tools/budgets; only the served weights differ. Uplift
   is measured, never asserted.
4. **Promotion** - refused without an operator name; with approval, the
   tuned route applies after a passing regression-split canary, with the
   previous route kept as instant fallback. Rollback restores baseline
   exactly.

Typical loop: `Build → Evaluate → (gate) → Promote (your name) → Rollback
if anything looks off in production`.

---

## 12. Autonomy

**Autonomy is SIA's mandate to improve itself continuously** - safely.
Open **Autonomy** to see the machine at work:

1. **Proposals** - mined deterministically from failure clusters, stale
   components, operational signals, and approved organizational goals.
   Each carries risk class, expected value, confidence, cost estimate and
   scope. Only LOW-risk, in-scope proposals (skills/docs/tests/runbooks)
   may start on their own; anything wider is marked ineligible.
2. **Programs** - a proposal becomes a program with hierarchical milestones
   and a hard budget (LLM calls + days). Watch milestone chips progress;
   checkpoints accumulate automatically.
3. **Your role as reviewer:**
   - Programs **self-pause for periodic human review** (default weekly) -
     resume them with a named "continue" decision.
   - Budget increases ALWAYS need your name; unauthorized attempts are
     refused and journaled.
   - Repeated failures escalate to you instead of looping.
4. **Safety rails running underneath:** drift/quality/safety/cost monitors,
   protected evaluators that block any attempt to weaken the exams, and a
   tamper-evident hash-chained lineage journal per program.
5. **Shadow admission** - low-risk candidates (skills/models) enter
   evaluation automatically; medium/high-risk ones wait for you. If the
   upstream policy bundle changed since admission, evidence is refused as
   stale - the system won't promote on outdated comparisons.

Rollback to any checkpoint restores program state byte-exact; cancelled
programs stay closed forever.

---

## 13. Metrics, history, forensics

- `GET /api/metrics` - fleet health: runs by status, durations, fix-loop
  stats, breaker trips.
- Every run keeps `runs/<id>/events.jsonl` - the complete append-only,
  redacted event log. It survives restarts and is the source of truth for
  the dashboard.
- Forensic replay of any run:

  ```bash
  .venv\Scripts\python.exe scripts\replay_report.py <run_id>
  ```

- Demo tours of every capability (offline, no keys needed for stages 6/8/9):
  `scripts/demo_stage4.py` … `demo_stage9.py`.

---

## 14. Configuration reference

### Choosing a provider and model (no file editing needed)

Open **Settings** in the dashboard. The **Active model** section at the top is
the short answer to "which model is this thing using":

1. Pick a provider. Presets for **ollama**, **deepseek** and **zen** fill in the
   base URL; anything OpenAI-compatible works, so add your own if it isn't
   listed.
2. Pick a model from the dropdown. SIA asks the provider what it actually
   offers, so you cannot mistype one.
3. **Make active** — applies to every role and takes effect on the **next call**.
   No restart.

Each model carries a cost hint: **local** (runs on your machine), **free** (the
provider says so), or **cost unknown**. Providers publish no pricing through
their model APIs, so "unknown" means exactly that — never a price, and never a
promise. Choosing an unconfirmed model asks you to confirm first.

**The default is local Ollama** — free, no account, no key, works offline. Runs
are slower than a hosted model and small local models struggle with large files,
but nothing costs money and nothing leaves your machine.

Per-role overrides live further down the same dialog if you want a different
model for, say, the planner than the coder.

> **On accidental spend.** Nothing switches you to a paid model on its own. An
> earlier version moved some roles to a paid model whenever an `OPENAI_API_KEY`
> was present; that was removed, and a leftover `fast_roles` block in a
> hand-edited config is now refused at startup rather than silently applied.

### The file

`config/settings.yaml` (all optional; sane defaults ship):

```yaml
providers:            # base URLs + which env var holds each key (plus local claude_cli)
roles:                # model per worker role + ordered fallback routes (default: ollama)
ingest:
  allowed_roots:      # deny-by-default directory allowlist for repo_path (narrow in prod)
    - ".."
sandbox:
  mode: docker        # docker | local (auto-fallback when Docker is down)
  image: python:3.12-slim
limits:
  max_fix_iterations: 3      # tester→debugger loop cap
  max_improvement_rounds: 2  # your "request changes" round cap
deploy:
  mode: dry_run       # off | dry_run | local_copy (+ target_dir)
learning_enabled: true
skills_dir: skills
run_root: runs
db_dsn: null          # falls back to SIA_DATABASE_URL or compose default
```

Environment (`.env`): `OPENAI_API_KEY`, `OPENCODE_API_KEY`,
`SIA_DATABASE_URL`, `SIA_ACCESS_TOKEN` (optional shared-token lock on HTTP +
WebSocket; `/healthz` stays open), `SIA_SANDBOX_MODE=local` (force local
sandbox).

Versioned registries live beside the app and are human-readable YAML:
`config/teams/`, `config/orgs/`, `config/connectors/`. Runtime state
(`runs/`, `skills/episodes`, autonomy/model registries) stays out of your
way and is regenerated by use.

---

## 15. The safety model

Print this paragraph and pin it somewhere. SIA is built so that:

1. **Nothing consequential happens without a named human decision.**
   Deployments, external actions, budget increases, scope expansions,
   skill/model promotions - all require `approved_by`.
2. **Evidence outranks confidence.** Completion claims must link to typed
   tool results and test executions; graders grade twice and uncertainty
   blocks promotion rather than guessing.
3. **Every change is reversible.** Skill promotions snapshot champion bytes;
   model promotions keep instant fallback routes; programs checkpoint;
   connectors stage mutations behind canaries with complete rollback.
4. **The system cannot edit its own exams or authority.** Frozen suites are
   hash-pinned; evaluator-change attempts are blocked and recorded;
   budgets hard-stop instead of overrunning.
5. **Everything is auditable.** Append-only journals everywhere; secrets
   are redacted; the audit ledger is immutable.

---

## 16. Troubleshooting & FAQ

**Port 8080 busy?** Another process owns it (check `docker ps` /
`netstat`). Use another port, or the Docker app on 8081.

**No providers configured / model unreachable?** Out of the box SIA defaults to
local Ollama (`ollama pull qwen2.5-coder:7b`). To use a hosted provider or the
local Claude CLI instead, switch models in the dashboard **Settings** dialog or
add a provider key to `.env`.

**Docker Desktop off?** Sandbox falls back to local execution
automatically; force it with `SIA_SANDBOX_MODE=local`.

**A run seems stuck:** check the feed for `circuit_open` events (provider
trouble - SIA retries/falls back automatically) or pause/resume it.

**Free-model latency fluctuates.** That's the provider, not a hang - the
watchdog escalates genuinely stalled work.

**Is my data sent anywhere?** Only to the LLM providers you configure. Use
Ollama for a fully-local deployment.

**Windows-first.** The primary development/test target is Windows;
Linux/macOS work but are exercised less.

**Where do results land?** `runs/<id>/workspace/` (files),
`runs/<id>/artifact.zip` (after approved `local_copy` deploy), patches in
the run's patch view.

**How do I wipe state?** Stop the server; drop the compose volume
(`docker compose down -v`) and delete `runs/`, `skills/`, `config/models/`,
`config/autonomy/` for a factory reset.
