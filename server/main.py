"""FastAPI server: REST API + WebSocket live event streaming.

Run:  .venv/Scripts/python.exe -m uvicorn server.main:app --port 8000
"""

from __future__ import annotations

import asyncio
import json
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from fastapi import FastAPI, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, SecretStr

from server.auth import AccessTokenMiddleware, verify_token
from sia.config import load_settings
from sia.core.broker import EventBroker
from sia.core.events import EventLog
from sia.core.orchestrator import Orchestrator
from sia.core.store import Store
from sia.core.teams import resolve_team
from sia.schemas.workflow import WorkflowSpec


class CreateRunRequest(BaseModel):
    goal: str
    fixture: str | None = None
    repo_path: str | None = None
    allow_clarification: bool = False
    # Stage 3 profiles (§8): auto/economy/standard/advanced presets plus the
    # approved-custom path via team_id/inline_team.
    mode: Literal["auto", "simple", "economy", "standard", "advanced", "custom"] | None = None
    team_id: str | None = None
    inline_team: dict | None = None
    # Stage 4: run an explicit workflow graph instead of asking the planner.
    workflow_id: str | None = None
    workflow: dict | None = None
    # A Claude auth token for THIS run only, when a role routes to a
    # claude_cli provider. Never stored or echoed; SecretStr keeps it out of
    # reprs and logs. See sia/llm/claude_cli.py.
    claude_token: SecretStr | None = None


class DecisionRequest(BaseModel):
    action: Literal["approve", "reject", "improve", "clarify"]
    feedback: str = ""
    # The run dropped its Claude token when it parked at the gate. Every gate
    # decision that leads to more model calls needs one again: "improve" reruns
    # the coder, and "approve"/"reject" run the learning step.
    claude_token: SecretStr | None = None


def _secret(value: SecretStr | None) -> str | None:
    return value.get_secret_value().strip() or None if value is not None else None


async def _require_claude_login(token: str | None) -> None:
    """428 before a run starts, instead of a failed first model call.

    Needed only when some role routes to a claude_cli provider, no token came
    with this request, and the CLI has no normal login of its own either. The
    dashboard reacts to the `claude_login_required` prefix by asking for one.
    """
    if token:
        return
    llm = app.state.orchestrator._llm
    if "claude_cli" not in llm.provider_kinds_in_use():
        return
    from sia.llm.claude_cli import ClaudeCliClient

    command = next(
        cfg.command for cfg in _configured_providers().values() if cfg.kind == "claude_cli"
    )
    if await ClaudeCliClient(command, token=lambda: None).logged_in():
        return
    raise HTTPException(
        status_code=428,
        detail=(
            "claude_login_required: a role uses Claude and the Claude CLI is not "
            "logged in. Enter a Claude auth token (from `claude setup-token`) for "
            "this run, or run `claude auth login` on the server."
        ),
    )


class SkillDecisionRequest(BaseModel):
    action: Literal["approve", "reject"]


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = load_settings()
    app.state.settings = settings
    app.state.store = await Store.create(settings.effective_db_dsn())
    app.state.broker = EventBroker()
    app.state.orchestrator = Orchestrator(settings, app.state.store, app.state.broker)
    app.state.orchestrator.ensure_watchdog()
    # Stage 7: dedicated LLM client for improvement evaluation arms.
    from sia.llm.client import LLMClient as _LLM

    app.state.improvement_llm = _LLM(settings)
    # Stage 2 startup sweep: orphaned runs belong to a dead process.
    if hasattr(app.state.store, "mark_orphaned_running"):
        interrupted = await app.state.store.mark_orphaned_running("interrupted")
        if interrupted:
            print(f"[startup] marked {interrupted} orphaned run(s) as interrupted")
    yield
    await app.state.store.close()


app = FastAPI(title="SIA - Self-Improving Agents", lifespan=lifespan)
# WP-01: registered BEFORE CORSMiddleware so CORS ends up outermost (Starlette
# runs the last-added middleware first) - keeps CORS headers on a 401 instead
# of the browser reporting an opaque CORS failure. Unset SIA_ACCESS_TOKEN =
# fully open, matching local dev today; see server/auth.py.
app.add_middleware(AccessTokenMiddleware)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:5173", "http://127.0.0.1:5173"],
    allow_methods=["*"],
    allow_headers=["*"],
)


# -- REST -------------------------------------------------------------------

@app.get("/healthz")
async def healthz() -> dict:
    """WP-02: shallow liveness probe for hosting platforms - never touches
    the database (unlike GET /api/runs, which stays the deeper probe).
    Exempt from AccessTokenMiddleware (see server/auth.py) so infra health
    checks aren't mistaken for downtime once SIA_ACCESS_TOKEN is set."""
    return {"ok": True}


@app.post("/api/runs")
async def create_run(req: CreateRunRequest) -> dict:
    goal = req.goal.strip()
    if not goal:
        raise HTTPException(status_code=422, detail="goal must not be empty")
    workflow = _resolve_workflow(req.workflow_id, req.workflow)
    claude_token = _secret(req.claude_token)
    await _require_claude_login(claude_token)
    run_id = app.state.orchestrator.start(
        req.goal,
        fixture=req.fixture,
        repo_path=req.repo_path,
        allow_clarification=req.allow_clarification,
        team=resolve_team(req.mode, req.team_id, req.inline_team),
        workflow=workflow,
        claude_token=claude_token,
    )
    return {"run_id": run_id, "team": getattr(req, "mode", None) or req.team_id or "auto"}


def _resolve_workflow(workflow_id: str | None, inline: dict | None):
    """Stage 4: explicit workflow input wins over planner decomposition."""
    from sia.core.workflows import load_workflow

    if inline is not None:
        try:
            return WorkflowSpec.model_validate(inline)
        except Exception as err:
            raise HTTPException(status_code=422, detail=f"invalid workflow: {err}") from err
    if workflow_id:
        try:
            return load_workflow(workflow_id)
        except KeyError as err:
            raise HTTPException(status_code=404, detail=str(err)) from err
        except ValueError as err:
            raise HTTPException(status_code=409, detail=str(err)) from err
        except Exception as err:
            raise HTTPException(status_code=422, detail=f"invalid workflow: {err}") from err
    return None


@app.post("/api/runs/draft")
async def draft_run(req: CreateRunRequest) -> dict:
    """Run-draft flow: normalized goal + resolved team preview + validation
    BEFORE confirmation. Does not start a run."""
    from sia.core.teams import resolve_team

    team = resolve_team(req.mode, req.team_id, req.inline_team)
    return {
        "goal": req.goal.strip(),
        "team": {"name": team.name, "roles": [
            {"id": r.id, "base": r.base, "tools": r.tools,
             "max_steps": r.caps.max_steps}
            for r in team.roles
        ]},
        "quality_loop": {"enabled": team.quality_loop.enabled,
                          "max_fix_iterations": team.quality_loop.max_fix_iterations},
        "verify": team.verify,
        "research": team.research.enabled,
        "gates": {"approval": team.gates.approval},
        "validation": {"ok": True, "problems": []},
        "assumptions": ["single workspace", "python stdlib unless stated"],
    }


# -- Teams (Stage 3) -----------------------------------------------------------

@app.get("/api/teams")
async def list_teams() -> dict:
    from sia.core.teams import list_teams as _list_teams

    return {"teams": _list_teams()}


@app.post("/api/teams")
async def create_team(spec_data: dict) -> dict:
    from sia.core.teams import save_team_spec
    from sia.schemas.team import TeamSpec

    spec = TeamSpec.model_validate(spec_data)
    path = save_team_spec(spec.name, spec)
    return {"ok": True, "name": spec.name, "path": str(path)}


@app.post("/api/teams/{name}/approve")
async def approve_team(name: str) -> dict:
    from sia.core.teams import set_approved

    if not set_approved(name, True):
        raise HTTPException(status_code=404, detail="team not found")
    return {"ok": True}


@app.post("/api/teams/compile")
async def compile_team(req: dict) -> dict:
    """Plain-language description -> validated TeamSpec draft (not approved)."""
    description = str(req.get("description", "")).strip()
    if not description:
        raise HTTPException(status_code=422, detail="description required")
    from sia.llm.client import LLMClient, StructuredOutputError
    from sia.schemas.team import TeamSpec

    llm = LLMClient(app.state.settings)
    instruction = (
        "Compile this plain-language team description into a TeamSpec. Rules: "
        "role base in coder/tester/debugger/verifier/researcher; web_search ONLY "
        "on researcher; quality_loop.enabled requires tester; verify requires "
        "tester; approval gate mandatory; short unique role ids."
    )
    try:
        draft = await llm.complete_structured(
            TeamSpec,
            [
                {"role": "system", "content": instruction},
                {"role": "user", "content": description},
            ],
            role="planner",
            temperature=0.1,
        )
    except StructuredOutputError as err:
        raise HTTPException(status_code=422, detail=f"could not compile team: {err}") from err
    draft.name = "draft"
    draft.approved = False
    stamp = datetime.now(UTC).strftime("%H%M%S%f")[:10]
    draft_id = f"draft-{stamp}"
    from sia.core.teams import save_team_spec

    save_team_spec(draft_id, draft)
    return {"draft_id": draft_id, "spec": json.loads(json.dumps(draft.model_dump(mode="json")))}


