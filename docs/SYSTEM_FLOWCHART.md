# SIA — The System as a Picture

Status: current as of 2026-11-29. This is the readable, visual companion to
[`ARCHITECTURE.md`](ARCHITECTURE.md) (which carries the detail) and
[`../AGENTS.md`](../AGENTS.md) (which carries the orientation). Every diagram
below is Mermaid and renders directly on GitHub.

If you read only one thing here, read §1 and §2.

---

## 1. The whole system in one picture

```mermaid
flowchart TB
    subgraph UI["🖥️  Dashboard — React"]
        FEED["Live feed · approvals<br/>workflow editor · orgs<br/>skills · models · autonomy"]
    end

    subgraph API["🌐  Server — FastAPI"]
        REST["REST + WebSocket<br/>shared-token auth · /healthz open"]
    end

    subgraph ORCH["⚙️  Orchestration"]
        O["Orchestrator<br/>ingest → plan → schedule<br/>→ gates → deploy → learn"]
        S["DAG Scheduler<br/>parallel lanes · caps · budgets"]
        SR["Support Runner<br/>ticket queues"]
    end

    subgraph WORK["🤖  Workers — all generic"]
        AG["BaseAgent instances<br/>persona + tool grant<br/>from a TeamSpec role"]
        INT["Integration nodes<br/>deterministic merge"]
        GATE["Human gates<br/>park until a person decides"]
    end

    subgraph CTRL["🛡️  Control plane — deterministic, never model-judged"]
        C1["policy validation · egress scopes"]
        C2["secret broker · signed approvals"]
        C3["action ledger · circuit breakers · budgets"]
    end

    subgraph TOOLS["🔧  Tools"]
        T1["fs · exec · web<br/>(inside sandbox)"]
        T2["domain tools<br/>(support world)"]
        T3["connectors<br/>simulated | HTTP | GitHub"]
        T4["search_documents<br/>(TF-IDF + citations)"]
    end

    subgraph SBX["📦  Sandbox"]
        SB["Docker container per run<br/>· local worktree fallback"]
    end

    subgraph STATE["💾  State &amp; evidence"]
        ST1["PostgreSQL<br/>runs · sessions · work orders"]
        ST2["events.jsonl per run<br/>append-only · redacted · replayable"]
        ST3["registries: teams · orgs · connectors<br/>skills library · eval fixtures"]
    end

    FEED <-->|"REST + WS replay/live"| REST
    REST --> O
    O --> S
    REST --> SR
    SR --> S
    S --> AG & INT & GATE
    AG --> TOOLS
    TOOLS --> SB
    CTRL -.->|"checked BEFORE any effect"| TOOLS
    CTRL -.-> S
    ORCH --> STATE
    WORK --> STATE
    GATE -.->|"decision"| FEED

    classDef ctrl fill:#fef3c7,stroke:#b45309,color:#78350f
    classDef state fill:#e0e7ff,stroke:#4338ca,color:#312e81
    class CTRL,C1,C2,C3 ctrl
    class STATE,ST1,ST2,ST3 state
```

**The one idea to take away:** the yellow control plane is ordinary
deterministic code. No model decides whether an action is permitted, whether
a budget is exhausted, or whether an approval is valid. Models only *propose*;
code *disposes*.

---

## 2. What happens when you submit a goal

```mermaid
flowchart TD
    START(["POST /api/runs<br/>goal · repo_path? · team/workflow?"]) --> ING

    ING["Repository ingestion<br/>allowed_roots check · secret-file exclusion<br/>· copy + immutable git baseline"] --> CLAR{"Needs<br/>clarification?"}
    CLAR -->|yes| ASK["awaiting_clarification<br/>⇄ human answers"]
    ASK --> PLAN
    CLAR -->|no| PLAN

    PLAN["Planner LLM → TaskGraph"] --> VAL{"Strict spec<br/>validation"}
    VAL -->|invalid| REJ(["Run fails.<br/>Zero workers ever start."])
    VAL -->|valid| COMPILE["Compile to WorkflowSpec"]

    COMPILE --> SCHED["DAG Scheduler<br/>dependency-ready nodes run in PARALLEL<br/>under concurrency · time · budget caps"]

    SCHED --> QL

    subgraph QL["Per subtask — the quality loop, hard-capped"]
        direction TB
        B["Coder builds"] --> BG["Deterministic build gate<br/>syntax/parse check"]
        BG -->|"fail, fixes &lt; cap"| D["Debugger finds root cause"]
        BG -->|pass| T["Tester runs checks"]
        T -->|"fail, fixes &lt; cap"| D
        D -->|"FixProposal routed to the<br/>SAME worker session"| B
        T -->|"fail, fixes = cap"| ESC(["Structured escalation<br/>— never an infinite loop"])
        T -->|pass| V["Verifier re-checks independently"]
        V -->|fail| D
    end

    QL -->|"verified"| BUNDLE["Review bundle<br/>diff + hashes + linked evidence"]
    BUNDLE --> HG{{"🧑 HUMAN GATE<br/>run parks here"}}

    HG -->|approve| DEP["Deployer<br/>dry_run | local_copy"]
    HG -->|"improve + feedback"| QL
    HG -->|reject| NO(["Rejected.<br/>Nothing ships."])

    DEP --> LEARN["Skill proposal mined<br/>from the finished run"]
    LEARN --> DONE(["run.finished"])

    classDef gate fill:#fee2e2,stroke:#b91c1c,color:#7f1d1d
    classDef stop fill:#f1f5f9,stroke:#64748b,color:#334155
    class HG gate
    class REJ,NO,ESC,DONE stop
```

