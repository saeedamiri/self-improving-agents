# Self-Improvement: Skills & Model Tuning

Audience: builders and verifiers working on skill mining/promotion
(`src/sia/skills/`, `src/sia/agents/skill_manager.py`) and fine-tuning
governance (`src/sia/core/tuning/`). This module has a documented history
(2026-08-26 audit, findings C1-C2) of a governance mechanism that recorded
approvals nobody downstream actually consulted — read "Known gotchas" before
touching promotion/serving logic.

## Purpose

SIA has two self-improvement channels that look similar (episode → proposal →
human approval → promotion) but operate at very different weight and risk:
the **skills/playbooks channel** persists short natural-language lessons that
are injected into worker prompts at the text layer — fast to write, fast to
revert, human-legible, and (per `docs/ARCHITECTURE.md:198-205`) the channel
that is fully wired end-to-end today. The **model-tuning channel**
(`src/sia/core/tuning/`) governs actual weight-level changes (LoRA adapters,
future SFT/DPO/RL) via registries, champion/challenger comparison on a frozen
eval suite, and canaried promotion into `ActivePolicyStore`
(`config/models/active.json`) — slower, evidence-heavy, and historically the
one where "promoted" didn't mean "served" (see Known gotchas, C1). Both
channels share the same governance shape (candidate → gate → human approval →
promote → canary → rollback) deliberately, so builders can reason about one
and transfer the mental model to the other.

## Key files

- `src/sia/skills/__init__.py` — `SkillsLibrary`: proposal storage, approval
  (`apply_proposal`), playbook read/write, and `context_for_role` retrieval.
- `src/sia/agents/skill_manager.py` — `SkillManagerAgent`: single structured
  LLM call that distills a finished run's digest into 0-2 `ProposedSkill`s.
- `src/sia/core/promotion.py` — `SkillGovernor`: Stage-7 lifecycle governance
  over a `SkillsLibrary` root (candidate → review → active → deprecated),
  harmful-content scan, duplicate detection, suite-tamper detection, canary,
  rollback with byte-exact snapshots.
- `src/sia/core/tuning/dataset.py` — `build_dataset`: pure builder from
  episodes to a governed, redacted, decontaminated, reproducible training set.
- `src/sia/core/tuning/registries.py` — YAML-backed registries (datasets,
  base models, tokenizers, trainers, adapter candidates, serving endpoints,
  evaluations) plus `ActivePolicyStore` (`config/models/active.json`).
- `src/sia/core/tuning/adapters.py` — `AdapterBuilder`: registry-validated
  adapter builds, method guards (dpo/rl), pluggable backends
  (`DeterministicBackend`, `PeftLoraBackend`).
- `src/sia/core/tuning/comparison.py` — `ModelTuningPipeline`: champion vs.
  challenger runs over the frozen suite, `gate()`, `promote_with_canary()`.
- `src/sia/llm/client.py` — `LLMClient._route_for` / `_primary_provider` /
  `_active_tuned_route`: the serving-side consumer of `ActivePolicyStore`.
- `server/main.py:1294` — `POST /api/models/candidates/{name}/promote`: the
  HTTP promotion gate for tuned models (decontamination check lives here).
- `skills/index.json`, `skills/playbooks/<role>/*.md` — on-disk registry and
  content of approved playbooks (git-versioned).

## How it works

**Skills channel.** A run ends → `SkillManagerAgent.propose()` sends a
run digest (`build_run_digest`, `src/sia/agents/skill_manager.py:46-62`) to
the LLM with a hard "max 2 playbooks per run, prefer zero over noise" system
prompt (`SKILL_PROPOSAL_SYSTEM`, lines 15-28) and gets back a `SkillProposal`.
The proposal is written to `skills/proposals/<id>.json`
(`SkillsLibrary.save_proposal`, `src/sia/skills/__init__.py:57-63`) with
`status="pending"` — proposals never touch the library directly. A human
approves via dashboard/API, which calls `apply_proposal`
(`src/sia/skills/__init__.py:93-130`): it writes
`skills/playbooks/<role>/<slug>.md` with front matter and appends an entry to
`skills/index.json`.

