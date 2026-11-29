---
name: document-bug-fixes-with-root-cause
role: coder
tags: documentation, bugfix, testing, review
source_run: 20260823-074924-4ca013
created: 2026-08-23T08:27:17.060686+00:00
---

# Document Bug Fixes with Root Cause

When fixing code so an existing test suite passes, do not stop at green tests.
Reviewers expect a short explanation of WHAT was broken and HOW you fixed it.

## Steps
1. Reproduce first: run the failing suite (e.g., `python -m unittest -v`) and
   capture the exact error messages before touching any code.
2. Diagnose the ROOT CAUSE (wrong return value, missing edge case, bad import,
   incorrect signature), not just the visible symptom.
3. Apply the minimal fix to the source file only. Never modify test files
   unless the task explicitly allows it - treat tests as the specification.
4. Re-run the full suite and confirm exit code 0.
5. Write a concise fix note (in the final summary, a `FIX_NOTES.md`, or the
   commit/PR description) containing exactly three parts:
   - **Problem:** which tests failed and the underlying cause.
   - **Fix:** what was changed in the source and why that addresses the cause.
   - **Verification:** the command executed and its result (passing, exit 0).
6. Keep each note to a few sentences per issue; link to specific functions/
   line areas rather than dumping diffs.

## Pitfall
A completed fix was sent back by the reviewer solely because no documentation
of the problem and solution existed. Green tests are necessary but not
sufficient - undocumented fixes read as unexplained changes.