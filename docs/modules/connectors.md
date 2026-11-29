# Connectors (Adding a New Integration)

Audience: builders and verifiers adding a new connector (e.g. GitHub, Jira, Slack, Stripe) or reviewing one.

## Purpose

`src/sia/plugins/connectors/__init__.py` is the bridge between SIA's simulated
worlds and real external systems (module docstring, `__init__.py:1-20`). It
defines one contract (`SupportConnector`) that a simulated in-memory adapter
and a real HTTP adapter both implement, so a policy validated against the
simulated world "transfers to the real one" without special-casing
(`__init__.py:3-5`). Every outbound call passes through an `EgressGuard`
before any I/O, and every mutation executes through the
`ExternalActionLedger` with idempotency (`__init__.py:14-15`). A registry
(`ConnectorManager`) adds canary probing and complete-bundle rollback on
registration (`__init__.py:17-19`).

## Key files

- `src/sia/plugins/connectors/__init__.py` — the connector contract
  (`SupportConnector`), both adapters (`SimulatedSupportConnector`,
  `HttpJsonConnector`), the mutation-gating rule, `ExternalActionBridge`, and
  the `ConnectorManager` canary/rollback registry. Everything below cites
  this file unless noted.
- `src/sia/plugins/support.py` — the simulated `SupportWorld` that
  `SimulatedSupportConnector` wraps (tickets/orders/KB, deterministic policy
  enforcement at the tool layer). Not itself part of the connector contract,
  but its shape is what the simulated adapter's `fetch_tickets`/`get_order`
  calls read from.
- `src/sia/plugins/base.py` — the unrelated but adjacent domain-*plugin*
  contract (`PluginContract`, `ToolDescriptor`, risk classes,
  `requires_human_approval`). Connectors are not plugins; a plugin (like the
  support plugin) is what *uses* a connector.
- `src/sia/core/action_control.py` — `NetworkScope` + `EgressGuard`:
  deny-by-default host/method/data-class/rate checks run before any outbound
  I/O (`action_control.py:1-7`, `EgressGuard.check` at `action_control.py:53`).
- `src/sia/core/action_ledger.py` — `ExternalActionLedger`: append-only JSONL,
  `attempted -> succeeded|failed|replayed`, idempotency-key-keyed, redacted on
  write (`action_ledger.py:1-16`).
- `src/sia/core/approval_signing.py` — `ActionSigner`/`artifact_digest`:
  HMAC-SHA256 tokens binding kind+subject+artifact digest, TTL, single-use
  (`approval_signing.py:1-13`).
- `scripts/demo_stage6.py` — the reference example: a real connector
  (local HTTP socket) registered in staged mode, driven through
  `ExternalActionBridge.mutate`, with forged/expired-token rejection,
  idempotent replay, and a failing canary that triggers full rollback.
- `config/connectors/<org_name>.yaml` — on-disk registry written by
  `ConnectorManager.register`/read by `.load` (e.g.
  `config/connectors/acme.yaml`).
- `server/main.py:795-837` — the only current production wiring: HTTP
  endpoints to register a connector and run its canary, plus
  `_connector_manager()` which lazily builds one `ConnectorManager` per app
  process from `app.state.settings.run_root`.
- `docs/ARCHITECTURE.md` §7 (line 178) — one-line architectural framing:
  "simulated + real HTTP adapters share one contract (parity-tested against a
  real socket); staged/live mutations need env-enabled flag AND a signature
  matching the content digest."

## How it works

**1. The contract (`SupportConnector`, `__init__.py:79-89`).** Three async
methods, all `NotImplementedError` by default: `fetch_tickets() -> list[dict]`,
`get_order(order_id) -> dict`, `post_note(ticket_id, body) -> dict`. This is
the entire generic-ticketing contract today — nothing GitHub/Jira/Slack/
Stripe-shaped exists yet (see "Known gotchas").

