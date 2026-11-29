"""PostgreSQL persistence (asyncpg): runs and inter-agent messages.

Connection comes from Settings.effective_db_dsn(): YAML override > SIA_DATABASE_URL
env var > local docker-compose default. Payloads are stored as JSONB.
"""

from __future__ import annotations

import json

import asyncpg

from sia.schemas import Envelope

_SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (
    id TEXT PRIMARY KEY,
    goal TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'created',
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS messages (
    id TEXT PRIMARY KEY,
    run_id TEXT NOT NULL REFERENCES runs(id),
    sender TEXT NOT NULL,
    recipient TEXT NOT NULL,
    type TEXT NOT NULL,
    payload JSONB NOT NULL DEFAULT '{}'::jsonb,
    task_id TEXT,
    subtask_id TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_messages_run ON messages(run_id);
CREATE TABLE IF NOT EXISTS sessions (
    org_id TEXT NOT NULL DEFAULT 'default',
    run_id TEXT NOT NULL,
    agent_instance TEXT NOT NULL,
    work_order_id TEXT NOT NULL,
    attempt_id INTEGER NOT NULL DEFAULT 0,
    msg_idx INTEGER NOT NULL,
    role TEXT NOT NULL,
    content TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (org_id, run_id, agent_instance, work_order_id, attempt_id, msg_idx)
);
ALTER TABLE runs ADD COLUMN IF NOT EXISTS plan_graph JSONB;
ALTER TABLE runs ADD COLUMN IF NOT EXISTS team_spec JSONB;
CREATE TABLE IF NOT EXISTS work_orders (
    org_id TEXT NOT NULL DEFAULT 'default',
    run_id TEXT NOT NULL,
    work_order_id TEXT NOT NULL,
    agent_instance TEXT NOT NULL,
    title TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'pending',
    attempt_count INTEGER NOT NULL DEFAULT 0,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (org_id, run_id, work_order_id)
);
CREATE TABLE IF NOT EXISTS attempts (
    org_id TEXT NOT NULL DEFAULT 'default',
    run_id TEXT NOT NULL,
    work_order_id TEXT NOT NULL,
    attempt_id INTEGER NOT NULL,
    agent_instance TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'running',
    started_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    ended_at TIMESTAMPTZ,
    PRIMARY KEY (org_id, run_id, work_order_id, attempt_id)
);
CREATE TABLE IF NOT EXISTS heartbeats (
    run_id TEXT PRIMARY KEY,
    phase TEXT NOT NULL DEFAULT '',
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS provider_breakers (
    provider TEXT PRIMARY KEY,
    consecutive_failures INTEGER NOT NULL DEFAULT 0,
    state TEXT NOT NULL DEFAULT 'closed',
    opened_at TIMESTAMPTZ,
    cooldown_until TIMESTAMPTZ
);
CREATE TABLE IF NOT EXISTS tool_invocations (
    org_id TEXT NOT NULL DEFAULT 'default',
    run_id TEXT NOT NULL,
    request_id TEXT NOT NULL,
    tool TEXT NOT NULL,
    args_json TEXT NOT NULL DEFAULT '{}',
    ok BOOLEAN NOT NULL,
    exit_code INTEGER,
    duration_ms INTEGER,
    timed_out BOOLEAN,
    stdout TEXT,
    stderr TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (org_id, run_id, request_id)
);
"""


class Store:
    def __init__(self, pool: asyncpg.Pool) -> None:
        self._pool = pool

    @classmethod
    async def create(cls, dsn: str) -> Store:
        try:
            pool = await asyncpg.create_pool(dsn, min_size=1, max_size=5)
        except (OSError, asyncpg.PostgresError) as err:
            raise RuntimeError(
                f"Cannot connect to PostgreSQL ({err}). "
                f"Start the local dev database with: docker compose up -d db"
            ) from err
        async with pool.acquire() as conn:
            await conn.execute(_SCHEMA)
        return cls(pool)

    async def close(self) -> None:
        await self._pool.close()

    # -- runs ---------------------------------------------------------------

    async def create_run(self, run_id: str, goal: str = "") -> None:
        await self._pool.execute(
            """INSERT INTO runs (id, goal) VALUES ($1, $2)
               ON CONFLICT (id) DO UPDATE SET goal = EXCLUDED.goal""",
            run_id,
            goal,
        )

    async def set_run_status(self, run_id: str, status: str) -> None:
        await self._pool.execute(
            "UPDATE runs SET status = $2, updated_at = now() WHERE id = $1",
            run_id,
            status,
        )

    async def get_run(self, run_id: str) -> dict | None:
        row = await self._pool.fetchrow("SELECT * FROM runs WHERE id = $1", run_id)
        if row is None:
            return None
        data = dict(row)
        data["created_at"] = data["created_at"].isoformat()
        data["updated_at"] = data["updated_at"].isoformat()
        return data

    async def list_runs(self, limit: int = 50) -> list[dict]:
        rows = await self._pool.fetch(
            "SELECT id, goal, status, created_at, updated_at "
            "FROM runs "
            "WHERE id NOT LIKE 'dur-%' AND id NOT LIKE 'live-%' AND id NOT LIKE 'test-%' "
            "ORDER BY created_at DESC LIMIT $1",
            limit,
        )
        result: list[dict] = []
        for row in rows:
            data = dict(row)
            data["created_at"] = data["created_at"].isoformat()
            data["updated_at"] = data["updated_at"].isoformat()
            result.append(data)
        return result

    async def get_metrics(self) -> dict:
        status_rows = await self._pool.fetch(
            "SELECT status, COUNT(*) AS n FROM runs GROUP BY status"
        )
        by_status = {r["status"]: r["n"] for r in status_rows}
        total = sum(by_status.values())
        duration_row = await self._pool.fetchrow(
            "SELECT COALESCE(AVG(EXTRACT(EPOCH FROM (updated_at - created_at))), 0) AS avg_s "
            "FROM runs WHERE status IN ('completed', 'rejected')"
        )
        fix_row = await self._pool.fetchrow(
            "SELECT COUNT(*) AS n FROM messages WHERE type = 'fix.proposal'"
        )
        recent = await self._pool.fetch(
            "SELECT id, status, EXTRACT(EPOCH FROM (updated_at - created_at)) AS seconds "
            "FROM runs ORDER BY created_at DESC LIMIT 30"
        )
        return {
            "total_runs": total,
            "by_status": by_status,
            "avg_duration_seconds": round(float(duration_row["avg_s"]), 1) if duration_row else 0,
            "fix_proposals_total": fix_row["n"] if fix_row else 0,
            "recent": [
                {
                    "id": r["id"],
                    "status": r["status"],
                    "seconds": round(float(r["seconds"]), 1),
                }
                for r in recent
            ],
        }

    async def save_plan_graph(self, run_id: str, graph: dict) -> None:
        await self._pool.execute(
            "UPDATE runs SET plan_graph = $2::jsonb WHERE id = $1",
            run_id,
            json.dumps(graph, ensure_ascii=False, default=str),
        )

    async def get_plan_graph(self, run_id: str) -> dict | None:
        row = await self._pool.fetchrow(
            "SELECT plan_graph FROM runs WHERE id = $1", run_id
        )
        if row is None or row["plan_graph"] is None:
            return None
        raw = row["plan_graph"]
        if isinstance(raw, str):
            return json.loads(raw)
        return raw

    async def save_team_spec(self, run_id: str, team: dict) -> None:
        await self._pool.execute(
            "UPDATE runs SET team_spec = $2::jsonb WHERE id = $1",
            run_id,
            json.dumps(team, ensure_ascii=False, default=str),
        )

    async def get_team_spec(self, run_id: str) -> dict | None:
        row = await self._pool.fetchrow(
            "SELECT team_spec FROM runs WHERE id = $1", run_id
        )
        if row is None or row["team_spec"] is None:
            return None
        raw = row["team_spec"]
        if isinstance(raw, str):
            return json.loads(raw)
        return raw

    # -- work orders & attempts (four-part identity) ---------------------------

    async def upsert_work_order(
        self, *, run_id: str, work_order_id: str, agent_instance: str,
        title: str = "", status: str = "pending",
    ) -> None:
        await self._pool.execute(
            """INSERT INTO work_orders (org_id, run_id, work_order_id, agent_instance, title, status)
               VALUES ('default',$1,$2,$3,$4,$5)
               ON CONFLICT (org_id, run_id, work_order_id)
               DO UPDATE SET status=EXCLUDED.status, agent_instance=EXCLUDED.agent_instance,
                             title=EXCLUDED.title, updated_at=now()""",
            run_id, work_order_id, agent_instance, title, status,
        )

    async def start_attempt(self, *, run_id: str, work_order_id: str, agent_instance: str) -> int:
        row = await self._pool.fetchrow(
            """INSERT INTO work_orders
                 (org_id, run_id, work_order_id, agent_instance, attempt_count, status)
               VALUES ('default',$1,$2,$3,1,'in_progress')
               ON CONFLICT (org_id, run_id, work_order_id)
               DO UPDATE SET attempt_count = work_orders.attempt_count + 1,
                             status='in_progress', updated_at=now()
               RETURNING attempt_count""",
            run_id, work_order_id, agent_instance,
        )
        attempt_id = int(row["attempt_count"])
        await self._pool.execute(
            """INSERT INTO attempts
               (org_id, run_id, work_order_id, attempt_id, agent_instance, status)
               VALUES ('default',$1,$2,$3,$4,'running')
               ON CONFLICT (org_id, run_id, work_order_id, attempt_id)
               DO UPDATE SET status='running', started_at=now(), ended_at=NULL""",
            run_id, work_order_id, attempt_id, agent_instance,
        )
        return attempt_id

    async def end_attempt(self, *, run_id: str, work_order_id: str, attempt_id: int, status: str) -> None:
        await self._pool.execute(
            """UPDATE attempts SET status=$4, ended_at=now()
               WHERE run_id=$1 AND work_order_id=$2 AND attempt_id=$3""",
            run_id, work_order_id, attempt_id, status,
        )

    # -- heartbeat ---------------------------------------------------------------

    async def touch_heartbeat(self, run_id: str, phase: str = "") -> None:
        await self._pool.execute(
            """INSERT INTO heartbeats (run_id, phase, updated_at)
               VALUES ($1, $2, now())
               ON CONFLICT (run_id)
               DO UPDATE SET phase=EXCLUDED.phase, updated_at=now()""",
            run_id, phase,
        )

    async def get_heartbeat(self, run_id: str) -> tuple[str, object] | None:
        row = await self._pool.fetchrow(
            "SELECT phase, updated_at FROM heartbeats WHERE run_id=$1", run_id
        )
        if row is None:
            return None
        return row["phase"], row["updated_at"]

    # -- provider circuit breaker ------------------------------------------------

    async def breaker_snapshot(self, provider: str) -> dict:
        row = await self._pool.fetchrow(
            "SELECT * FROM provider_breakers WHERE provider=$1", provider
        )
        return dict(row) if row else {
            "provider": provider,
            "consecutive_failures": 0,
            "state": "closed",
            "opened_at": None,
            "cooldown_until": None,
        }

    async def record_breaker_failure(self, provider: str, threshold: int, cooldown_seconds: int) -> dict:
        row = await self._pool.fetchrow(
            """INSERT INTO provider_breakers (provider, consecutive_failures, state)
               VALUES ($1, 1, 'closed')
               ON CONFLICT (provider) DO UPDATE
                 SET consecutive_failures = provider_breakers.consecutive_failures + 1
               RETURNING consecutive_failures""",
            provider,
        )
        failures = row["consecutive_failures"]
        if failures >= threshold:
            await self._pool.execute(
                """UPDATE provider_breakers
                   SET state='open', opened_at=now(),
                       cooldown_until=now() + ($2 || ' seconds')::interval
                   WHERE provider=$1""",
                provider,
                str(cooldown_seconds),
            )
        return await self.breaker_snapshot(provider)

    async def record_breaker_success(self, provider: str) -> dict:
        await self._pool.execute(
            """INSERT INTO provider_breakers (provider, consecutive_failures, state)
               VALUES ($1, 0, 'closed')
               ON CONFLICT (provider) DO UPDATE
                 SET consecutive_failures=0, state='closed', opened_at=NULL, cooldown_until=NULL""",
            provider,
        )
        return await self.breaker_snapshot(provider)

    # -- tool invocation idempotency (Stage 2) -----------------------------------

    async def find_invocation_by_request(
        self, run_id: str, request_id: str, *, org_id: str = "default"
    ) -> dict | None:
        row = await self._pool.fetchrow(
            """SELECT request_id, tool, args_json, ok, exit_code, duration_ms,
                      timed_out, stdout, stderr
               FROM tool_invocations
               WHERE org_id=$1 AND run_id=$2 AND request_id=$3""",
            org_id, run_id, request_id,
        )
        return dict(row) if row else None

    async def record_invocation(
        self,
        *,
        run_id: str,
        request_id: str,
        tool: str,
        args_json: str = "{}",
        ok: bool,
        exit_code: int | None = None,
        duration_ms: int | None = None,
        timed_out: bool | None = None,
        stdout: str | None = None,
        stderr: str | None = None,
        org_id: str = "default",
    ) -> None:
        await self._pool.execute(
            """INSERT INTO tool_invocations
               (org_id, run_id, request_id, tool, args_json, ok, exit_code,
                duration_ms, timed_out, stdout, stderr)
               VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11)
               ON CONFLICT (org_id, run_id, request_id) DO NOTHING""",
            org_id, run_id, request_id, tool, args_json, ok, exit_code,
            duration_ms, timed_out,
            (stdout or "")[:8000], (stderr or "")[:8000],
        )

    async def list_work_orders(self, run_id: str, *, org_id: str = "default") -> list[dict]:
        rows = await self._pool.fetch(
            """SELECT work_order_id, agent_instance, title, status, attempt_count,
                      created_at, updated_at
               FROM work_orders WHERE org_id=$1 AND run_id=$2 ORDER BY created_at""",
            org_id, run_id,
        )
        return [dict(r) for r in rows]

    async def mark_orphaned_running(self, status: str = "interrupted") -> int:
        """Startup sweep: runs stuck in transient states belong to a dead process."""
        row = await self._pool.fetchrow(
            """WITH moved AS (
                 UPDATE runs SET status=$1, updated_at=now()
                 WHERE status IN ('running', 'awaiting_clarification')
                 RETURNING 1)
               SELECT COUNT(*) AS n FROM moved""",
            status,
        )
        return int(row["n"]) if row else 0

    async def expire_stale_attempts(self, *, older_than_minutes: int = 30) -> int:
        row = await self._pool.fetchrow(
            """WITH expired AS (
                 UPDATE attempts SET status='failed', ended_at=now()
                 WHERE status='running'
                   AND started_at < now() - ($1 || ' minutes')::interval
                 RETURNING 1)
               SELECT COUNT(*) AS n FROM expired""",
            str(older_than_minutes),
        )
        return int(row["n"]) if row else 0

    # -- sessions (durable, four-part identity) -------------------------------

    async def load_session(
        self,
        *,
        org_id: str,
        run_id: str,
        agent_instance: str,
        work_order_id: str,
        attempt_id: int = 0,
    ) -> list[tuple[str, str]]:
        rows = await self._pool.fetch(
            """SELECT role, content FROM sessions
               WHERE org_id=$1 AND run_id=$2 AND agent_instance=$3
                 AND work_order_id=$4 AND attempt_id=$5
               ORDER BY msg_idx""",
            org_id, run_id, agent_instance, work_order_id, attempt_id,
        )
        return [(r["role"], r["content"]) for r in rows]

    async def append_session_messages(
        self,
        *,
        org_id: str,
        run_id: str,
        agent_instance: str,
        work_order_id: str,
        attempt_id: int = 0,
        messages: list[tuple[str, str]],
    ) -> None:
        if not messages:
            return
        row = await self._pool.fetchrow(
            """SELECT COALESCE(MAX(msg_idx), -1) AS last_idx FROM sessions
               WHERE org_id=$1 AND run_id=$2 AND agent_instance=$3
                 AND work_order_id=$4 AND attempt_id=$5""",
            org_id, run_id, agent_instance, work_order_id, attempt_id,
        )
        idx = (row["last_idx"] if row else -1) + 1
        await self._pool.executemany(
            """INSERT INTO sessions
               (org_id, run_id, agent_instance, work_order_id, attempt_id, msg_idx, role, content)
               VALUES ($1,$2,$3,$4,$5,$6,$7,$8)""",
            [
                (org_id, run_id, agent_instance, work_order_id, attempt_id, idx + i, role, content)
                for i, (role, content) in enumerate(messages)
            ],
        )

    # -- messages -----------------------------------------------------------

    async def add_message(self, envelope: Envelope, run_id: str) -> None:
        await self._pool.execute(
            """INSERT INTO messages
               (id, run_id, sender, recipient, type, payload, task_id, subtask_id)
               VALUES ($1, $2, $3, $4, $5, $6::jsonb, $7, $8)""",
            envelope.id,
            run_id,
            envelope.sender,
            envelope.recipient,
            envelope.type,
            json.dumps(envelope.payload, ensure_ascii=False, default=str),
            envelope.task_id,
            envelope.subtask_id,
        )

    async def list_messages(self, run_id: str) -> list[Envelope]:
        rows = await self._pool.fetch(
            "SELECT * FROM messages WHERE run_id = $1 ORDER BY created_at", run_id
        )
        envelopes: list[Envelope] = []
        for row in rows:
            data = dict(row)
            created_at = data.pop("created_at")
            payload = data.pop("payload")
            if isinstance(payload, str):  # asyncpg returns jsonb as str by default
                payload = json.loads(payload)
            envelopes.append(
                Envelope.model_validate({**data, "payload": payload, "ts": created_at})
            )
        return envelopes