Two properties worth naming, because they are the actual product:

- **The fix returns to the same session.** The coder that wrote the code
  keeps its context and is told what broke — it is not a fresh agent guessing
  at someone else's work.
- **Nothing ships without a person.** The run *parks* at the gate. Not a
  timeout, not a default-approve — it waits.

---

## 3. Everything runs through one scheduler

There is no "coder pipeline" and no "support pipeline". A coder plan, a
support ticket queue, and a hand-drawn workflow graph all compile to the same
validated `WorkflowSpec` and execute through the same DAG scheduler.

```mermaid
flowchart LR
    A["Goal<br/><i>plain text</i>"] -->|Planner| TG["TaskGraph"]
    B["Company description<br/><i>one paragraph</i>"] -->|Org compiler| OS["OrganizationSpec"]
    C["Graph drawn in the UI<br/>or posted to the API"] --> WS0["WorkflowSpec"]
    D["Open support tickets"] -->|Support runner| WS1["WorkflowSpec"]

    TG --> COMPILE["compile"]
    OS --> COMPILE
    WS0 --> COMPILE
    WS1 --> COMPILE

    COMPILE --> VALID{{"Deterministic<br/>validator"}}
    VALID -->|reject| X(["Nothing runs"])
    VALID -->|accept| SCHED["ONE DAG Scheduler"]

    SCHED --> N1["agent node"]
    SCHED --> N2["integration node"]
    SCHED --> N3["human_gate node"]
    SCHED --> N4["fan_out / fan_in"]

    classDef spec fill:#dcfce7,stroke:#15803d,color:#14532d
    class TG,OS,WS0,WS1 spec
```

This is why "add a new kind of work" means "write a spec and a validator",
not "add a Python class".

---

## 4. How an external action is allowed to happen

Every consequential side effect — opening a pull request, issuing a refund,
sending a customer reply — passes the same five checks. Any one of them fails
closed.

```mermaid
flowchart TD
    W["Worker requests an action<br/><i>e.g. open a PR, refund €89.99</i>"] --> P{"1 · Policy<br/>threshold, risk class"}
    P -->|"above threshold"| HUM["Park for human approval"]
    HUM -->|"person decides"| SIG
    P -->|"below threshold"| SIG

    SIG{"2 · Signed approval token<br/>HMAC · binds artifact digest<br/>· TTL · single use"}
    SIG -->|"forged / expired / replayed"| DENY(["Refused — before any I/O"])
    SIG -->|valid| EG

    EG{"3 · Egress guard<br/>deny-by-default host,<br/>method, data class, rate"}
    EG -->|"not allowed"| DENY
    EG -->|allowed| LEASE

    LEASE{"4 · Secret lease<br/>short-lived · scoped<br/>· value never returned by any API"}
    LEASE -->|"expired / out of scope"| DENY
    LEASE -->|granted| LEDGER

    LEDGER["5 · Action ledger<br/>attempted → succeeded / failed / replayed<br/>under an idempotency key"]
    LEDGER --> DO["Execute exactly once"]
    DO --> CAN{"Canary probe"}
    CAN -->|fail| RB(["Roll back COMPLETELY<br/>to the snapshotted bundle"])
    CAN -->|pass| OK(["Recorded, redacted, auditable"])

    classDef deny fill:#fee2e2,stroke:#b91c1c,color:#7f1d1d
    class DENY,RB deny
```

The ledger is append-only and carries org, actor, approval and content digest
on every entry. A failed mutation records a compensation entry that undoes the
earlier success.

---

## 5. The self-improvement flywheel