**2. Two adapters, one contract (parity).**
`SimulatedSupportConnector` (`__init__.py:92-115`) wraps a `SupportWorld`
in-memory and returns the same shapes the real adapter would.
`HttpJsonConnector` (`__init__.py:118-156`) issues real HTTP against
deterministic JSON conventions documented in its docstring: `GET
{base}/tickets`, `GET {base}/orders/{id}`, `POST {base}/tickets/{id}/notes`.
Every `HttpJsonConnector._request` call runs `self.guard.check(url, method,
data_class=...)` first (`__init__.py:135`) — egress is enforced inside the
adapter, not by callers remembering to check it. Parity is proven, not just
asserted: `tests/test_stage6_security.py::test_connector_contract_parity_simulated_vs_real`
(around line 263) drives both adapters with the identical `drive()` coroutine
against a real local HTTP socket and asserts matching shapes/values.

**3. `ConnectorConfig` modes (`__init__.py:54-76`).** `mode` is
`simulated | staged | live`. `effective_base()` picks `staging_base_url` when
`mode == "staged"` (falls back to `base_url` otherwise) — `staged` and `live`
both hit real HTTP, the difference is which host, and both are still
approval-gated (`__init__.py:12` docstring). `build_connector` (`__init__.py:301-307`)
is the factory: `simulated` mode requires a `SupportWorld` and returns
`SimulatedSupportConnector`; any other mode builds a `NetworkScope` from
`cfg.network_scope` and returns an `EgressGuard`-wrapped `HttpJsonConnector`.

**4. Mutation gating (`_mutation_allowed`, `__init__.py:159-167`).**
`simulated` mode always allowed (internal `SupportWorld` policy gating
applies instead — see `support.py`'s `tool_send_reply`/`tool_request_refund`).
For `staged`/`live`, mutation is blocked with `StagedMutationBlocked` unless
the process env var `SIA_ENABLE_STAGED_MUTATION=1` is set. This is a
**deployment-level** switch a human sets once after connector-contract
review; it is deliberately separate from the **per-action** signed-approval
check below (`demo_stage6.py:86-88` comment makes this layering explicit).

**5. `ExternalActionBridge.mutate` — verify-then-ledger-execute
(`__init__.py:181-220`).** Sequence for every mutating call:
   1. Compute `digest = artifact_digest(content)` (binds the approval to the
      exact content, not just an action type).
   2. Check `ledger.succeeded_result(idempotency_key)` — if a success is
      already recorded, skip straight to replay via `ledger.execute` (no
      re-verification, no re-hit of the connector; comment at
      `__init__.py:195-197` calls out that idempotency authority is the
      ledger, not the signature).
   3. Otherwise: `_mutation_allowed(connector_mode)` (deployment gate), then
      `signer.verify(approval_token, expected_kind="external_action",
      expected_subject=subject, artifact_digest=digest)` — this happens
      **before any I/O** and raises typed `ForgedApproval`/`ExpiredApproval`/
      `ReplayedApproval` (`approval_signing.py:83-111`) on violation.
   4. `ledger.execute(...)` actually invokes `call` (the connector method),
      recording `attempted` before and `succeeded`/`failed` after
      (`action_ledger.py:73-117`), redacting the entry on write
      (`action_ledger.py:41`).
   The caller supplies `call` as a zero-arg closure over the real connector
   method (see `demo_stage6.py:124-127`: `call=(lambda:
   connector.post_note("t-101", body))`) — `ExternalActionBridge` never talks
   to the connector directly except through that closure.

**6. `ConnectorManager` — canary + rollback (`__init__.py:230-298`).**
`register(org_name, cfg)` (line 242): if `config/connectors/<org_name>.yaml`
already exists, its current content is captured into
`self._snapshots[org_name]` **before** being overwritten with the new config
(lines 246-257). `canary(org_name, probe)` (line 282) runs an
awaitable `probe(cfg)` against the just-registered config; any exception
triggers `restore_snapshot(org_name)`, which rewrites the YAML file back to
the snapshot and reloads `self.connectors[org_name]` from it (lines 267-280).
`server/main.py:816-820`'s probe implementation is the reference canary: call
`build_connector(cfg, world=None)` then `fetch_tickets()` and assert it's a
list.

## Builder notes — how to add a new connector

1. **Decide contract fit first.** If the new integration is fundamentally
   "fetch a list of records / fetch one record / post a note-like mutation"
   (e.g. another helpdesk), implement `SupportConnector`'s three methods
   directly. If it isn't (GitHub PRs, Jira issue transitions, Slack
   messages, Stripe refunds), you almost certainly need a **new contract
   class** parallel to `SupportConnector` — see "Known gotchas" for why
   extending the existing one is likely wrong.
