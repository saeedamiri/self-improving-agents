---
name: validators-reject-unrunnable-specs
role: coder
tags: validation, correctness
source_run: audit-2026-08-26
created: 2026-08-27T00:00:00+00:00
---

# A config/spec validator must reject anything guaranteed to fail at runtime

If accepting a spec means some later code path unconditionally requires a
component the spec doesn't guarantee exists (a role, a handler, a
credential), the validator must enforce that requirement at acceptance
time, not let it surface as a crash mid-execution. "Valid" and "will
actually run" must never diverge — a spec that passes validation and then
dies deterministically on first use is worse than rejecting it outright,
because real work was already started on it.