This is the most interesting claim in the pitch and the least tested one —
see the honesty note at the end of this section.

```mermaid
flowchart LR
    RUNS["Finished runs<br/><i>durable journals</i>"] --> MINE["Mine episodes<br/>verified flag · failure cause<br/>· human decision signal"]
    MINE --> CLUST["Cluster failures"]
    CLUST --> CAND["Author a candidate<br/>playbook or dataset"]

    CAND --> EVAL["Evaluate on a FROZEN suite<br/>held-out · regression · irrelevant splits<br/>identical envelopes for both arms"]
    EVAL --> GATE{{"Deterministic<br/>promotion gate"}}

    GATE -->|"safety scan fails<br/>· duplicate · suite hash tampered<br/>· no measured uplift"| NOGO(["Evidence-backed NO-GO"])
    GATE -->|"uplift proven"| HUMAN{{"🧑 Human approval"}}
    HUMAN --> CANARY["Canary"]
    CANARY -->|regress| ROLL(["Byte-exact rollback"])
    CANARY -->|healthy| ACTIVE["Promoted — active-only retrieval<br/>injects it into worker prompts"]

    ACTIVE -.->|"changes behaviour on the<br/>SAME goal class"| RUNS

    classDef gate fill:#fee2e2,stroke:#b91c1c,color:#7f1d1d
    class HUMAN,GATE gate
```

The same shape governs three different things: **skills** (playbooks, Stage 7),
**models** (fine-tuned role adapters, Stage 8) and **programs** (multi-day
autonomy, Stage 9). Mine → evaluate on frozen evidence → deterministic gate →
human approval → canary → exact rollback.

> **Honest status:** this machinery is real, tested and demonstrated end to
> end — but only on demo fixtures. Every file in `skills/episodes/` is still
> `ep-demo*`. No real production corpus has completed the full loop yet.

---

## 6. Bounded autonomy — how it stays bounded

```mermaid
flowchart TD
    SIG["Signals<br/>failure clusters · stale components<br/>· operational alerts · org goals"] --> PROP["Mined proposals"]
    PROP --> ELIG{"Eligibility<br/>low-risk AND in-scope only"}
    ELIG -->|no| DROP(["Refused"])
    ELIG -->|yes| PROG["Governed program<br/>multi-day, hash-chained lineage"]

    PROG --> BUD{"Hard budget"}
    BUD -->|exhausted| PAUSE(["PAUSES — never overruns.<br/>Only an authorized increase resumes it."])
    PROG --> CHK["Byte-exact checkpoints<br/>survive a forced restart"]
    PROG --> REV{"Periodic review due?"}
    REV -->|yes| SELFPAUSE(["Self-pauses until a NAMED<br/>reviewer signs off"])
    PROG --> MON["Monitors<br/>drift · quality · safety<br/>· cost · intervention · policy staleness"]
    MON -->|"repeated failure"| ESC(["Escalate to a human"])

    classDef stop fill:#fee2e2,stroke:#b91c1c,color:#7f1d1d
    class PAUSE,SELFPAUSE,ESC,DROP stop
```

Note what is *absent*: there is no path where the system grants itself more
budget, more scope, or more time.

---

## 7. Where the evidence lives

```mermaid
flowchart LR
    subgraph "Four observability planes"
        E["Events / logs<br/><i>what happened, in durable order</i>"]
        T["Traces<br/><i>causal links, every LLM attempt,<br/>retry and route decision</i>"]
        M["Metrics<br/><i>/api/metrics aggregates</i>"]
        V["Evidence<br/><i>immutable review bundles,<br/>patches, replay reports</i>"]
    end

    E --> R["scripts/replay_report.py &lt;run_id&gt;"]
    T --> R
    V --> R
    R --> OUT(["Any run reconstructed from<br/>durable records alone —<br/>and its integrity verified"])
```

Tool results are **dual-view**: the full truth is persisted (spilled to
artifacts when large), while a redacted and truncated view is what the model
sees. Redaction runs *before* truncation, so a secret cannot survive by being
clipped in half.

---

## 8. How to read this alongside the rest of the docs

| If you want… | Go to |
|---|---|
| The same content in prose, with detail | [`ARCHITECTURE.md`](ARCHITECTURE.md) |
| Orientation: what is real, what is not, what is next | [`../AGENTS.md`](../AGENTS.md) |
| To use the product | [`USER_GUIDE.md`](USER_GUIDE.md) |
| To change a module | [`modules/README.md`](modules/README.md) |
| To see it move | `scripts/tour_smoke.py`, or the dashboard at `?demo=1` |