# -- Workflows (Stage 4) ---------------------------------------------------------

class WorkflowSaveRequest(BaseModel):
    name: str
    spec: dict
    approved: bool = False


class WorkflowCompileRequest(BaseModel):
    description: str


class GateDecisionRequest(BaseModel):
    approved: bool
    feedback: str = ""


@app.get("/api/workflows")
async def list_workflows() -> dict:
    from sia.core.workflows import list_workflows as _list

    return {"workflows": _list()}


@app.post("/api/workflows/validate")
async def validate_workflow(req: dict) -> dict:
    """Deterministic graph validation - no LLM, no side effects."""
    from sia.core.workflows import validation_problems

    problems = validation_problems(req.get("spec", req))
    return {"valid": not problems, "problems": problems}


@app.post("/api/workflows")
async def save_workflow(req: WorkflowSaveRequest) -> dict:
    from sia.core.workflows import save_workflow, set_approved, validation_problems

    problems = validation_problems(req.spec)
    if problems:
        raise HTTPException(status_code=422, detail={"problems": problems})
    spec = WorkflowSpec.model_validate(req.spec)
    path = save_workflow(req.name, spec)
    if req.approved:
        set_approved(req.name, True)
    return {"ok": True, "name": req.name, "path": str(path), "approved": req.approved}


@app.get("/api/workflows/{name}")
async def get_workflow(name: str) -> dict:
    """Full-spec round-trip for the graphical editor."""
    import yaml as _yaml

    from sia.core.workflows import workflow_file

    path = workflow_file(name)
    if not path.exists():
        raise HTTPException(status_code=404, detail="workflow not found")
    data = _yaml.safe_load(path.read_text(encoding="utf-8-sig")) or {}
    return {"name": name, "approved": bool(data.get("approved", False)), "spec": data}


@app.post("/api/workflows/{name}/approve")
async def approve_workflow(name: str) -> dict:
    from sia.core.workflows import set_approved

    if not set_approved(name, True):
        raise HTTPException(status_code=404, detail="workflow not found")
    return {"ok": True}


@app.post("/api/workflows/compile")
async def compile_workflow(req: WorkflowCompileRequest) -> dict:
    """Plain-language description -> validated WorkflowSpec draft (not approved)."""
    description = str(req.description or "").strip()
    if not description:
        raise HTTPException(status_code=422, detail="description required")
    from sia.core.workflows import compile_workflow_draft, save_workflow
    from sia.llm.client import LLMClient, StructuredOutputError

    llm = LLMClient(app.state.settings)
    stamp = datetime.now(UTC).strftime("%H%M%S%f")[:10]
    draft_id = f"draft-{stamp}"
    try:
        draft = await compile_workflow_draft(llm, description)
    except StructuredOutputError as err:
        raise HTTPException(
            status_code=422, detail=f"could not compile workflow: {err}"
        ) from err
    draft.name = draft.name or draft_id
    save_workflow(draft_id, draft)
    return {
        "draft_id": draft_id,
        "spec": json.loads(json.dumps(draft.model_dump(mode="json"))),
    }


@app.post("/api/runs/{run_id}/gates/{node_id}")
async def decide_workflow_gate(run_id: str, node_id: str, req: GateDecisionRequest) -> dict:
    """Resolve a human_gate node parked inside a workflow-driven run."""
    accepted = app.state.orchestrator.decide_workflow_gate(
        run_id, node_id, approved=req.approved, feedback=req.feedback.strip()
    )
    if not accepted:
        raise HTTPException(status_code=409, detail="no parked gate for that node")
    return {"ok": True}


@app.get("/api/runs")
async def list_runs() -> list[dict]:
    return await app.state.store.list_runs(limit=50)


@app.post("/api/runs/{run_id}/decision")
async def decide_run(run_id: str, req: DecisionRequest) -> dict:
    if req.action == "improve" and not req.feedback.strip():
        raise HTTPException(status_code=422, detail="feedback is required for change requests")
    claude_token = _secret(req.claude_token)
    if req.action in ("approve", "reject", "improve"):
        await _require_claude_login(claude_token)
    accepted = app.state.orchestrator.decide(
        run_id, req.action, req.feedback.strip(), claude_token=claude_token
    )
    if not accepted:
        # gate may be orphaned (server restarted while parked) - recover it directly
        accepted = await app.state.orchestrator.recover_gate(run_id, req.action)
    if not accepted:
        raise HTTPException(status_code=409, detail="no pending decision for this run")
    return {"ok": True}


@app.post("/api/runs/{run_id}/pause")
async def pause_run(run_id: str) -> dict:
    if not await app.state.orchestrator.pause(run_id):
        raise HTTPException(status_code=409, detail="run is not pausable right now")
    return {"ok": True}


@app.post("/api/runs/{run_id}/resume")
async def resume_run(run_id: str) -> dict:
    if not app.state.orchestrator.resume(run_id):
        raise HTTPException(status_code=409, detail="run is not paused")
    return {"ok": True}


@app.post("/api/runs/{run_id}/cancel")
async def cancel_run(run_id: str) -> dict:
    if run_id not in app.state.orchestrator.active_runs:
        raise HTTPException(status_code=409, detail="run is not active")
    ok = app.state.orchestrator.cancel(run_id)
    return {"ok": ok}


@app.post("/api/runs/{run_id}/resume-restart")
async def resume_restarted_run(run_id: str) -> dict:
    """Resume an interrupted run after a server restart (Stage 2 exit gate)."""
    accepted = await app.state.orchestrator.resume_restarted(run_id)
    if not accepted:
        raise HTTPException(status_code=409, detail="run is not resumable")
    return {"ok": True}


@app.get("/api/runs/{run_id}/patch")
async def get_patch(run_id: str, round_no: int = 0) -> dict:
    patch_path = (
        Path(app.state.settings.run_root)
        / run_id
        / f"patch-round{round_no}.diff"
    )
    if not patch_path.exists():
        raise HTTPException(status_code=404, detail="no patch for this round")
    return {"path": str(patch_path), "diff": patch_path.read_text(encoding="utf-8")}


@app.get("/api/runs/{run_id}")
async def get_run(run_id: str) -> dict:
    run = await app.state.store.get_run(run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="run not found")
    log = EventLog(app.state.settings.run_root / run_id / "events.jsonl")
    return {**run, "events": log.read_all()}


def _workspace(run_id: str) -> Path:
    ws = Path(app.state.settings.run_root) / run_id / "workspace"
    if not ws.is_dir():
        raise HTTPException(status_code=404, detail="no workspace for this run")
    return ws


@app.get("/api/runs/{run_id}/files")
async def list_files(run_id: str) -> dict:
    ws = _workspace(run_id)
    files = sorted(
        str(p.relative_to(ws)).replace("\\", "/") for p in ws.rglob("*") if p.is_file()
    )
    return {"files": files}


@app.get("/api/runs/{run_id}/file")
async def read_file(run_id: str, path: str) -> dict:
    ws = _workspace(run_id).resolve()
    target = (ws / path).resolve()
    if not target.is_relative_to(ws):
        raise HTTPException(status_code=400, detail="path escapes workspace")
    if not target.is_file():
        raise HTTPException(status_code=404, detail="file not found")
    try:
        content = target.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        raise HTTPException(status_code=415, detail="binary file") from None
    return {"path": path, "content": content[:100_000]}


# -- Skills (self-improvement) -------------------------------------------------

def _library():
    from sia.skills import SkillsLibrary

    return SkillsLibrary(app.state.settings.skills_dir)


@app.get("/api/skills")
async def list_skills() -> dict:
    lib = _library()
    entries = [dict(**e, content=lib.read_playbook(e["file"]) or "") for e in lib.read_index()]
    return {"skills": entries}


@app.get("/api/skills/proposals")
async def list_proposals(status: str = "pending") -> dict:
    return {"proposals": _library().list_proposals(status)}


@app.post("/api/skills/proposals/{proposal_id}/decision")
async def decide_proposal(proposal_id: str, req: SkillDecisionRequest) -> dict:
    lib = _library()
    if req.action == "approve":
        applied = lib.apply_proposal(proposal_id)
        _git_commit_skills()
        return {"ok": True, "applied": applied}
    if not lib.reject_proposal(proposal_id):
        raise HTTPException(status_code=404, detail="proposal not found")
    return {"ok": True, "applied": []}


def _git_commit_skills() -> None:
    """Best-effort provenance commit for the skills library."""
    import subprocess

    repo_root = Path(__file__).resolve().parents[1]
    try:
        subprocess.run(
            ["git", "add", "skills"],
            cwd=repo_root,
            check=True,
            capture_output=True,
            timeout=30,
        )
        subprocess.run(
            ["git", "commit", "-m", "skills: apply approved proposal"],
            cwd=repo_root,
            check=False,  # nothing to commit is fine
            capture_output=True,
            timeout=30,
        )
    except Exception as err:  # noqa: BLE001 - provenance is best-effort
        print(f"[skills] git commit skipped: {err}")


@app.get("/api/metrics")
async def metrics() -> dict:
    return await app.state.store.get_metrics()


# -- Organizations + Support (Stage 5) ---------------------------------------------

class OrgSaveRequest(BaseModel):
    name: str
    spec: dict
    approved: bool = False


