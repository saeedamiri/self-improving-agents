# Module Reference Docs

Status: engineering onboarding references for anyone — human or AI agent —
about to modify SIA's own source, written 2026-08-27.

## Why these exist, and why they aren't in `skills/`

SIA's own self-improvement mechanism (`skills/playbooks/`) is **role-scoped
only** — `SkillsLibrary.context_for_role()` (`src/sia/skills/__init__.py`)
injects every active playbook tagged for a role (e.g. `coder`) into
**every** task that role executes, regardless of what the task is about,
capped at a fixed character budget (3,500 chars as of this writing). That
mechanism is correct for short, universally-applicable behavioral lessons
(see the six new entries added 2026-08-27 — `verify-before-io`,
`redact-before-truncate`, and others distilled from
`docs/VERIFIER_AUDIT_2026-08-26.md`). It is the wrong place for deep,
module-specific architecture documentation: cramming "how the DAG
scheduler works internally" into the `coder` role's playbooks would leak
into every unrelated end-user task (e.g. "build me a CSV parser") and blow
the shared budget.

These docs are the right home for that deeper material instead. They're
meant to be read by whoever — person or agent — is about to touch a given
module of SIA's own codebase.

## Index

| Doc | Covers |
|---|---|
| [orchestrator-and-lifecycle.md](orchestrator-and-lifecycle.md) | `core/orchestrator.py`, `phases.py`, `runtime.py` — the run lifecycle and quality-loop state machine |
| [scheduler-and-workflows.md](scheduler-and-workflows.md) | `core/scheduler.py`, `workflows.py` — the DAG scheduler and `WorkflowSpec` graph vocabulary |
| [security-stack.md](security-stack.md) | `core/secrets.py`, `approval_signing.py`, `action_ledger.py`, `action_control.py` — the control plane |
| [connectors.md](connectors.md) | `plugins/connectors/`, `plugins/base.py` — the contract for adding a new integration (GitHub, Jira, Slack, Stripe...) |
| [teams-and-validation.md](teams-and-validation.md) | `TeamSpec`, `config/teams/*.yaml` — team profiles and the validator |
| [self-improvement-and-tuning.md](self-improvement-and-tuning.md) | `src/sia/skills/`, `agents/skill_manager.py`, `core/tuning/` — skill promotion and model-tuning governance |
| [events-and-durability.md](events-and-durability.md) | `core/events.py`, `store.py`, `sessions.py`, `redaction.py`, `breaker.py` — the event log and durability layer |
| [server-api.md](server-api.md) | `server/main.py` — the REST/WebSocket API surface |

Every doc follows the same shape: Purpose, Key files, How it works, Builder
notes, Verifier checklist, Known gotchas, Do not touch without. The "Known
gotchas" sections explicitly cross-check `docs/VERIFIER_AUDIT_2026-08-26.md`'s
findings against the *current* code rather than assuming its
re-verification table is still accurate — treat any doc that flags a
finding as still-open as more urgent than this index.
