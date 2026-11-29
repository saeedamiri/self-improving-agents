"""Stage 4 runnable demonstration - graph-driven parallel organizations (LIVE).

Drives one real run end-to-end through the generic DAG scheduler against the
F003 evals fixture:

    lane-a (coder, scope src_a/)  --+
                                    +--> integrate (git consolidation +
    lane-b (coder, scope src_b/)  --+    whole-product check)
                                        --> review-gate (human_gate, resolved
                                            by this operator) --> run-level
                                            approval --> deploy dry-run -->
                                            learning phase

Usage:
    .venv\\Scripts\\python.exe scripts/demo_stage4.py [--fixture F003-parallel-workflow-integration]

Requires OPENCODE_API_KEY (or another configured provider) and the dev
database (docker compose up -d db).
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import uuid
from datetime import UTC, datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sia.config import load_settings
from sia.core.broker import EventBroker
from sia.core.orchestrator import Orchestrator
from sia.core.store import Store
from sia.schemas.workflow import WorkflowSpec


async def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--fixture", default="F003-parallel-workflow-integration")
    args = parser.parse_args()

    fixture_dir = Path("evals/fixtures") / args.fixture
    manifest = json.loads((fixture_dir / "manifest.json").read_text(encoding="utf-8"))
    seed_dir = fixture_dir / "workspace"
    goal = manifest["goal_template"]
    template = manifest["workflow_template"]

    settings = load_settings()
    store = await Store.create(settings.effective_db_dsn())
    broker = EventBroker()
    orch = Orchestrator(settings, store, broker)

    # The human_gate node from the template plus operator review semantics.
    nodes = list(template["nodes"])
    nodes.append({
        "id": "review-gate",
        "type": "human_gate",
        "depends_on": [n["id"] for n in nodes if n["type"] == "integration"],
        "title": "operator reviews integrated product",
    })
    wf = WorkflowSpec.model_validate({**template, "nodes": nodes})

    run_id = f"{datetime.now(UTC).strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:6]}"
    queue = broker.subscribe(run_id)

    def log(msg: str) -> None:
        print(f"[demo] {msg}", flush=True)

    log(f"run_id={run_id} fixture={args.fixture}")
    task = asyncio.create_task(
        orch.execute(run_id, goal, repo_path=str(seed_dir), workflow=wf)
    )

    gate_resolved = False
    approved = False
    try:
        while not task.done():
            await asyncio.sleep(1.0)
            drained: list[dict] = []
            while not queue.empty():
                drained.append(queue.get_nowait())
            for e in drained:
                line = f"  {e.get('seq', 0):>3} {e['type']}"
                detail = e.get("summary") or e.get("node_id") or e.get("reason") or ""
                if detail:
                    line += f" :: {str(detail)[:100]}"
                print(line, flush=True)

            if not gate_resolved and any(e["type"] == "workflow.gate_waiting" for e in drained):
                gate_resolved = True
                log("OPERATOR: integration verified by whole-product check -> approving workflow gate")
                assert orch.decide_workflow_gate(run_id, "review-gate", approved=True,
                                                 feedback="whole-product check green")
            if (
                gate_resolved
                and not approved
                and run_id in orch.runs_awaiting_approval
            ):
                approved = True
                log("OPERATOR: run-level human gate -> approve + deploy dry-run")
                orch.decide(run_id, "approve")
        status = (await store.get_run(run_id))["status"]
        log(f"FINAL status={status}")
        log(f"events at runs/{run_id}/events.jsonl")
        return 0 if status == "completed" else 1
    finally:
        if not task.done():
            task.cancel()
        await store.close()


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
