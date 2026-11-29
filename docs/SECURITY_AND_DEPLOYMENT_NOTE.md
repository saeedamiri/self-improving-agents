# Security & Deployment Guide

Status: reflects the current codebase (2026-11-29). Every capability below is
labeled **available** or **roadmap** so operators and security reviewers have
an accurate picture of what is enforced in code today.

## Deployment patterns

1. **Self-hosted + local inference (default).** Code and prompts stay inside
   your infrastructure using local Ollama (`qwen2.5-coder:7b` by default).
   **[available]** — hardware/latency depends on your local machine and chosen
   model.
2. **Self-hosted + operator-selected cloud model.** The runtime (orchestrator,
   sandbox, dashboard) runs on infrastructure you control. Selected context
   (the task goal and relevant files) is sent to whichever LLM provider you
   configure, under that provider's own terms. **[available]**
3. **Multi-tenant hosted service.** **[roadmap]** — not supported today.

## Access control

- **[available]** Shared-token door lock (`SIA_ACCESS_TOKEN`): when unset, the
  server runs open for local development; when set, every HTTP request
  (`Authorization: Bearer <token>`) and WebSocket upgrade (`?token=<token>`)
  must carry it. `/healthz` is the only public endpoint and returns liveness
  status without leaking secrets.
- **[roadmap]** Per-user accounts, RBAC, and SSO. Today `approved_by` records
  the configured operator name rather than a cryptographically verified user
  identity.

## What data flows where

- The task goal and repository files a run touches are sent to whichever LLM
  provider is configured for that role. Nothing switches to a paid/hosted
  provider automatically; local Ollama is the default.
- Secrets (API keys, connector credentials, GitHub PATs) are held by a secret
  broker that hands out short-lived scoped leases; values are never returned by
  any API. Secrets stored via `/api/secrets/...` or `/api/repos/connect` are
  registered with the process-wide `default_redactor()`, and redaction runs
  before persistence (including spilled large artifacts and previews), before
  truncation in model-visible tool outputs, and on structural secret shapes
  (`sk-...`, `Authorization: Bearer ...`, credential assignments, connection
  strings). **[available]**
- Claude CLI tokens (when using the `claude` provider) are supplied per run,
  held only in memory for that run, and never persisted to disk. **[available]**

## Isolation and blast radius

- **[available]** Each run executes in a Docker sandbox (`python:3.12-slim`)
  or a local worktree fallback when Docker is unavailable. Local sandbox
  commands run with an allowlisted environment rather than inheriting host
  secrets.
- **[available]** Repository ingestion is deny-by-default (`ingest.allowed_roots`
  in `config/settings.yaml`, relative roots anchored to the repository,
  symlinks resolved) and excludes credential files (`.env`, `.pem`, `.key`,
  etc.) from copied workspaces and repository maps.
- **[available]** A deterministic build gate checks changed Python files for
  syntax/parse errors before evaluator approval, and nothing ships or deploys
  without an explicit human approval decision bound to the reviewed artifact
  by a signed, single-use token.
- **[available]** Every consequential external action passes: policy check →
  signed approval token (HMAC-SHA256, digest-bound, TTL, single-use) →
  deny-by-default egress guard → short-lived secret lease → append-only
  idempotent action ledger.
- **[roadmap]** Multi-tenant isolation (`organization_id` isolation does not
  exist in `src/` yet). Run **one instance per trust boundary**.

## Auditability

- **[available]** Every run writes a schema-versioned, redacted, append-only
  `runs/<run_id>/events.jsonl` that can be forensically replayed from durable
  records alone via `scripts/replay_report.py <run_id>`.
- **[available]** An immutable action ledger records every external side effect
  (`attempted → succeeded | failed | replayed`) with compensation entries.

## Known limitations

- **Local small models (`qwen2.5-coder:7b`)** are the zero-cost default, but
  editing large existing files typically requires a more capable model
  (selectable live in Settings).
- **Single-tenant only** — no multi-tenant isolation, per-user RBAC, or SSO.
- **Connectors** — generic HTTP contract (`SupportConnector`) and GitHub PR
  connector (`RepoConnector`) are shipped; additional connectors (Jira, Slack,
  Stripe) are not yet implemented.
- **Default `ingest.allowed_roots: [".."]`** in `config/settings.yaml` is set
  for local convenience; narrow it to explicit project directories before
  exposing the server on a shared machine or network.
- **File-based action ledger** is at-least-once under a process crash between
  an external side effect and the post-write ledger append.
- **Runtime settings files** (`config/runtime_settings.json`,
  `config/models/active.json`) live on disk; mount `config/` as a persistent
  volume in containerized deployments.