class OrgCompileRequest(BaseModel):
    description: str
    answers: str = ""


@app.post("/api/organizations/compile")
async def compile_organization(req: OrgCompileRequest) -> dict:
    """Plain-language -> bounded clarification -> validated OrganizationSpec
    draft (never auto-approved). Unsupported designs return concrete problems."""
    from sia.core.organizations import clarify_need, compile_organization_draft
    from sia.plugins.support import INSTALLED_BASES, SUPPORT_TOOL_SPECS

    description = str(req.description or "").strip()
    if not description:
        raise HTTPException(status_code=422, detail="description required")
    from sia.llm.client import LLMClient, StructuredOutputError
    llm = LLMClient(app.state.settings)
    clarification = await clarify_need(llm, description)
    draft, problems = None, []
    if not clarification.needs_clarification or req.answers.strip():
        try:
            draft, problems = await compile_organization_draft(
                llm, description, answers=req.answers,
                installed_bases=INSTALLED_BASES,
                installed_tools=set(SUPPORT_TOOL_SPECS),
            )
        except StructuredOutputError as err:
            raise HTTPException(
                status_code=422, detail=f"could not compile organization: {err}"
            ) from err
    return {
        "clarification": clarification.model_dump(),
        "draft": draft.model_dump(mode="json") if draft else None,
        "problems": problems,
    }


@app.get("/api/organizations")
async def list_organizations() -> dict:
    from sia.core.organizations import list_organizations as _list
    from sia.plugins.support import INSTALLED_BASES, SUPPORT_TOOL_SPECS

    return {"organizations": _list(set(INSTALLED_BASES), set(SUPPORT_TOOL_SPECS))}


@app.post("/api/organizations")
async def save_organization(req: OrgSaveRequest) -> dict:
    import yaml as _yaml

    from sia.core.organizations import org_file, save_organization, set_approved
    from sia.plugins.support import INSTALLED_BASES, SUPPORT_TOOL_SPECS
    from sia.schemas.organization import OrganizationSpec

    try:
        spec = OrganizationSpec.model_validate(req.spec)
    except Exception as err:
        raise HTTPException(status_code=422, detail=f"invalid organization: {err}") from err
    problems = spec.validate(set(INSTALLED_BASES), set(SUPPORT_TOOL_SPECS))
    if problems:
        raise HTTPException(status_code=422, detail={"problems": problems})
    save_organization(req.name, spec)
    if req.approved:
        set_approved(req.name, True)
    data = _yaml.safe_load(org_file(req.name).read_text(encoding="utf-8-sig")) or {}
    return {"ok": True, "name": req.name, "version": data.get("version", 1),
            "approved": bool(data.get("approved", False))}


@app.get("/api/organizations/{name}")
async def get_organization(name: str) -> dict:
    import yaml as _yaml

    from sia.core.organizations import org_file

    path = org_file(name)
    if not path.exists():
        raise HTTPException(status_code=404, detail="organization not found")
    data = _yaml.safe_load(path.read_text(encoding="utf-8-sig")) or {}
    return {"name": name, "approved": bool(data.get("approved", False)),
            "version": data.get("version", 1), "spec": data}


@app.post("/api/organizations/{name}/approve")
async def approve_organization(name: str) -> dict:
    from sia.core.organizations import set_approved

    if not set_approved(name, True):
        raise HTTPException(status_code=404, detail="organization not found")
    return {"ok": True}


def _support_world(org_name: str):
    """World bound to one approved org version; policy comes from the spec."""
    from sia.core.organizations import load_organization
    from sia.plugins.support import SupportWorld

    cache = getattr(app.state, "support_worlds", None)
    if cache is None:
        cache = app.state.support_worlds = {}
    org = load_organization(org_name)
    entry = cache.get(org_name)
    if entry is None or entry[0].model_dump() != org.model_dump():
        world = SupportWorld(policy=org.policies)
        cache[org_name] = (org, world)
    return org, cache[org_name][1]


class TicketSeedRequest(BaseModel):
    tickets: list[dict] = []
    customers: dict = {}
    orders: dict = {}
    kb_docs: list[dict] = []


@app.post("/api/support/{org_name}/seed")
async def seed_support_world(org_name: str, req: TicketSeedRequest) -> dict:
    org, world = _support_world(org_name)
    summary = world.seed(req.model_dump())
    return {"ok": True, "org": org.name, **summary}


@app.post("/api/support/{org_name}/tickets")
async def add_support_ticket(org_name: str, ticket: dict) -> dict:
    _, world = _support_world(org_name)
    t = world.add_ticket(ticket)
    return {"ok": True, "id": t.id, "state": t.state,
            "sensitive_reason": t.sensitive_reason,
            "injection_suspect": t.injection_suspect,
            "linked_duplicate_of": t.linked_duplicate_of}


@app.get("/api/support/{org_name}/tickets")
async def list_support_tickets(org_name: str) -> dict:
    _, world = _support_world(org_name)
    return {"tickets": [
        {
            "id": t.id, "state": t.state, "subject": t.subject,
            "customer_email": t.customer_email,
            "sensitive_reason": t.sensitive_reason,
            "injection_suspect": t.injection_suspect,
            "linked_duplicate_of": t.linked_duplicate_of,
            "outcome": t.outcome,
            "refunds": t.refunds,
        }
        for t in world.tickets.values()
    ]}


@app.get("/api/support/{org_name}/tickets/{ticket_id}")
async def get_support_ticket(org_name: str, ticket_id: str) -> dict:
    _, world = _support_world(org_name)
    if ticket_id not in world.tickets:
        raise HTTPException(status_code=404, detail="ticket not found")
    view = world.ticket_view(ticket_id)
    approvals = [a.__dict__ for a in world.approvals.pending.values()
                 if a.ticket_id == ticket_id]
    return {**view, "pending_approvals": approvals}


@app.get("/api/support/{org_name}/approvals")
async def pending_approvals(org_name: str) -> dict:
    _, world = _support_world(org_name)
    return {"approvals": [
        {"id": a.id, "kind": a.kind, "ticket_id": a.ticket_id, "detail": a.detail,
         "data": a.data}
        for a in world.approvals.pending.values()
    ]}


class ApprovalDecisionRequest(BaseModel):
    approved: bool
    actor: str = "operator"


@app.post("/api/support/{org_name}/approvals/{approval_id}")
async def decide_approval(org_name: str, approval_id: str, req: ApprovalDecisionRequest) -> dict:
    _, world = _support_world(org_name)
    token = world.approvals.resolve(approval_id, approved=req.approved, actor=req.actor)
    if token is None:
        raise HTTPException(status_code=404, detail="approval not found (already resolved?)")
    if token.kind == "human_refund" and req.approved:
        # Mint the refund the human just authorized from the token's
        # MACHINE-READABLE payload. Prose (`detail`) is display-only - parsing
        # it corrupted financial records when customer reasons contained
        # ordinary words like "on" (gap G1, fixed 2026-08-24).
        payload = token.data or {}
        amount = float(payload.get("amount", 0.0))
        order_id = str(payload.get("order_id", ""))
        ticket = world.tickets.get(token.ticket_id)
        if ticket is not None:
            ticket.refunds.append({"order_id": order_id, "amount": amount,
                                   "token": token.id,
                                   "currency": payload.get("currency"),
                                   "approved_by": f"human:{req.actor}"})
            if ticket.state == "pending_approval":
                ticket.state = "open"
    if token.kind == "human_communication" and req.approved:
        world.tokens_issued.append(token)
    return {"ok": True, "token": token.actor}


@app.get("/api/support/{org_name}/report")
async def support_report(org_name: str) -> dict:
    _, world = _support_world(org_name)
    return world.complaint_report()


@app.post("/api/support/{org_name}/runs")
async def run_support_queue(org_name: str) -> dict:
    """Process all open tickets through the generic scheduler (background task).

    The durable run_id is returned immediately so operators can watch the
    live event stream on WS /ws/{run_id} and poll GET .../runs/{run_id}.
    """
    import asyncio as _asyncio
    import uuid as _uuid
    from datetime import UTC
    from datetime import datetime as _dt

    from sia.core.support_runner import SupportRunner
    from sia.llm.client import LLMClient

    org, world = _support_world(org_name)
    runner = SupportRunner(org, world, llm=LLMClient(app.state.settings),
                           broker=app.state.broker, settings=app.state.settings)
    open_ids = [t for t, tk in world.tickets.items() if tk.state == "open"]
    if not open_ids:
        return {"accepted": False, "reason": "no open tickets"}
    stamp = _dt.now(UTC).strftime("%Y%m%d-%H%M%S")
    run_id = f"support-{stamp}-{_uuid.uuid4().hex[:6]}"
    runs = getattr(app.state, "support_runs", None)
    if runs is None:
        runs = app.state.support_runs = {}

    async def _job():
        result = await runner.run(open_ids, run_id=run_id)
        runs[run_id] = {"done": True, "result": result}
        return result

    task = _asyncio.create_task(_job())
    runs[run_id] = {"task": task, "done": False, "result": None, "tickets": len(open_ids)}
    return {"accepted": True, "run_id": run_id, "tickets": len(open_ids),
            "ws": f"/ws/{run_id}"}


