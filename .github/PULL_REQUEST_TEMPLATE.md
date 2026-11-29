## Summary
Briefly describe what changed and why.

## Verification
- [ ] `ruff check src/ server/ scripts/ tests/` passes
- [ ] `pytest -m "not live" -q` passes
- [ ] `cd web && npm run lint && npm run build` passes (if frontend touched)
- [ ] Relevant docs updated (`README.md`, `docs/ARCHITECTURE.md`, `docs/modules/*.md`)

## Governance & Safety Checklist (if applicable)
- [ ] Deterministic control plane invariants preserved (no model-judged gating/approvals)
- [ ] No secrets or unredacted sensitive data written to logs, events, or artifacts
- [ ] Regression test added for any bug fix