2. **Write the adapter pair, not just one adapter.** Parity is the whole
   point (`__init__.py:3-5`). For a GitHub connector this means a
   `SimulatedGithubConnector` (or equivalent in-memory fake) AND a real
   `HttpJsonGithubConnector`/`GithubConnector` implementing the *same*
   method signatures, so a policy tested against the simulated one is
   trustworthy against the real one.
3. **Route every outbound call through `EgressGuard.check` before I/O.**
   Follow `HttpJsonConnector._request` (`__init__.py:132-143`): construct the
   guard from a `NetworkScope` built off `ConnectorConfig.network_scope`, and
   call `guard.check(url, method, data_class=...)` as the very first thing in
   every method that touches the network — reads included. Do not perform
   the HTTP call and then check; the check must happen before any socket
   I/O (this is enforced today; see `test_foreign_host_mutation_denied_and_audited`
   in `test_stage6_security.py`, which asserts a denied mutation never
   reaches `succeeded`).
4. **Never call a mutating connector method directly from agent/tool code.**
   All mutations must go through `ExternalActionBridge.mutate(...)`, passing
   the connector call as the `call=` closure (§ How it works, step 5). This
   is what gets you: deployment-gate enforcement, signed-approval
   verification bound to content digest, and ledger idempotency, for free.
   A connector method invoked outside the bridge bypasses all three.
5. **Choose real idempotency keys.** `idempotency_key` must be unique per
   *logical* action (e.g. `f"github-pr-{run_id}-{work_order_id}"`), stable
   across retries of the same action, and distinct across different actions.
   `demo_stage6.py:103` calls out that keys must vary per demo *run* because
   the ledger is durable and would otherwise (correctly) replay a prior
   run's recorded success — the same applies to any two logically-different
   actions your connector performs.
6. **Wire config through `ConnectorConfig`.** Add a `mode`/`base_url`/
   `staging_base_url`/`network_scope` entry, and default
   `network_scope.allowed_hosts` to the connector's real API host(s) (e.g.
   `api.github.com`) — never leave `allowed_hosts` empty in a live config
   (empty means every host is denied, by construction of
   `EgressGuard.check`, `action_control.py:60-63`, which is safe-by-default
   but also means "nothing works" until configured).
7. **Register through `ConnectorManager.register`, then canary before
   trusting it.** Follow `server/main.py:795-823`'s two-endpoint pattern:
   register writes/snapshots the YAML; a *separate* canary call
   (`build_connector` + a cheap read-only probe) either confirms the new
   config or triggers full rollback. Don't skip the canary step for a new
   connector type — it's the only automated check that the new config is
   minimally reachable before it's trusted for mutations.
8. **Write the real-socket parity test.** Mirror `demo_stage6.py` /
   `tests/test_stage6_security.py`'s `stub_server` fixture pattern: stand up
   a local `ThreadingHTTPServer` implementing your connector's real API
   shape, drive both the simulated and real adapters through the same
   coroutine, and assert matching results. This is the parity requirement
   made concrete — "the same policy that validates against the simulated
   adapter transfers to the real one" is a checkable test, not just a design
   goal.
9. **Reuse the secret broker for credentials**, per WP-06's explicit
   direction (`WP-06-github-connector.md:28-29`): "Store the OAuth token in
   the existing secret broker (`core/secrets.py`) — do not build a parallel
   credential store." `HttpJsonConnector.__init__` already accepts a
   `headers` dict (`__init__.py:126-130`) — populate it from a secret-broker
   lease at connector-build time, never from a hardcoded or env-baked token
   passed straight into a `ConnectorConfig`.

