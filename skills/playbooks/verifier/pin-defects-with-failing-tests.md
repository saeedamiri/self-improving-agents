---
name: pin-defects-with-failing-tests
role: verifier
tags: process, regression, audit
source_run: audit-2026-08-26
created: 2026-08-27T00:00:00+00:00
---

# Pin every finding as a strict-xfail test, not just a written note

When a review finds a defect, write a test encoding the DESIRED behavior
and mark it `xfail(strict=True)` with the finding's reason, rather than
only describing the defect in prose. A prose finding can be silently
forgotten or half-fixed; a strict-xfail test turns "fixed" into something
the suite proves — it flips to an unexpected pass (a hard failure) the
moment the real fix lands, forcing the marker's removal instead of letting
stale documentation and fixed code quietly disagree.
