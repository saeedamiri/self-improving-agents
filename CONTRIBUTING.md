# Contributing to SIA

Thank you for your interest in contributing to **SIA (Self-Improving Agents)**!

## Getting Started

### Prerequisites
- Python >= 3.11 ([uv](https://docs.astral.sh/uv/) recommended)
- Node.js >= 18 (for the React dashboard in `web/`)
- Docker Desktop (for local PostgreSQL and container sandboxes; offline tests
  work without Docker, and DB durability tests connect to Postgres on `:5434`)

### Setup

```bash
docker compose up -d db
uv sync
cd web && npm install && npm run build && cd ..
```

### Running Checks

Before opening a pull request, run the offline checks:

```bash
# Backend lint & tests (offline — no API keys required)
uv run ruff check src/ server/ scripts/ tests/
uv run pytest -m "not live" -q

# Frontend lint & build
cd web && npm run lint && npm run build
```

Tests marked `@pytest.mark.live` require real provider credentials or a running
Docker daemon and are skipped in CI.

## Architecture & Working Agreements

Before modifying a core subsystem, read [AGENTS.md](AGENTS.md) and the matching
module guide under [docs/modules/](docs/modules/README.md). Key invariants:

1. **Control services are deterministic code, never model-judged.**
   Scheduling, policy enforcement, budgets, approval verification, egress
   checks, and rollback stay in plain Python.
2. **Specifications drive execution.** Add capabilities by extending validated
   Pydantic specs (`TaskGraph`, `TeamSpec`, `WorkflowSpec`, `OrganizationSpec`)
   and their validators, rather than adding per-role Python subclasses.
3. **Evidence outranks confidence.** Completion and promotion require linked
   evaluator evidence in durable records.
4. **Never relax a human gate.** Consequential side effects and promotions must
   stay gated by explicit, auditable human decisions.
5. **Pin bugs with regression tests.** Add a failing test reproducing a defect
   before fixing it, and keep it in the offline suite.

## Pull Request Process

1. Fork the repository and create a topic branch from `main`.
2. Keep pull requests focused and include tests for behavior changes.
3. Update relevant documentation (`README.md`, `docs/ARCHITECTURE.md`, or
   `docs/modules/*.md`) if you change routes, schemas, or invariants.
4. Ensure CI passes (`ruff`, `pytest -m "not live"`, `oxlint`, `tsc` + `vite build`).

## License

By contributing to SIA, you agree that your contributions will be licensed
under the [Apache License 2.0](LICENSE) (Section 5 of Apache-2.0).