## Verifier checklist

- Does every mutating call in the new connector route through
  `ExternalActionBridge.mutate`, with the connector call passed as the
  `call=` closure — never invoked directly from tool/agent code?
  (`__init__.py:181-220`)
- Is `EgressGuard.check` invoked before *every* outbound request the new
  adapter makes, including reads — not only mutations? (`__init__.py:135`,
  `action_control.py:53-77`)
- Is `idempotency_key` genuinely unique per logical action, not e.g. a
  constant string or something that repeats across distinct actions
  (which would silently replay the wrong cached result via
  `ledger.succeeded_result`, `action_ledger.py:65-69`)?
- Does `ConnectorManager.register` get called with the org's existing
  config already present, so a snapshot is actually captured? (Registering
  into a fresh org with no prior YAML produces
  `snapshot_available: False` — `__init__.py:258-259` — meaning a bad first
  registration has nothing to roll back to; verify there's a known-good
  baseline registered first, or that this gap is accepted knowingly.)
- Does the new connector type have a real-socket parity test in the style
  of `demo_stage6.py` / `test_connector_contract_parity_simulated_vs_real`
  (`test_stage6_security.py:263`) — driving simulated and real adapters
  through identical calls and asserting matching output shapes?
- Is `SIA_ENABLE_STAGED_MUTATION` actually required for the new connector's
  mutations in `staged`/`live` mode (i.e. `_mutation_allowed` isn't
  bypassed by a new code path that calls the connector without going
  through `_mutation_allowed`)?
- Are forged/expired/replayed approval tokens rejected *before* any
  network I/O for the new connector's mutations, mirroring
  `demo_stage6.py` steps 2-3 and
  `test_stage6_security.py::test_real_mutation_requires_env_flag_signed_token_and_passes_ledger`?
- If the connector needs credentials, do they come from the secret broker
  via a lease, never from a raw config value or env var baked into
  `ConnectorConfig`? (WP-06 explicit requirement, see Builder notes #9.)
- Does the canary probe used at registration actually exercise a
  meaningful read against the *new* connector type (not a generic
  `fetch_tickets()` stub left over from copy-pasting `server/main.py`'s
  support-connector probe, which would silently "pass" against an
  unrelated API)?
- Are ledger entries for the new connector's actions free of raw
  sensitive payloads — confirm the default `Redactor` used by
  `ExternalActionLedger` (`action_ledger.py:34`) actually covers whatever
  secret shapes the new connector's credentials/tokens look like (see
  gotcha below on `SecretBroker` + redactor registration).

## Known gotchas

- **Two connector contracts exist today (`SupportConnector` and `RepoConnector`).**
  `src/sia/plugins/connectors/__init__.py` defines the ticketing contract
  (`SupportConnector`: `fetch_tickets`/`get_order`/`post_note`), and `WP-06`
  added a parallel repository-hosting contract in
  `src/sia/plugins/connectors/github.py` (`RepoConnector` + `GitHubConnector`:
  `list_repos`/`create_pull_request`, PAT-authenticated via `_secret_broker()`,
  with every PR mutation routed through `ExternalActionBridge.mutate` under
  `/api/repos/*`). Future connector families (Jira, Slack, Stripe) should
  follow the same pattern: define a new domain-specific contract class parallel
  to `SupportConnector`/`RepoConnector`, and reuse the domain-agnostic control
  plane (`ExternalActionBridge`, `EgressGuard`, `ExternalActionLedger`,
  `ConnectorManager`).
- **`SIA_ENABLE_STAGED_MUTATION` is a single process-global env var**, not
  per-connector or per-org. Enabling it for a GitHub connector's staging
  rollout also enables it for every other staged/live connector in the same
  process (`_mutation_allowed`, `__init__.py:159-167`, reads a bare env var
  with no connector-name scoping). Be deliberate about deployment topology
  if multiple connector types share a process.
