---
name: governance-without-a-consumer-is-decoration
role: verifier
tags: correctness, governance
source_run: audit-2026-08-26
created: 2026-08-27T00:00:00+00:00
---

# An approval or promotion is only real if something downstream reads it

When verifying a governance mechanism (an approval flow, a promotion gate,
an activation record), don't stop at confirming the record gets written
correctly. Trace forward: does the code path that's supposed to act
differently after approval actually consult that record? A promotion that
updates a status field nobody reads is bookkeeping, not control — the
system behaves exactly as if the approval never happened, while every
audit trail insists that it did.
