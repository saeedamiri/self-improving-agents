---
name: redact-before-truncate
role: coder
tags: security, redaction, ordering
source_run: audit-2026-08-26
created: 2026-08-27T00:00:00+00:00
---

# Redact sensitive data before truncating it, not after

When a view of data is both size-limited and sensitivity-filtered (e.g. a
truncated preview of a log or tool output), apply the redaction pass
first. Truncating before redacting only protects secrets that happen to
land after the cutoff — anything earlier in the string still leaks
verbatim. This bit a real system: a "redacted" view that only truncated
let secrets that appeared early survive completely unmasked.