Retrieval is the non-obvious mechanic: `SkillsLibrary.context_for_role`
(`src/sia/skills/__init__.py:143-163`) walks `read_index()` and includes a
playbook's full content if **`entry["role"] in (role, "general")`** — that is
the *entire* relevance filter. There is no tag matching, no task-similarity
scoring, no embedding lookup. Every active playbook filed under a role (or
"general") is concatenated into every prompt for every task that role
handles, until a hard cap of `_MAX_CONTEXT_CHARS = 3500` characters
(`src/sia/skills/__init__.py:22`) is reached, at which point later entries
(in index order) are dropped entirely (`if used + len(block) > max_chars:
break`, line 159-160). Lifecycle-aware: entries with `status` other than
`"active"` (e.g. `"deprecated"`) are skipped (line 153); entries with no
`status` key are grandfathered as active (pre-Stage-7 playbooks). This is
invoked from `TeamRuntime.skills_context` (`src/sia/core/runtime.py:181-183`)
and wired into coder/debugger context compilation
(`src/sia/core/runtime.py:187-196`, `src/sia/core/orchestrator.py:1573`).

Stage 7 adds governed promotion on top of the same library
(`src/sia/core/promotion.py`): a skill candidate goes through
`SkillGovernor.precheck` (harmful-pattern scan + Jaccard≥0.5 duplicate check
against active playbooks of the same role, lines 121-141), then
`evaluate_gate` (lines 183-234) — which requires the comparison's
`suite_sha256` to equal `current_suite_sha256` (line 193, the anti-tamper
check), no held-out grader uncertainty, no held-out or irrelevant-task
regression vs. the champion, and that all cited `source_episodes` exist in
the mined store. `promote()` (lines 238-300) snapshots the exact bytes of any
displaced champion into `.rollback/` before overwriting, and
`rollback_latest_promotion` (lines 311-381) restores those bytes and
re-deprecates the newcomer.