- **`ConnectorManager.register` writes to disk immediately and
  unconditionally** (`__init__.py:253-257`) — registering a bad config (e.g.
  during a demo or test run against an ephemeral local port) mutates
  `config/connectors/<org>.yaml` in the working tree. The verifier audit
  (`docs/VERIFIER_AUDIT_2026-08-26.md`, residual observation 2, line
  215-217) flagged exactly this: a `demo_stage6.py` run left a port-only
  diff in `config/connectors/acme.yaml` that had to be identified as
  harmless churn and reverted (`git checkout --`) before committing. Any
  new connector's tests/demos that call `.register()` against the real
  `CONNECTORS_DIR` will do the same — either monkeypatch
  `sia.plugins.connectors.CONNECTORS_DIR` to a tmp path in tests (as
  `test_stage6_security.py:373-374` and `:403-404` do), or expect to clean
  up `config/connectors/*.yaml` before committing.
- **Server-side `SecretBroker` redaction (FIXED 2026-11-29).** Both
  `POST /api/secrets/{org}/{connector}` and `POST /api/repos/connect` now go
  through `_secret_broker()` in `server/main.py`, which passes
  `redactor=default_redactor()` so stored credentials register process-wide for
  exact-value redaction. Keep passing a `Redactor` (or using `_secret_broker()`)
  at any new construction site — constructing a bare `SecretBroker()` still
  defaults `redactor=None` for isolated unit tests.
- **The registration snapshot is one-deep and org-scoped, not versioned.**
  `_snapshots[org_name]` (`__init__.py:237`, `248-251`) holds exactly the
  config that existed immediately before the *current* `register()` call.
  Two registrations in a row before a canary means the snapshot only
  recovers you to the second-to-last state, not further back — and it's an
  in-memory dict on the `ConnectorManager` instance, not persisted, so it
  does not survive a process restart between register and canary.
- **`build_connector` requires a live `SupportWorld` for simulated mode**
  (`__init__.py:303-304`, raises `ConnectorError` if `world is None`) but the
  canary probe in `server/main.py:817` always calls `build_connector(cfg,
  world=None)` — meaning canary against a `simulated`-mode connector will
  always raise (and get caught/rolled-back by `canary()`'s except clause,
  `__init__.py:290`) rather than actually probing anything meaningful. A new
  connector's canary probe should account for this if it ever registers a
  simulated-mode config through the same HTTP endpoint.

## Do not touch without

- **Adding a new mutation type without a signed-approval regression test**
  mirroring `demo_stage6.py` steps 2-5 (forged rejected, expired rejected,
  valid approval executes once, replay doesn't re-hit the connector) — the
  whole point of `ExternalActionBridge` is that this sequence is
  non-negotiable per mutation kind, and it's proven by test, not by
  inspection.
- **Changing `NetworkScope` defaults** (`action_control.py:26-31`, currently
  `allowed_hosts=[]`, `allowed_methods=["GET"]`) **without checking every
  existing config under `config/connectors/`** — a broader default silently
  widens egress for every connector that doesn't explicitly override
  `network_scope`, which is the opposite of the deny-by-default guarantee
  documented in `action_control.py:1-7` and `docs/ARCHITECTURE.md` §7.
- **Weakening or bypassing `_mutation_allowed`'s env-flag check**
  (`__init__.py:159-167`) for convenience in a new connector — it is the
  deployment-level gate that plan and tests both treat as a hard
  precondition for any staged/live mutation, layered underneath (not
  instead of) the per-action signed approval.
- **Reusing an idempotency key across semantically different actions**, or
  making key generation non-deterministic in a way that breaks retry-safe
  replay — the ledger's entire safety property (`action_ledger.py:8-12`)
  depends on the same key always meaning "the same logical side effect."
- **Extending `SupportConnector` with connector-family-specific methods**
  (e.g. adding `create_pull_request` directly onto the ticketing contract)
  without first deciding, and documenting, whether that's a deliberate
  contract redesign — see "Known gotchas" for why a parallel contract class
  is likely the better fit; changing the shared contract affects the
  existing support-plugin parity tests in `tests/test_stage6_security.py`
  and `tests/integration/test_seam03_org_support_security.py`.