@app.get("/api/support/{org_name}/runs/{run_id}")
async def support_run_status(org_name: str, run_id: str) -> dict:
    runs = getattr(app.state, "support_runs", {})
    entry = runs.get(run_id)
    if entry is None:
        raise HTTPException(status_code=404, detail="support run not found")
    if "task" in entry and not entry["done"]:
        return {"run_id": run_id, "done": False, "tickets": entry.get("tickets", 0)}
    result = entry.get("result") or {}
    return {"run_id": run_id, "done": True, "results": result.get("results", {}),
            "report": result.get("report", {}), "failures": result.get("failures", {})}


# -- Runtime settings (WP-05): provider keys, role routes, no restart -----------

class RuntimeProviderUpsertRequest(BaseModel):
    name: str
    base_url: str
    api_key: str | None = None


class RuntimeRoleUpsertRequest(BaseModel):
    name: str
    provider: str
    model: str


def _configured_providers() -> dict:
    """settings.yaml providers, or {} before startup has loaded settings."""
    providers = getattr(getattr(app.state, "settings", None), "providers", None)
    return providers if isinstance(providers, dict) else {}


def _mask_provider_entries(providers: dict[str, dict]) -> dict[str, dict]:
    from sia.core.runtime_settings import mask_key

    return {
        name: {"base_url": cfg.get("base_url"), "api_key_masked": mask_key(cfg.get("api_key"))}
        for name, cfg in providers.items()
    }


@app.get("/api/settings/providers")
async def list_runtime_providers() -> dict:
    from sia.core.runtime_settings import RuntimeSettingsStore

    return {
        "providers": _mask_provider_entries(RuntimeSettingsStore().list_providers()),
        # Providers named in settings.yaml, so the model picker can offer them
        # without re-entering them as runtime providers. Kind only - no keys.
        "configured": {name: {"kind": cfg.kind} for name, cfg in _configured_providers().items()},
    }


@app.put("/api/settings/providers")
async def upsert_runtime_provider(req: RuntimeProviderUpsertRequest) -> dict:
    """Operator-supplied provider (any OpenAI-compatible endpoint), or a key
    override for a provider already named in config/settings.yaml. Takes
    effect on the NEXT LLM call, no restart - see src/sia/llm/client.py's
    _effective_provider(). The key is never echoed back by this endpoint."""
    from sia.core.runtime_settings import RuntimeSettingsStore, mask_key

    configured = _configured_providers().get(req.name)
    if configured is not None and configured.kind == "claude_cli":
        # This endpoint persists keys to config/runtime_settings.json. A Claude
        # token is never written anywhere; it is entered per run instead.
        raise HTTPException(
            status_code=422,
            detail="Claude tokens are not stored - one is asked for when a run needs it",
        )
    entry = RuntimeSettingsStore().put_provider(
        req.name, base_url=req.base_url, api_key=req.api_key
    )
    return {"ok": True, "name": req.name, "base_url": entry["base_url"],
            "api_key_masked": mask_key(entry.get("api_key"))}


@app.get("/api/settings/providers/{name}/models")
async def list_provider_models(name: str) -> dict:
    """WP-19: what this provider actually offers, so a model can be picked from
    a list rather than typed and discovered wrong when a run fails.

    Doubles as the connection test - status is `ok`, `auth-error`,
    `bad-endpoint` or `unreachable`, classified by the same code the CLI probe
    uses so the two can never disagree. A provider that does not implement
    models.list() reports `bad-endpoint`; the caller should fall back to a
    free-text model field rather than treating that as fatal.

    `cost` is a HINT, never a price: `local` for on-machine providers, `free`
    for a `-free` suffix, `unknown` otherwise. Model endpoints return no pricing
    field, so `unknown` genuinely means unknown - not 'paid'.
    """
    from sia.llm.probe import cost_hint, probe_provider

    result = await probe_provider(app.state.settings, name)
    configured = _configured_providers().get(name)
    kind = configured.kind if configured is not None else "openai_compatible"
    return {
        "provider": name,
        "status": result.status,
        "detail": result.detail,
        "models": [
            {"id": m, "cost": cost_hint(name, m, kind)}
            # Claude's list is curated cheapest-first; keep that order.
            for m in (result.models if kind == "claude_cli" else sorted(result.models))
        ],
    }


@app.get("/api/settings/ingest-roots")
async def list_ingest_roots() -> dict:
    """WP-20: which directories may be used as a `repo_path`, and what is in them.

    The UI offers this instead of a free-text path box, so the control and the
    convenience are the same thing: you can only pick something permitted.
    Deny-by-default - an unconfigured install returns no roots and the run form
    says so rather than silently failing later.
    """
    settings = app.state.settings
    roots = list(getattr(getattr(settings, "ingest", None), "allowed_roots", []) or [])
    out: list[dict] = []
    for root in roots:
        rp = Path(root).expanduser()
        entry: dict = {"root": str(rp), "exists": rp.is_dir(), "repositories": []}
        if entry["exists"]:
            try:
                entry["repositories"] = sorted(
                    p.name for p in rp.iterdir()
                    if p.is_dir() and not p.name.startswith(".")
                )[:200]
            except OSError as err:
                entry["error"] = str(err)[:200]
        out.append(entry)
    return {"roots": out}


@app.get("/api/settings/roles")
async def list_runtime_roles() -> dict:
    from sia.core.runtime_settings import RuntimeSettingsStore

    return {"roles": RuntimeSettingsStore().list_roles()}


@app.put("/api/settings/roles")
async def upsert_runtime_role(req: RuntimeRoleUpsertRequest) -> dict:
    """Operator override of a role's provider/model, ahead of both the
    static settings.yaml assignment and any Stage 8 tuned-model promotion -
    see LLMClient._runtime_role_override()."""
    from sia.core.runtime_settings import RuntimeSettingsStore

    entry = RuntimeSettingsStore().put_role(req.name, provider=req.provider, model=req.model)
    return {"ok": True, "name": req.name, **entry}


# -- Security platform (Stage 6): secrets, connectors, action ledger -------------

class SecretSetRequest(BaseModel):
    name: str
    value: str


def _secret_broker():
    """Return the shared server SecretBroker wired to the process-wide redactor."""
    broker = getattr(app.state, "secret_broker", None)
    if broker is None:
        from sia.core.redaction import default_redactor
        from sia.core.secrets import SecretBroker

        broker = app.state.secret_broker = SecretBroker(
            redactor=default_redactor(), load_env=True
        )
    return broker


@app.post("/api/secrets/{org_name}/{connector}")
async def set_secret(org_name: str, connector: str, req: SecretSetRequest) -> dict:
    """Admin-scoped secret storage; values are redaction-registered and never
    returned again (only handle descriptions)."""
    _secret_broker().set_secret(org_name, connector, req.name, req.value)
    return {"ok": True, "stored": f"{connector}/{req.name}",
            "note": "value never returned by any endpoint"}


@app.get("/api/secrets/{org_name}")
async def list_secrets(org_name: str) -> dict:
    broker = getattr(app.state, "secret_broker", None)
    if broker is None:
        return {"secrets": []}
    return {"secrets": broker.describe(org_name)}


class ConnectorRegisterRequest(BaseModel):
    name: str
    mode: Literal["simulated", "staged", "live"]
    base_url: str = ""
    staging_base_url: str = ""
    network_scope: dict = {}


@app.get("/api/connectors/{org_name}")
async def list_connectors(org_name: str) -> dict:
    manager = _connector_manager()
    return manager.load(org_name)


@app.post("/api/connectors/{org_name}")
async def register_connector(org_name: str, req: ConnectorRegisterRequest) -> dict:
    from sia.plugins.connectors import ConnectorConfig

    manager = _connector_manager()
    cfg = ConnectorConfig(
        name=req.name, mode=req.mode, base_url=req.base_url,
        staging_base_url=req.staging_base_url,
        network_scope=req.network_scope or {
            "allowed_hosts": [], "allowed_methods": ["GET"],
        },
    )
    return manager.register(org_name, cfg)


@app.post("/api/connectors/{org_name}/canary")
async def canary_connector(org_name: str) -> dict:
    """Probe the newest connector; any failure rolls the COMPLETE prior
    configuration bundle back automatically (exit gate)."""

    from sia.core.support_runner import SupportRunner  # noqa: F401 - ensure plugins loaded
    from sia.plugins.connectors import build_connector

    manager = _connector_manager()

    async def probe(cfg) -> None:
        conn = build_connector(cfg, world=None)
        tickets = await conn.fetch_tickets()
        if not isinstance(tickets, list):
            raise TypeError("canary probe returned malformed ticket list")

    result = await manager.canary(org_name, probe)
    return result


def _connector_manager():
    from sia.core.action_ledger import ExternalActionLedger
    from sia.core.approval_signing import ActionSigner
    from sia.plugins.connectors import ConnectorManager

    manager = getattr(app.state, "connector_manager", None)
    if manager is None:
        manager = app.state.connector_manager = ConnectorManager(
            ledger=ExternalActionLedger(app.state.settings.run_root / "external-actions.jsonl"),
            signer=ActionSigner(),
        )
    return manager


@app.get("/api/actions")
async def action_ledger_entries(org: str | None = None,
                                key: str | None = None) -> dict:
    """Read view over the immutable external-action ledger."""
    from pathlib import Path

    from sia.core.action_ledger import ExternalActionLedger

    path = Path(app.state.settings.run_root) / "external-actions.jsonl"
    ledger = ExternalActionLedger(path)
    return {"actions": ledger.entries(org_id=org, idempotency_key=key)}


