---
name: honor-every-accepted-flag
role: coder
tags: correctness, config
source_run: audit-2026-08-26
created: 2026-08-27T00:00:00+00:00
---

# If a schema accepts a flag, the runtime must read it

Never let a config/schema field be accepted and stored but silently
ignored by the code that's supposed to act on it. An unused flag is a
promise the API makes to callers and quietly breaks. Either wire it up so
setting it changes real behavior, or remove it from the schema — don't
leave it looking configurable when it isn't.
