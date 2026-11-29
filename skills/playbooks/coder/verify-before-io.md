---
name: verify-before-io
role: coder
tags: security, ordering, approvals
source_run: audit-2026-08-26
created: 2026-08-27T00:00:00+00:00
---

# Verify authorization before any I/O, not after

When an action requires a signed approval, credential check, or permission
gate, perform that check BEFORE any side-effecting call (network request,
file write, external API), never after or in parallel with it. If the
check fails after the I/O already ran, the side effect already happened
and cannot be un-sent. Order the code so a rejected check makes the I/O
unreachable, not merely unrecorded.