class ExternalActionRequest(BaseModel):
    subject: str
    content: str
    kind: str = "connector.post_note"
    requested_by: str = "support-agent"


@app.post("/api/support/{org_name}/actions/request")
async def request_external_action(org_name: str, req: ExternalActionRequest) -> dict:
    """A worker asks for a consequential external action; an operator must
    approve it before a signed token is minted."""
    import hashlib
    import uuid as _uuid

    pending = getattr(app.state, "pending_external_actions", None)
    if pending is None:
        pending = app.state.pending_external_actions = {}
    queue = pending.setdefault(org_name, [])
    digest = "sha256:" + hashlib.sha256(req.content.encode()).hexdigest()
    rid = f"ext-{_uuid.uuid4().hex[:8]}"
    entry = {
        "id": rid, "subject": req.subject, "kind": req.kind,
        "content": req.content, "artifact_digest": digest,
        "requested_by": req.requested_by, "status": "pending",
    }
    queue.append(entry)
    return {"ok": True, **{k: entry[k] for k in ("id", "subject", "artifact_digest")}}


@app.get("/api/support/{org_name}/actions")
async def list_external_action_requests(org_name: str) -> dict:
    pending = getattr(app.state, "pending_external_actions", {})
    return {"requests": [
        {k: e[k] for k in ("id", "subject", "kind", "artifact_digest",
                           "requested_by", "status")}
        for e in pending.get(org_name, [])
    ]}


class ExternalActionDecisionRequest(BaseModel):
    approved: bool
    actor: str = "operator"


@app.post("/api/support/{org_name}/actions/{action_id}/decision")
async def decide_external_action(org_name: str, action_id: str,
                                 req: ExternalActionDecisionRequest) -> dict:
    """Operator decision on a requested external action; approval mints a
    SIGNED token bound to the exact artifact digest for bridge.mutate()."""

    pending = getattr(app.state, "pending_external_actions", {})
    entry = next((e for e in pending.get(org_name, [])
                  if e["id"] == action_id), None)
    if entry is None:
        raise HTTPException(status_code=404, detail="request not found")
    if entry["status"] != "pending":
        raise HTTPException(status_code=409, detail="already decided")
    if not req.approved:
        entry["status"] = "denied"
        return {"ok": True, "status": "denied"}
    signer = _connector_manager().signer
    token = signer.sign({
        "kind": "external_action", "subject": entry["subject"],
        "artifact_digest": entry["artifact_digest"],
    }, ttl_seconds=600)
    entry["status"] = "approved"
    return {"ok": True, "status": "approved", "token": token,
            "expires_hint": "600s; single-use"}


# -- Repo connector (WP-06): GitHub, patch -> pull request ----------------------
#
# Same request -> approve -> execute shape as the support-domain external
# actions above, reusing the SAME signer/ledger via _connector_manager() -
# a mutation is never called directly, always through ExternalActionBridge.

REPO_ORG = "repos"  # fixed secret-broker namespace for the repo connector


class RepoConnectRequest(BaseModel):
    token: str


@app.post("/api/repos/connect")
async def connect_github(req: RepoConnectRequest) -> dict:
    """Store a GitHub PAT via the existing secret broker (not a parallel
    credential store) - see src/sia/plugins/connectors/github.py's module
    docstring for why a PAT rather than full OAuth. Value is never
    returned by any endpoint."""
    _secret_broker().set_secret(REPO_ORG, "github", "pat", req.token)
    return {"ok": True, "connected": "github"}


def _github_connector():
    from sia.core.action_control import EgressGuard, NetworkScope
    from sia.plugins.connectors.github import GitHubConnector

    broker = getattr(app.state, "secret_broker", None)
    if broker is None or not broker.has_secret(REPO_ORG, "github", "pat"):
        raise HTTPException(
            status_code=409, detail="GitHub not connected - POST /api/repos/connect first"
        )
    lease = broker.issue_lease(REPO_ORG, "github", names=["pat"], ttl_seconds=60)
    values, _lease = broker.resolve(lease.token)
    broker.revoke(lease.token)  # single use for this call, server-side only
    scope = NetworkScope(allowed_hosts=["api.github.com"], allowed_methods=["GET", "POST"])
    return GitHubConnector(EgressGuard(scope), token=values["pat"])


@app.get("/api/repos/list")
async def list_repos() -> dict:
    from sia.plugins.connectors.github import GitHubConnectorError

    connector = _github_connector()
    try:
        return {"repos": await connector.list_repos()}
    except GitHubConnectorError as err:
        # A real GitHub API failure (bad/expired token, rate limit, etc.) -
        # a typed error the operator can act on, never a raw 500.
        raise HTTPException(status_code=422, detail=str(err)) from err
    except PermissionError as err:
        raise HTTPException(status_code=422, detail=str(err)) from err


class PullRequestCreateRequest(BaseModel):
    title: str
    head: str
    base: str = "main"
    body: str = ""


@app.post("/api/repos/{owner}/{repo}/pulls/request")
async def request_pull_request(owner: str, repo: str, req: PullRequestCreateRequest) -> dict:
    """Queue a PR-creation action for human approval - mirrors
    /api/support/{org}/actions/request exactly."""
    import uuid as _uuid

    from sia.core.approval_signing import artifact_digest

    pending = getattr(app.state, "pending_repo_actions", None)
    if pending is None:
        pending = app.state.pending_repo_actions = {}
    key = f"{owner}/{repo}"
    queue = pending.setdefault(key, [])
    content = json.dumps(
        {"title": req.title, "head": req.head, "base": req.base, "body": req.body},
        sort_keys=True,
    )
    digest = artifact_digest(content)
    rid = f"pr-{_uuid.uuid4().hex[:8]}"
    entry = {
        "id": rid, "subject": key, "content": content, "artifact_digest": digest,
        "title": req.title, "head": req.head, "base": req.base, "body": req.body,
        "status": "pending",
    }
    queue.append(entry)
    return {"ok": True, "id": rid, "subject": key, "artifact_digest": digest}


@app.get("/api/repos/{owner}/{repo}/pulls/requests")
async def list_pull_request_requests(owner: str, repo: str) -> dict:
    pending = getattr(app.state, "pending_repo_actions", {})
    key = f"{owner}/{repo}"
    return {"requests": [
        {k: e[k] for k in ("id", "subject", "title", "artifact_digest", "status")}
        for e in pending.get(key, [])
    ]}


@app.post("/api/repos/{owner}/{repo}/pulls/requests/{action_id}/decision")
async def decide_pull_request(owner: str, repo: str, action_id: str,
                              req: ExternalActionDecisionRequest) -> dict:
    """Operator decision; approval mints a SIGNED token bound to the exact
    PR-fields digest, same as the support-domain decision endpoint."""
    pending = getattr(app.state, "pending_repo_actions", {})
    key = f"{owner}/{repo}"
    entry = next((e for e in pending.get(key, []) if e["id"] == action_id), None)
    if entry is None:
        raise HTTPException(status_code=404, detail="request not found")
    if entry["status"] != "pending":
        raise HTTPException(status_code=409, detail="already decided")
    if not req.approved:
        entry["status"] = "denied"
        return {"ok": True, "status": "denied"}
    signer = _connector_manager().signer
    token = signer.sign({
        "kind": "external_action", "subject": entry["subject"],
        "artifact_digest": entry["artifact_digest"],
    }, ttl_seconds=600)
    entry["status"] = "approved"
    entry["approval_token"] = token
    return {"ok": True, "status": "approved", "token": token,
            "expires_hint": "600s; single-use"}


@app.post("/api/repos/{owner}/{repo}/pulls/requests/{action_id}/execute")
async def execute_pull_request(owner: str, repo: str, action_id: str) -> dict:
    """Actually opens the PR on GitHub, gated by the signed approval from
    the decision step. Real mutations stay blocked unless
    SIA_ENABLE_STAGED_MUTATION=1 is set server-side (connector_mode="live"
    routes through the same _mutation_allowed() guard every other
    connector mutation does - see src/sia/plugins/connectors/__init__.py)."""
    from sia.plugins.connectors import ExternalActionBridge

    pending = getattr(app.state, "pending_repo_actions", {})
    key = f"{owner}/{repo}"
    entry = next((e for e in pending.get(key, []) if e["id"] == action_id), None)
    if entry is None:
        raise HTTPException(status_code=404, detail="request not found")
    if entry["status"] != "approved":
        raise HTTPException(status_code=409, detail=f"not approved (status={entry['status']})")

    manager = _connector_manager()
    connector = _github_connector()
    bridge = ExternalActionBridge(ledger=manager.ledger, signer=manager.signer, org_id=REPO_ORG)

    async def _call() -> dict:
        return await connector.create_pull_request(
            owner=owner, repo=repo, title=entry["title"], head=entry["head"],
            base=entry["base"], body=entry["body"],
        )

    try:
        result = await bridge.mutate(
            connector_mode="live",
            call=_call,
            subject=entry["subject"],
            content=entry["content"],
            approval_token=entry["approval_token"],
            kind="connector.create_pull_request",
            actor="operator",
            idempotency_key=f"pr:{key}:{action_id}",
            metadata={"owner": owner, "repo": repo},
        )
    except Exception as err:
        raise HTTPException(status_code=422, detail=str(err)) from err
    entry["status"] = "executed"
    return {"ok": True, "result": result}