**Model-tuning channel.** `build_dataset` (`src/sia/core/tuning/dataset.py:121-229`)
is a pure function: only `verified and outcome=="success"` episodes qualify
(line 149); consent is mandatory (`DatasetBuildError` if not, lines 133-135);
every text field is redacted (line 200); records whose goal fingerprint
overlaps ≥4 significant words with any frozen-suite case are dropped as
decontamination (`_fingerprint_overlap`, lines 73-83); project/time
separation excludes out-of-scope or undatable episodes, failing closed (lines
152-163); the manifest sha256 is a pure hash of the sorted record body
(lines 210-213), so `DatasetRegistry.verify` (`registries.py:162-174`) can
independently confirm reproducibility. `AdapterBuilder.precheck`
(`src/sia/core/tuning/adapters.py:195-274`) then checks dataset sha
verification, role match, dpo needs `preference_pairs>0`, project/time
metadata present, decontamination hash present, base-model approval +
license, tokenizer/chat-template match, trainer method support, and (for
`rl`) a calibrated grader in the evaluation registry — collecting *all*
failures rather than stopping at the first (line 196-197 docstring).
`AdapterBuilder.build` (lines 276-317) runs the chosen backend
(`DeterministicBackend` is content-addressed/reproducible without a real
trainer; `PeftLoraBackend` raises `TrainerUnavailable` honestly when
peft/torch/transformers aren't installed, lines 146-169).

`ModelTuningPipeline.compare` (`src/sia/core/tuning/comparison.py:72-118`)
runs both champion and challenger arms over the **same frozen suite** with
identical prompts/tools/case order (`run_arm`, imported from
`sia.core.eval_suite`), only swapping the role's route via `_apply_route`
(lines 38-55). `gate()` (lines 120-146) then requires: dataset sha ok,
decontaminated, no serving error, no held-out grader uncertainty, no
held-out or out-of-domain regression vs. champion. The HTTP endpoint
`POST /api/models/candidates/{name}/promote` (`server/main.py:1294-1369`)
recomputes `decontaminated` itself (lines 1317-1322,
`ds.decontaminate_against_suite_sha256 == eval_suite_sha` — pinned to the
suite the comparison *actually ran on*, `cand.eval["suite_sha256"]`, not just
hash presence) before calling `pipe.gate(...)`. On gate pass,
`promote_with_canary` (`comparison.py:148-207`) requires an explicit
`approved_by` (refuses otherwise, lines 161-164), requires a non-empty
regression split to canary against (lines 165-169), applies the route via
`ActivePolicyStore.apply` (recording the previous route as `fallback_route`,
`registries.py:375-391`), re-runs the regression split as canary, and calls
`self.store.rollback(role)` on any failure (`comparison.py:200-207`,
`registries.py:393-406`).

## Builder notes

- `context_for_role`'s role-only matching means **any playbook filed under a
  role is injected into every task that role performs**, regardless of
  whether it's relevant to that specific task. There is no per-task
  filtering. This is why playbooks must stay short, imperative, and
  universally applicable to the role (`SKILL_PROPOSAL_SYSTEM`'s "under ~50
  lines" + "REUSABLE lessons... not task-specific details",
  `src/sia/agents/skill_manager.py:20-24`) rather than deep reference
  material — deep content permanently taxes every prompt for that role and
  can silently fall off the 3500-char cliff for later-indexed entries. This
  is exactly why this document (and its siblings under `docs/modules/`) live
  outside `skills/playbooks/`: this file is deep, coder/tester-facing
  reference material, not a short universally-applicable in-prompt lesson —
  a real design decision already made elsewhere in this project (see the
  playbook `skills/playbooks/verifier/governance-without-a-consumer-is-decoration.md`,
  itself an example of the short/reusable shape playbooks are supposed to
  have).
- Adding entries to `skills/index.json` directly (bypassing
  `apply_proposal`/`SkillGovernor.promote`) is possible but skips the
  duplicate/harmful-content checks and rollback snapshotting — only do it for
  manual seeding (as the `manual-seed` entry in `skills/index.json:11`
  already does), never for anything meant to go through governance.
- As of this reading, promoted tuned-model routes **are** consulted by
  serving: `LLMClient._active_tuned_route` (`src/sia/llm/client.py:163-194`)
  reads `ActivePolicyStore` per call (not cached at startup — a promotion or
  rollback takes effect on the very next request), and both
  `_primary_provider` (lines 196-202) and `_route_for` (lines 204-227) overlay
  it onto the primary hop while leaving configured fallback models from
  `role_cfg.route` reachable. An overlay naming a provider absent from
  `self.settings.providers` is intentionally ignored (fails closed, lines
  191-192) rather than crashing the call. This is the fix for audit finding
  C1 — verify it is still true before changing routing code (see Verifier
  checklist).

## Verifier checklist

- **Promotion → serving wiring (C1 regression check):** does
  `LLMClient._route_for`/`_primary_provider` still call
  `_active_tuned_route` and actually use its result for the primary model
  (`src/sia/llm/client.py:196-227`)? A regression here silently turns
  promotion back into bookkeeping — grep for `ActivePolicyStore` outside
  `sia/core/tuning/` and confirm `src/sia/llm/client.py` is still in the
  result set.
- **Decontamination suite-pinning (C2 regression check):** does
  `POST /api/models/candidates/{name}/promote` compare
  `ds.decontaminate_against_suite_sha256` against
  `cand.eval["suite_sha256"]` (the suite the comparison ran on), not merely
  check the hash field is non-empty? See `server/main.py:1317-1322`. The
  parallel skills-side check is `SkillGovernor.evaluate_gate`'s
  `comparison.get("suite_sha256") != current_suite_sha256`
  (`src/sia/core/promotion.py:193-195`) — both sides should reject stale
  evidence, not just presence of *a* hash.
- **Char budget respected:** instantiate `SkillsLibrary()` against the live
  `skills/` tree and call `context_for_role("coder")` /
  `context_for_role("verifier")`; assert `len(result) <= 3500`
  (`src/sia/skills/__init__.py:22,143`). With 6 active `coder` playbooks
  currently in `skills/index.json`, check whether any are silently truncated
  out by index order — if so, that's a real gap for whichever playbook comes
  last, not a hypothetical one.
- **Deprecated/un-promoted skills never leak into context:** confirm
  `context_for_role` skips any entry with `status` set and not `"active"`
  (line 153) — e.g. the `run-script-before-done` entry in
  `skills/index.json`, which is `status: deprecated`, must not appear in any
  `coder` context.
- **Rollback correctness:** for both `SkillGovernor.rollback_latest_promotion`
  and `ActivePolicyStore.rollback`, confirm a rollback after a promotion
  restores byte-identical prior content/route, not merely a status flag flip.
- **Reproducibility:** rebuild a registered dataset's sha via
  `DatasetRegistry.verify` (`src/sia/core/tuning/registries.py:162-174`) and
  confirm it still matches after any change to `build_dataset`'s field
  ordering or serialization.
- **Consent/redaction never bypassable:** confirm `build_dataset` still
  raises `DatasetBuildError` with `consent=False`
  (`src/sia/core/tuning/dataset.py:133-135`) and that every text field passes
  through `red.redact_obj`/`red.redact_text` before being added to a record
  (lines 193, 200) — this is easy to accidentally skip when adding a new
  record field.

## Known gotchas

**C1 — promoted tuned-model routes had no production consumer ("serving" was
bookkeeping).** Original finding: `ActivePolicyStore` was written by
promotion and read only by `/api/models/active` and a staleness check, but
`LLMClient._route_for` resolved roles from `settings.roles` only — so an
approved+canaried promotion never actually changed which model served
traffic. **Verified against current code: the fix is genuinely present.**
`LLMClient._active_tuned_route` (`src/sia/llm/client.py:163-194`) reads
`ActivePolicyStore.get(role)` on every call (no caching across calls beyond a
lazily-constructed store handle), and both `_primary_provider`
(lines 196-202) and `_route_for` (lines 204-227) consult it and use its
`model`/`provider` as the primary route, falling back to `role_cfg` only when
no active/valid overlay exists. Unknown-provider overlays fail closed
(lines 191-192) rather than crashing or silently serving garbage. This
matches the audit's re-verification table claim exactly — do not take that
on faith when you next touch this file; re-run the check in this document's
"Verifier checklist" above.

**C2 — promotion gate accepted decontamination evidence against a stale
suite revision.** Original finding: `POST
/api/models/candidates/{name}/promote` computed `decontaminated =
bool(ds.decontaminate_against_suite_sha256)` — presence of *a* recorded hash,
not equality with the suite the champion/challenger comparison actually ran
on, so a dataset decontaminated against suite v1 could be promoted on an
evaluation run against edited suite v2. **Verified against current code: the
fix is genuinely present.** `server/main.py:1317-1322` now computes
`eval_suite_sha = str(cand.eval.get("suite_sha256") or "")` and requires `ds
and ds.decontaminate_against_suite_sha256 and
ds.decontaminate_against_suite_sha256 == eval_suite_sha` — an explicit
equality check against the suite hash recorded on the very comparison being
gated, not a truthiness check. This brings the model-tuning gate to parity
with the skills-side `SkillGovernor.evaluate_gate`'s pre-existing
suite-tamper check (`src/sia/core/promotion.py:193-195`), which the original
audit cited as the asymmetry to fix.

**Process note for future changes to this module:** both fixes above were
reported "fixed same-day" in the audit's own re-verification pass
(`docs/VERIFIER_AUDIT_2026-08-26.md` lines 180-221) — this document's
verification was done independently by re-reading the current source rather
than trusting that table, and it agrees with it. That does not make future
changes safe by default: this module's specific failure mode is a governance
record that *looks* authoritative (a status flag, a written file, an index
entry) but has no downstream reader. Any new promotion/serving mechanism
added here should be checked the same way — trace forward from the write to
a real consumer, don't stop at confirming the write succeeded.

## Do not touch without

- Adding a new role directory under `skills/playbooks/` without checking the
  resulting `context_for_role()` output length for that role, using
  `SkillsLibrary` directly against the live `skills/` tree — a new playbook
  can silently push an existing one over the 3500-char cap
  (`src/sia/skills/__init__.py:22,159-160`).
- Changing promotion or gate logic in `src/sia/core/promotion.py` or
  `src/sia/core/tuning/comparison.py`/`adapters.py` without re-running
  `scripts/demo_stage7.py` (skills governance) and `scripts/demo_stage8.py`
  (tuning governance) — both are the deterministic demonstrations this repo
  uses as regression evidence for this module, and both were explicitly
  re-verified passing in the 2026-08-26 audit.
- Modifying `LLMClient._route_for`/`_primary_provider`/`_active_tuned_route`
  without also re-checking that a fresh promotion actually changes serving
  behavior end-to-end (per the C1 check above) — this is the exact seam that
  regressed to bookkeeping-only once already.
- Changing the decontamination check in `server/main.py`'s promote endpoint
  or in `SkillGovernor.evaluate_gate` without keeping both suite-hash
  equality checks (`server/main.py:1317-1322`,
  `src/sia/core/promotion.py:193-195`) — they are independent implementations
  of the same anti-tamper rule and should be changed in lockstep or not at
  all.
- Running `pytest tests/test_verifier_audit_2026_08_26.py -v` after any
  change here — the C1/C2 pins (`test_tuned_routes_have_runtime_consumer`,
  `test_model_promotion_flags_stale_decontamination_suite`) exist specifically
  to catch a regression back to the bookkeeping-only or stale-suite behavior
  described above.