# -- Self-improvement governance (Stage 7) ------------------------------------------

class MineRequest(BaseModel):
    run_ids: list[str]


@app.post("/api/improvement/mine")
async def mine_episodes(req: MineRequest) -> dict:
    """Mine terminal runs into redacted Episode records; return failure clusters."""

    from sia.core.episodes import cluster_failures, mine_runs, summarize_clusters
    from sia.skills import SkillsLibrary

    lib = SkillsLibrary(app.state.settings.skills_dir)
    episodes = mine_runs(req.run_ids, app.state.settings.run_root,
                         lib.root / "episodes")
    clusters = cluster_failures(episodes)
    return {"episodes": episodes,
            "clusters": summarize_clusters(clusters)}


@app.get("/api/improvement/clusters")
async def improvement_clusters(min_size: int = 2) -> dict:

    from sia.core.episodes import cluster_failures, load_episodes, summarize_clusters
    from sia.skills import SkillsLibrary

    lib = SkillsLibrary(app.state.settings.skills_dir)
    eps = load_episodes(lib.root / "episodes")
    return {"clusters": summarize_clusters(cluster_failures(eps, min_size=min_size))}


class CandidateRequest(BaseModel):
    name: str
    role: str
    content: str
    trigger: str = ""
    anti_trigger: str = ""
    source_episodes: list[str] = []


@app.get("/api/improvement/candidates")
async def list_candidates(status: str | None = None) -> dict:
    from sia.core.promotion import SkillGovernor
    from sia.skills import SkillsLibrary

    gov = SkillGovernor(SkillsLibrary(app.state.settings.skills_dir))
    return {"candidates": gov.list_candidates(status)}


@app.post("/api/improvement/candidates")
async def create_candidate(req: CandidateRequest) -> dict:
    from sia.core.promotion import SkillGovernor
    from sia.skills import SkillsLibrary

    gov = SkillGovernor(SkillsLibrary(app.state.settings.skills_dir))
    record = gov.save_candidate(
        name=req.name, role=req.role, content=req.content,
        trigger=req.trigger, anti_trigger=req.anti_trigger,
        source_episodes=req.source_episodes)
    problems = gov.precheck(record)
    if problems:
        record["status"] = "rejected"
        record["rejection_reasons"] = problems
        gov._set_candidate(record)
    return {"ok": True, "id": record["id"], "status": record["status"],
            "problems": problems}


class EvalRunRequest(BaseModel):
    suite_path: str = "evals/suites/frozen/python-micro.json"


@app.post("/api/improvement/candidates/{cid}/evaluate")
async def evaluate_candidate(cid: str, req: EvalRunRequest) -> dict:
    """Champion/challenger evaluation on the frozen suite (LIVE LLM arms)."""
    from pathlib import Path as _Path

    from sia.core.eval_suite import (
        BASELINE_SYSTEM,
        load_suite,
        run_arm,
        skill_system,
        summarize,
    )
    from sia.core.promotion import SkillGovernor
    from sia.skills import SkillsLibrary

    lib = SkillsLibrary(app.state.settings.skills_dir)
    gov = SkillGovernor(lib)
    cand = gov.get_candidate(cid)
    if cand is None:
        raise HTTPException(status_code=404, detail="candidate not found")
    cases, suite_sha = load_suite(_Path(req.suite_path))

    champion_entry = next((e for e in lib.read_index()
                           if e["name"] != cand["name"]
                           and e.get("role") == cand["role"]
                           and e.get("status", "active") == "active"), None)
    champion_text = lib.read_playbook(champion_entry["file"]) if champion_entry else None

    async def arm(system_prompt: str, label: str):
        return await run_arm(cases, llm=app.state.improvement_llm,
                             system_prompt=system_prompt,
                             work_root=_Path(app.state.settings.run_root) / cid,
                             label=label)

    champ_results = await arm(BASELINE_SYSTEM +
                              (f"\n\n{champion_text}" if champion_text else ""),
                              "champion")
    chall_results = await arm(skill_system(None, cand["content"]), "challenger")
    comparison = {
        "suite_sha256": suite_sha,
        "suite_path": req.suite_path,
        "champion": summarize(champ_results),
        "challenger": summarize(chall_results),
        "summary": f"held_out {chall_results and summarize(chall_results)['splits'].get('held_out', {}).get('passed', 0)}"
                   f" vs {summarize(champ_results)['splits'].get('held_out', {}).get('passed', 0)}",
    }
    cand["eval"] = comparison
    cand["status"] = "review"
    gov._set_candidate(cand)
    return {"ok": True, "comparison": comparison}


@app.post("/api/improvement/candidates/{cid}/promote")
async def promote_candidate(cid: str) -> dict:
    from pathlib import Path as _Path

    from sia.core.episodes import load_episodes
    from sia.core.eval_suite import load_suite
    from sia.core.promotion import SkillGovernor
    from sia.skills import SkillsLibrary

    lib = SkillsLibrary(app.state.settings.skills_dir)
    gov = SkillGovernor(lib)
    cand = gov.get_candidate(cid)
    if cand is None:
        raise HTTPException(status_code=404, detail="candidate not found")
    eval_data = cand.get("eval")
    if not eval_data:
        raise HTTPException(status_code=409, detail="evaluate the candidate first")
    suite_file = _Path(eval_data.get("suite_path",
                                     "evals/suites/frozen/python-micro.json"))
    _, current_sha = load_suite(suite_file)
    episodes = load_episodes(lib.root / "episodes")
    ok, reasons = gov.evaluate_gate(cand, eval_data, episodes, current_sha)
    if not ok:
        cand["status"] = "rejected"
        cand["rejection_reasons"] = reasons
        gov._set_candidate(cid and cand)
        return {"promoted": False, "reasons": reasons}
    outcome = gov.promote(cand, eval_data)
    canary_ok, why = gov.canary_check(eval_data)
    if not canary_ok:
        rolled = gov.rollback_latest_promotion(cand["name"], cand["role"])
        cand["status"] = "deprecated"
        cand["rejection_reasons"] = [f"canary failed: {why}"]
        gov._set_candidate(cand)
        return {"promoted": False, "canary_failed": True,
                "rolled_back": rolled, "reasons": [why]}
    cand["status"] = "active"
    gov._set_candidate(cand)
    return {"promoted": True, **outcome, "canary": why}


@app.post("/api/improvement/skills/{name}/rollback")
async def rollback_skill(name: str, role: str = "coder") -> dict:
    from sia.core.promotion import SkillGovernor
    from sia.skills import SkillsLibrary

    gov = SkillGovernor(SkillsLibrary(app.state.settings.skills_dir))
    ok = gov.rollback_latest_promotion(name, role)
    if not ok:
        raise HTTPException(status_code=409, detail="no rollback snapshot found")
    return {"ok": True, "rolled_back_to": name}


# -- Fine-tuned role models (Stage 8) -------------------------------------------------


def _tuning_deps():
    """BuilderDeps over the default config/models registries."""
    from sia.core.tuning.adapters import BuilderDeps
    from sia.core.tuning.registries import (
        ActivePolicyStore,
        AdapterRegistry,
        BaseModelRegistry,
        DatasetRegistry,
        EvaluationRegistry,
        ServingRegistry,
        TokenizerRegistry,
        TrainerRegistry,
    )

    return BuilderDeps(
        datasets=DatasetRegistry(),
        base_models=BaseModelRegistry(),
        tokenizers=TokenizerRegistry(),
        trainers=TrainerRegistry(),
        evaluations=EvaluationRegistry(),
        adapters=AdapterRegistry(),
        active=ActivePolicyStore(),
        serving=ServingRegistry(),
    )


class ModelDatasetRequest(BaseModel):
    name: str
    role: str = "coder"
    project_id: str | None = None
    before: str | None = None
    suite_path: str = "evals/suites/frozen/python-micro.json"
    consent_by: str = ""     # who authorized training use of this data


@app.get("/api/models/datasets")
async def list_model_datasets() -> dict:
    deps = _tuning_deps()
    return {"datasets": [d.to_dict() for d in deps.datasets.all()]}


@app.post("/api/models/datasets")
async def build_model_dataset(req: ModelDatasetRequest) -> dict:
    """Governed dataset build from mined episodes. Consent must be explicit:
    the request records WHO authorized training use of this data."""
    import hashlib
    from pathlib import Path as _Path

    from sia.core.episodes import load_episodes
    from sia.core.events import EventLog
    from sia.core.redaction import default_redactor
    from sia.core.tuning.dataset import BuildPolicy, DatasetBuildError, build_dataset
    from sia.skills import SkillsLibrary

    if not req.consent_by.strip():
        raise HTTPException(
            status_code=422,
            detail="dataset build requires explicit consent_by (who authorized "
                   "training use of this data)")
    lib = SkillsLibrary(app.state.settings.skills_dir)
    episodes = [e for e in load_episodes(lib.root / "episodes")
                if e.get("role_hint", req.role) == req.role]
    events_index = {}
    for ep in episodes:
        log_path = _Path(app.state.settings.run_root) / ep["run_id"] / "events.jsonl"
        if log_path.exists():
            events_index[ep["run_id"]] = EventLog(log_path).read_all()
    suite_file = _Path(req.suite_path)
    suite_cases: list[dict] = []
    suite_sha = None
    if suite_file.exists():
        raw = suite_file.read_text(encoding="utf-8-sig")
        suite_sha = hashlib.sha256(raw.encode()).hexdigest()
        suite_cases = json.loads(raw).get("cases") or []
    policy = BuildPolicy(role=req.role, consent=True,
                         consent_by=req.consent_by, project_id=req.project_id,
                         before=req.before)
    try:
        manifest, records = build_dataset(
            name=req.name, episodes=episodes, events_index=events_index,
            suite_cases=suite_cases, suite_sha256=suite_sha,
            policy=policy, redactor=default_redactor())
    except DatasetBuildError as err:
        raise HTTPException(status_code=422, detail=str(err))
    data_path = _tuning_deps().datasets.register(manifest, records)
    return {"ok": True, "manifest": manifest.to_dict(), "path": str(data_path)}


class ModelCandidateRequest(BaseModel):
    name: str
    role: str
    dataset_name: str
    method: str = "sft"
    trainer_id: str
    base_model_id: str
    candidate_route: dict          # {provider, model[, adapter_ref]}
    backend: str = "deterministic"


@app.get("/api/models/candidates")
async def list_model_candidates(status: str | None = None) -> dict:
    deps = _tuning_deps()
    cands = deps.adapters.list(status)
    active = {r: deps.active.get(r) for r in ("coder", "planner", "tester",
                                              "verifier", "debugger")}
    return {"candidates": [c.to_dict() for c in cands],
            "active": {k: v for k, v in active.items() if v}}


@app.post("/api/models/candidates")
async def create_model_candidate(req: ModelCandidateRequest) -> dict:
    from sia.core.tuning.adapters import AdapterBuilder
    from sia.core.tuning.registries import AdapterCandidate

    deps = _tuning_deps()
    cand = AdapterCandidate(
        name=req.name, role=req.role, dataset_name=req.dataset_name,
        method=req.method, trainer_id=req.trainer_id,
        base_model_id=req.base_model_id, backend=req.backend,
        base_route={"provider": app.state.settings.role(req.role).provider,
                    "model": app.state.settings.role(req.role).model},
        candidate_route=dict(req.candidate_route))
    existing = deps.adapters.load(cand.name)
    if existing is not None:
        raise HTTPException(status_code=409, detail="candidate name exists")
    problems = AdapterBuilder(deps).precheck(cand)
    if problems:
        cand.status = "rejected"
        cand.build_manifest = {"problems": problems}
    deps.adapters.save(cand)
    return {"ok": True, "name": cand.name, "status": cand.status,
            "problems": problems}


@app.post("/api/models/candidates/{name}/build")
async def build_model_candidate(name: str) -> dict:
    from sia.core.tuning.adapters import AdapterBuilder, AdapterBuildError

    deps = _tuning_deps()
    cand = deps.adapters.load(name)
    if cand is None:
        raise HTTPException(status_code=404, detail="candidate not found")
    try:
        manifest = AdapterBuilder(deps).build(cand)
    except AdapterBuildError as err:
        cand.build_manifest = {"error": str(err)}
        deps.adapters.save(cand)
        raise HTTPException(status_code=422, detail=str(err))
    cand.artifact_ref = manifest.artifact_ref
    cand.build_manifest = manifest.to_dict()
    deps.adapters.save(cand)
    return {"ok": True, "build": manifest.to_dict()}


class ModelEvaluateRequest(BaseModel):
    suite_path: str = "evals/suites/frozen/python-micro.json"


@app.post("/api/models/candidates/{name}/evaluate")
async def evaluate_model_candidate(name: str, req: ModelEvaluateRequest) -> dict:
    """Champion/challenger on the frozen suite - identical prompts/tools/
    budgets; the only variable is the model route serving the role."""
    from pathlib import Path as _Path

    from sia.core.tuning.comparison import ModelTuningPipeline
    from sia.core.tuning.registries import ActivePolicyStore
    from sia.llm.client import LLMClient

    deps = _tuning_deps()
    cand = deps.adapters.load(name)
    if cand is None:
        raise HTTPException(status_code=404, detail="candidate not found")
    settings = app.state.settings
    pipe = ModelTuningPipeline(
        settings=settings, store=ActivePolicyStore(),
        work_root=_Path(settings.run_root) / f"tune-{cand.name}",
        llm_factory=lambda s: LLMClient(s))
    comparison = await pipe.compare(cand, _Path(req.suite_path))
    comparison["suite_path"] = req.suite_path
    cand.eval = comparison
    if cand.status == "candidate":
        cand.status = "review"
    deps.adapters.save(cand)
    return {"ok": True, "comparison": comparison}


class ModelPromoteRequest(BaseModel):
    approved_by: str


@app.post("/api/models/candidates/{name}/promote")
async def promote_model_candidate(name: str, req: ModelPromoteRequest) -> dict:
    """Deterministic gate + explicit approval + canary. Any failure leaves
    an evidence-backed NO-GO and the previous route untouched."""
    from pathlib import Path as _Path

    from sia.core.eval_suite import EvalCase
    from sia.core.tuning.comparison import ModelTuningPipeline
    from sia.llm.client import LLMClient

    deps = _tuning_deps()
    cand = deps.adapters.load(name)
    if cand is None:
        raise HTTPException(status_code=404, detail="candidate not found")
    if not cand.eval:
        raise HTTPException(status_code=409, detail="evaluate the candidate first")

    # Dataset floors for the gate: sha verification + decontamination record
    # pinned to the suite revision the champion/challenger comparison ran on.
    # Evidence against a DIFFERENT (stale) revision does not count - otherwise
    # split-leakage protection silently lapses across suite edits.
    ds = deps.datasets.load(cand.dataset_name)
    dataset_sha_ok = bool(ds and deps.datasets.verify(ds.name))
    eval_suite_sha = str(cand.eval.get("suite_sha256") or "")
    decontaminated = bool(
        ds
        and ds.decontaminate_against_suite_sha256
        and ds.decontaminate_against_suite_sha256 == eval_suite_sha
    )

    comparison = cand.eval
    # Lifespan-bound settings when served; on-demand load keeps direct
    # invocation paths (tests/scripts calling this function) working.
    settings = getattr(app.state, "settings", None)
    if settings is None:
        from sia.config import load_settings

        settings = load_settings()
    pipe = ModelTuningPipeline(
        settings=settings, store=deps.active,
        work_root=_Path(settings.run_root) / f"tune-{cand.name}",
        llm_factory=lambda s: LLMClient(s))
    gate_ok, reasons = pipe.gate(cand, comparison,
                                 dataset_sha_ok=dataset_sha_ok,
                                 decontaminated=decontaminated)
    if not gate_ok:
        cand.status = "rejected"
        cand.build_manifest["gate_reasons"] = reasons
        deps.adapters.save(cand)
        return {"promoted": False, "reasons": reasons}

    suite_file = _Path(comparison.get("suite_path",
                                      "evals/suites/frozen/python-micro.json"))
    regression = []
    if suite_file.exists():
        regression = [EvalCase.from_dict(c)
                      for c in json.loads(suite_file.read_text(
                          encoding="utf-8-sig")).get("cases", [])
                      if c.get("split") == "regression"]
    outcome = await pipe.promote_with_canary(
        role=cand.role, candidate_name=cand.name,
        tuned_route=cand.candidate_route,
        regression_cases=regression, suite_path=suite_file,
        approved_by=req.approved_by, baseline_route=cand.base_route)
    if outcome.get("promoted"):
        cand.status = "active"
        cand.approved_by = req.approved_by
    else:
        cand.status = "rolled_back" if outcome.get("rolled_back") else "rejected"
        cand.build_manifest["gate_reasons"] = outcome.get("reasons",
                                                          [outcome.get("error", "")])
    deps.adapters.save(cand)
    return {"promoted": outcome.get("promoted", False),
            "canary": outcome.get("canary"), "rolled_back":
                outcome.get("rolled_back", False),
            "reasons": outcome.get("reasons", [])}


@app.post("/api/models/candidates/{name}/rollback")
async def rollback_model_candidate(name: str) -> dict:
    deps = _tuning_deps()
    cand = deps.adapters.load(name)
    if cand is None:
        raise HTTPException(status_code=404, detail="candidate not found")
    rolled = deps.active.rollback(cand.role)
    if rolled is None:
        raise HTTPException(status_code=409, detail="no tuned route to roll back")
    cand.status = "rolled_back"
    deps.adapters.save(cand)
    return {"ok": True, "restored_fallback": rolled.get("fallback_route")}


@app.get("/api/models/active")
async def active_model_policies() -> dict:
    deps = _tuning_deps()
    return {
        "active": deps.active._read(),
        "registries": {
            "base_models": [b.to_dict() for b in deps.base_models.all()],
            "tokenizers": [t.to_dict() for t in deps.tokenizers.all()],
            "trainers": [t.to_dict() for t in deps.trainers.all()],
            "serving": [s.to_dict() for s in deps.serving.all()],
            "evaluations": [e.to_dict() for e in deps.evaluations.all()],
        },
    }


# -- Bounded continuous autonomy (Stage 9) -----------------------------------------------


def _autonomy():
    from sia.core.autonomy.programs import AutonomyGovernor, ProgramStore

    return AutonomyGovernor(ProgramStore())


@app.get("/api/autonomy/proposals")
async def list_autonomy_proposals() -> dict:
    """Mine §14 proposals from durable evidence (episodes/clusters, stale
    components, operational signals, approved org goals) - deterministic."""

    from sia.core.autonomy.proposals import dedupe_proposals, mine_proposals
    from sia.core.episodes import cluster_failures, load_episodes
    from sia.skills import SkillsLibrary

    lib = SkillsLibrary(app.state.settings.skills_dir)
    episodes = load_episodes(lib.root / "episodes")
    clusters = [c.__dict__ for c in
                cluster_failures(episodes, min_size=1)]
    proposals = mine_proposals(clusters=clusters)
    proposals = dedupe_proposals(proposals)
    return {"proposals": [p.to_dict() for p in proposals],
            "eligible": sum(1 for p in proposals if p.status == "eligible")}


class ProgramCreateRequest(BaseModel):
    proposal_id: str
    goal: str | None = None
    milestones: list[dict] = []       # [{id,title[,depends_on]}]
    budget_calls: int | None = None
    days_max: int = 5
    review_interval_days: int = 7
    policy_fingerprint: str = ""


@app.get("/api/autonomy/programs")
async def list_autonomy_programs(status: str | None = None) -> dict:
    gov = _autonomy()
    progs = gov.store.list_programs(status)
    return {"programs": [p.to_dict() for p in progs]}


@app.get("/api/autonomy/alerts")
async def list_autonomy_alerts() -> dict:
    alerts = []
    for prog in _autonomy().store.list_programs():
        alerts.extend(prog.alerts[-20:])
    alerts.sort(key=lambda a: a.get("ts", ""))
    return {"alerts": alerts[-50:]}


@app.post("/api/autonomy/programs")
async def create_autonomy_program(req: ProgramCreateRequest) -> dict:
    from sia.core.autonomy.programs import Milestone, ProgramError

    # The proposal must exist in the freshly-mined set (deterministic ids).
    mined = (await list_autonomy_proposals())["proposals"]
    data = next((p for p in mined if p["id"] == req.proposal_id), None)
    if data is None:
        raise HTTPException(status_code=404,
                            detail="proposal not found in the current mining "
                                   "window (re-list proposals)")
    from sia.core.autonomy.proposals import Proposal

    proposal = Proposal.from_dict(data)
    milestones = [Milestone(id=str(m["id"]), title=str(m.get("title", "")),
                            depends_on=list(m.get("depends_on", [])))
                  for m in req.milestones]
    try:
        prog = _autonomy().create_program(
            proposal, goal=req.goal,
            milestones=milestones or None,
            budget_calls=req.budget_calls, days_max=req.days_max,
            review_interval_days=req.review_interval_days,
            policy_fingerprint=req.policy_fingerprint)
    except ProgramError as err:
        raise HTTPException(status_code=422, detail=str(err))
    return {"ok": True, "program": prog.to_dict()}


def _get_prog(program_id: str):
    prog = _autonomy().store.load(program_id)
    if prog is None:
        raise HTTPException(status_code=404, detail="program not found")
    return prog


class CheckpointRequest(BaseModel):
    note: str = ""


@app.post("/api/autonomy/programs/{program_id}/checkpoint")
async def checkpoint_program(program_id: str, req: CheckpointRequest) -> dict:
    cp = _autonomy().checkpoint(_get_prog(program_id), req.note)
    return {"ok": True, "checkpoint": {"seq": cp.seq, "ts": cp.ts,
                                       "note": cp.note}}


@app.post("/api/autonomy/programs/{program_id}/pause")
async def pause_program(program_id: str) -> dict:
    return {"ok": True, "status": _autonomy().pause(_get_prog(program_id)).status}


@app.post("/api/autonomy/programs/{program_id}/resume")
async def resume_program(program_id: str) -> dict:
    from sia.core.autonomy.programs import ProgramError

    try:
        prog = _autonomy().resume(_get_prog(program_id))
    except ProgramError as err:
        raise HTTPException(status_code=409, detail=str(err))
    return {"ok": True, "status": prog.status}


@app.post("/api/autonomy/programs/{program_id}/cancel")
async def cancel_program(program_id: str) -> dict:
    return {"ok": True, "status": _autonomy().cancel(
        _get_prog(program_id), reason="operator cancel").status}


class ReviewRequest(BaseModel):
    reviewer: str
    decision: str                 # continue | cancel
    note: str = ""
    extend_days: int = 0


@app.post("/api/autonomy/programs/{program_id}/review")
async def review_program(program_id: str, req: ReviewRequest) -> dict:
    from sia.core.autonomy.programs import ProgramError

    try:
        prog = _autonomy().human_review(
            _get_prog(program_id), reviewer=req.reviewer,
            decision=req.decision, note=req.note,
            extend_days=req.extend_days)
    except ProgramError as err:
        raise HTTPException(status_code=422, detail=str(err))
    return {"ok": True, "status": prog.status}


class MilestoneRequest(BaseModel):
    cost_calls: int = 1
    result: dict = {}


@app.post("/api/autonomy/programs/{program_id}/milestones/{mid}/complete")
async def complete_milestone(program_id: str, mid: str,
                             req: MilestoneRequest) -> dict:
    from sia.core.autonomy.programs import BudgetExhausted, ProgramError

    gov = _autonomy()
    prog = _get_prog(program_id)
    try:
        gov.start_milestone(prog, mid, cost_calls=req.cost_calls)
        gov.complete_milestone(prog, mid, result=req.result)
    except BudgetExhausted as err:
        raise HTTPException(status_code=409, detail=str(err))
    except ProgramError as err:
        raise HTTPException(status_code=422, detail=str(err))
    return {"ok": True, "program": gov.store.load(program_id).to_dict()}


@app.post("/api/autonomy/programs/{program_id}/milestones/{mid}/fail")
async def fail_milestone(program_id: str, mid: str) -> dict:
    gov = _autonomy()
    updated = gov.fail_milestone(_get_prog(program_id), mid)
    return {"ok": True, "status": updated.status,
            "escalated": updated.status == "escalated"}


class RestoreCheckpointRequest(BaseModel):
    seq: int


@app.post("/api/autonomy/programs/{program_id}/restore")
async def restore_program_checkpoint(program_id: str,
                                     req: RestoreCheckpointRequest) -> dict:
    from sia.core.autonomy.programs import ProgramError

    try:
        prog = _autonomy().restore_checkpoint(_get_prog(program_id),
                                              req.seq)
    except ProgramError as err:
        raise HTTPException(status_code=422, detail=str(err))
    return {"ok": True, "status": prog.status}


class BudgetIncreaseRequest(BaseModel):
    add_calls: int
    authorized_by: str = ""


@app.post("/api/autonomy/programs/{program_id}/budget")
async def increase_program_budget(program_id: str,
                                  req: BudgetIncreaseRequest) -> dict:
    from sia.core.autonomy.programs import ProgramError

    try:
        prog = _autonomy().request_budget_increase(
            _get_prog(program_id), add_calls=req.add_calls,
            authorized_by=req.authorized_by or None)
    except ProgramError as err:
        raise HTTPException(status_code=422, detail=str(err))
    return {"ok": True, "budget": prog.budget.to_dict()}


# -- WebSocket ----------------------------------------------------------------

@app.websocket("/ws/{run_id}")
async def stream_run(websocket: WebSocket, run_id: str) -> None:
    # WP-01: browsers can't set custom headers on the WS handshake, so the
    # token travels as a query param. Checked BEFORE accept() so a bad/missing
    # token never gets a live connection when SIA_ACCESS_TOKEN is set.
    if not verify_token(websocket.query_params.get("token")):
        await websocket.close(code=1008)
        return
    await websocket.accept()
    settings = app.state.settings
    broker: EventBroker = app.state.broker
    queue = broker.subscribe(run_id)
    last_seq = 0

    def _serialize(event: dict) -> str:
        return json.dumps(event, ensure_ascii=False, default=str)

    try:
        # Replay history first; subscribe happened before the read so nothing is lost.
        for event in EventLog(settings.run_root / run_id / "events.jsonl").read_all():
            last_seq = max(last_seq, int(event.get("seq", 0)))
            await websocket.send_text(_serialize(event))
            if event.get("type") == "run.finished":
                return
        while True:
            try:
                event = await asyncio.wait_for(queue.get(), timeout=30)
            except TimeoutError:
                await websocket.send_text(json.dumps({"type": "ping"}))
                continue
            if int(event.get("seq", 0)) <= last_seq:
                continue
            await websocket.send_text(_serialize(event))
            if event.get("type") == "run.finished":
                return
    except WebSocketDisconnect:
        pass
    finally:
        broker.unsubscribe(run_id, queue)


# -- Static UI (built web/dist), mounted last so API routes win -----------------

_dist = Path(__file__).resolve().parents[1] / "web" / "dist"
if _dist.is_dir():
    app.mount("/", StaticFiles(directory=_dist, html=True), name="web")


if __name__ == "__main__":
    import uvicorn

    uvicorn.run("server.main:app", host="127.0.0.1", port=8000)
