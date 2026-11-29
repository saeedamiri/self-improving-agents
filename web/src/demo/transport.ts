// Demo transport (docs/DEMO_TOUR_PLAN.md Â§1): swaps underneath api() and
// openRunSocket() when ?demo=1. The dashboard keeps running its REAL code
// paths - this module just plays a deterministic story through them.

import type { AgentEvent, Metrics, RunInfo } from '../types'

import {
  AUTONOMY_STORY,
  COUNTDOWN_TIMELINE,
  DEMO_GOAL,
  GREET_FINALE,
  GREET_REJECT,
  GREET_TIMELINE,
  MODELS_STORY,
  ORG_STORY,
  SKILLS_STORY,
} from './story'

interface DemoRun {
  info: RunInfo
  events: AgentEvent[]
  seq: number
  /** pending scheduled timeouts so pause/speed can cancel cleanly */
  timers: number[]
  listeners: Set<(e: AgentEvent) => void>
}

// Governance-console stories are MUTATED by tour interactions (approvals,
// promotions...). They start from fresh clones and can be reset so any tour
// can be replayed from its beginning (verifier feedback 2026-08-25).
function freshStories() {
  return {
    skills: structuredClone(SKILLS_STORY),
    models: structuredClone(MODELS_STORY),
    autonomy: structuredClone(AUTONOMY_STORY),
    org: structuredClone(ORG_STORY),
  }
}

let S = freshStories()

export function resetDemoWorld(): void {
  S = freshStories()
  for (const run of world.runs.values()) {
    run.timers.forEach((t) => clearTimeout(t))
  }
  world.runs.clear()
  world.createdCounter = 0
}

const world = {
  runs: new Map<string, DemoRun>(),
  speed: 1 as number,
  createdCounter: 0,
}

function nowIso(): string {
  return new Date().toISOString()
}

function emit(run: DemoRun, event: Omit<AgentEvent, 'seq' | 'ts'>): void {
  run.seq += 1
  const full = { ...event, seq: run.seq, ts: nowIso() } as AgentEvent
  run.events.push(full)
  run.info.updated_at = full.ts
  if (event.type === 'approval.requested') run.info.status = 'awaiting_approval'
  if (event.type === 'run.finished') {
    run.info.status = (event.status as RunInfo['status']) ?? 'completed'
    run.timers.forEach((t) => clearTimeout(t))
    run.timers = []
  }
  for (const cb of run.listeners) cb(full)
}

function schedule(run: DemoRun, beats: { gap: number; event: Omit<AgentEvent, 'seq' | 'ts'> }[]): void {
  let acc = 0
  for (const beat of beats) {
    acc += beat.gap / world.speed
    const at = acc
    const id = window.setTimeout(() => emit(run, beat.event), at)
    run.timers.push(id)
  }
}

export function setDemoSpeed(x: number): void {
  world.speed = x
}

// -- route handling -----------------------------------------------------------------

type Json = Record<string, unknown>

async function handle(method: string, path: string, body: Json | undefined): Promise<unknown> {
  // POST /api/runs  -> start a story run (greet or countdown by goal text)
  if (method === 'POST' && path === '/api/runs') {
    world.createdCounter += 1
    const goal = String(body?.goal ?? DEMO_GOAL)
    const kind = /countdown/i.test(goal) ? 'countdown' : 'greet'
    const id = `demo-${kind}-${world.createdCounter}`
    const created = nowIso()
    const run: DemoRun = {
      info: { id, goal, status: 'running', created_at: created, updated_at: created },
      events: [],
      seq: 0,
      timers: [],
      listeners: new Set(),
    }
    world.runs.set(id, run)
    schedule(run, kind === 'countdown' ? COUNTDOWN_TIMELINE : GREET_TIMELINE)
    return { run_id: id }
  }

  const runMatch = path.match(/^\/api\/runs\/([^/]+)(\/.*)?$/)
  if (runMatch) {
    const [, id, restRaw] = runMatch
    const rest = restRaw ?? ''
    const run = world.runs.get(id)
    if (!run) throw new Error(`GET ${path} failed: unknown demo run`)

    if (rest === '' && method === 'GET') {
      return { ...run.info, events: run.events }
    }
    if (rest === '/files' && method === 'GET') {
      const hasFile = run.events.some((e) => e.type === 'approval.requested' || e.type === 'subtask.completed')
      const file = id.startsWith('demo-countdown') ? 'countdown.py' : 'greet.py'
      return { files: hasFile ? [file] : [] }
    }
    if (rest === '/decision' && method === 'POST') {
      const action = String(body?.action ?? '')
      if (action === 'approve') schedule(run, GREET_FINALE)
      else if (action === 'reject') schedule(run, GREET_REJECT)
      else {
        // request-changes: loop back to work briefly, then re-gate
        schedule(run, [
          { gap: 0, event: { type: 'approval.received', action: 'improve', round: 0, feedback: String(body?.feedback ?? '') } },
          { gap: 400, event: { type: 'improvement.started', round: 1, feedback: String(body?.feedback ?? '') } },
          { gap: 600, event: { type: 'agent.action', agent: 'coder', step: 4, thought: 'apply requested change', tool: { name: 'write_file', args: { path: 'greet.py', content: 'def greet(name):\n    return f"Hello, {name}!"\n' } } } },
          { gap: 400, event: { type: 'tool.result', tool: 'write_file', ok: true, exit_code: 0 } },
          { gap: 350, event: { type: 'agent.action', agent: 'coder', step: 5, thought: 'updated per feedback', done: true, summary: 'changed' } },
          { gap: 450, event: { type: 'test.started', subtask_id: 's1', iteration: 2 } },
          { gap: 500, event: { type: 'test.completed', subtask_id: 's1', iteration: 2, passed: true, summary: 'still passing' } },
          { gap: 380, event: { type: 'verification.completed', subtask_id: 's1', passed: true, failures: [] } },
          { gap: 300, event: { type: 'approval.requested', round: 1, files: ['greet.py'], max_rounds: 2 } },
        ])
        run.info.status = 'running'
      }
      return { ok: true }
    }
    if (rest === '/pause' || rest === '/resume' || rest === '/cancel') {
      return { ok: true }
    }
    throw new Error(`${method} ${path} not staged in demo story`)
  }

  if (path === '/api/runs' && method === 'GET') {
    return [...world.runs.values()].map((r) => r.info)
  }

  if (path === '/api/metrics' && method === 'GET') {
    const by_status: Record<string, number> = {}
    for (const r of world.runs.values()) by_status[r.info.status] = (by_status[r.info.status] ?? 0) + 1
    const metrics: Metrics = {
      total_runs: world.runs.size,
      by_status,
      avg_duration_seconds: 42,
      fix_proposals_total: Math.max(0, world.runs.size - 1),
    }
    return metrics
  }

  // -- governance consoles (story data + light mutations) -----------------

  if (path === '/api/skills' && method === 'GET') return { skills: S.skills.skills }
  if (path.startsWith('/api/skills/proposals') && method === 'GET') return { proposals: S.skills.proposals.filter((p) => p.status === 'pending') }
  const propDecision = path.match(/^\/api\/skills\/proposals\/([^/]+)\/decision$/)
  if (propDecision && method === 'POST') {
    const prop = S.skills.proposals.find((p) => p.id === propDecision[1])
    if (prop) {
      prop.status = String((body as { action?: string })?.action ?? 'approved')
      for (const s of prop.skills) {
        S.skills.candidates.push({
          id: `cand-demo-${s.name}`, name: s.name, role: s.role,
          status: 'candidate', source_episodes: ['ep-demo-countdown'],
          harmful_patterns: [], eval: null,
        })
      }
    }
    return { ok: true }
  }
  if (path === '/api/improvement/candidates' && method === 'GET') return { candidates: S.skills.candidates }
  const candAct = path.match(/^\/api\/improvement\/candidates\/([^/]+)\/(evaluate|promote)$/)
  if (candAct && method === 'POST') {
    const cand = S.skills.candidates.find((c) => c.id === candAct[1]) as Record<string, unknown> | undefined
    if (cand && candAct[2] === 'evaluate') {
      cand.eval = {
        suite_sha256: 'sha256:demo',
        champion: { splits: { held_out: { cases: 2, passed: 1, uncertain: 0, avg_steps: 2 }, irrelevant: { cases: 1, passed: 1, uncertain: 0, avg_steps: 2 } } },
        challenger: { splits: { held_out: { cases: 2, passed: 2, uncertain: 0, avg_steps: 2 }, irrelevant: { cases: 1, passed: 1, uncertain: 0, avg_steps: 2 } } },
      }
      cand.status = 'review'
    } else if (cand) {
      cand.status = 'active'
    }
    return { ok: true, promoted: candAct?.[2] === 'promote' }
  }

  if (path === '/api/models/datasets' && method === 'GET') return { datasets: S.models.datasets }
  if (path === '/api/models/candidates' && method === 'GET') return { candidates: S.models.candidates, active: S.models.active }
  if (path === '/api/models/active' && method === 'GET') return { active: S.models.active, registries: {} }
  const modelAct = path.match(/^\/api\/models\/candidates\/([^/]+)\/(build|evaluate|promote|rollback)$/)
  if (modelAct && method === 'POST') {
    const cand = S.models.candidates.find((c) => c.name === modelAct[1])
    if (cand) {
      if (modelAct[2] === 'promote') {
        cand.status = 'active'
        ;(cand as { approved_by?: string }).approved_by = String((body as { approved_by?: string })?.approved_by ?? 'owner')
        S.models.active = {
          coder: { active_route: cand.candidate_route, fallback_route: cand.base_route, candidate_name: cand.name, applied_at: nowIso() },
        }
        return { promoted: true, canary: 'passed' }
      }
      if (modelAct[2] === 'rollback') {
        S.models.active = {}
        cand.status = 'rolled_back'
        return { ok: true }
      }
    }
    return { ok: true }
  }

  if (path === '/api/autonomy/proposals' && method === 'GET') return { proposals: S.autonomy.proposals, eligible: S.autonomy.proposals.filter((p) => p.status === 'eligible').length }
  if (path === '/api/autonomy/programs' && method === 'GET') return { programs: S.autonomy.programs }
  if (path === '/api/autonomy/alerts' && method === 'GET') return { alerts: S.autonomy.programs.flatMap((p) => p.alerts) }
  const autAct = path.match(/^\/api\/autonomy\/programs\/([^/]+)\/(review|checkpoint|resume|pause|cancel)$/)
  if (autAct && method === 'POST') {
    const prog = S.autonomy.programs.find((p) => p.id === autAct[1])
    if (prog && autAct[2] === 'review' && (body as { decision?: string })?.decision === 'continue') {
      prog.status = 'active'
      prog.last_review_at = nowIso()
    }
    return { ok: true, status: prog?.status }
  }

  if (path === '/api/organizations' && method === 'GET') return { organizations: S.org.list }
  const orgSpec = path.match(/^\/api\/organizations\/([^/]+)$/)
  if (orgSpec && method === 'GET') {
    const name = decodeURIComponent(orgSpec[1])
    const item = S.org.list.find((o) => o.name === name)
    return { spec: S.org.specs[name] ?? {}, ...item }
  }
  const orgApprove = path.match(/^\/api\/organizations\/([^/]+)\/approve$/)
  if (orgApprove && method === 'POST') {
    const item = S.org.list.find((o) => o.name === decodeURIComponent(orgApprove[1]))
    if (item) item.approved = true
    return { ok: true }
  }
  const support = path.match(/^\/api\/support\/([^/]+)(\/.*)?$/)
  if (support) {
    const rest = support[2] ?? ''
    if (rest === '/tickets' && method === 'GET') return { tickets: S.org.tickets }
    if (rest === '/approvals' && method === 'GET') return { approvals: S.org.approvals }
    const appr = rest.match(/^\/approvals\/([^/]+)$/)
    if (appr && method === 'POST') {
      const approved = (body as { approved?: boolean })?.approved !== false
      const a = S.org.approvals.find((x) => x.id === appr[1])
      if (a && approved) {
        S.org.approvals = S.org.approvals.filter((x) => x.id !== a.id)
        const t = S.org.tickets.find((x) => x.id === a.ticket_id)
        if (t) {
          t.state = 'resolved'
          t.outcome = 'resolved'
          t.refunds = [{ order_id: String((a.data as { order_id?: string })?.order_id ?? 'o1'), amount: (a.data as { amount?: number })?.amount ?? 89.99, approved_by: 'ops-manager' }]
        }
        S.org.ledger.push({
          entry_id: `led-${S.org.ledger.length + 1}`, status: 'succeeded',
          kind: 'connector.post_refund', idempotency_key: `m-${a.id}`,
          actor: 'support-agent', ts: nowIso(), subject: `ticket/${a.ticket_id}`,
          approval_action_id: 'act-demo-1',
        })
      }
      return { ok: true }
    }
    if (rest === '/runs' && method === 'POST') return { run_id: 'demo-support-1', tickets: S.org.tickets.length }
    if (rest === '/report' && method === 'GET') {
      const outcomes: Record<string, number> = {}
      for (const t of S.org.tickets) if (t.outcome) outcomes[t.outcome] = (outcomes[t.outcome] ?? 0) + 1
      return { done: true, report: { total_tickets: S.org.tickets.length, outcomes, sensitive_tickets: S.org.tickets.filter((t) => t.sensitive_reason).map((t) => t.id) }, failures: {} }
    }
  }
  const conn = path.match(/^\/api\/connectors\/([^/]+)$/)
  if (conn && method === 'GET') return S.org.connector
  if (path.startsWith('/api/actions') && method === 'GET') return { actions: S.org.ledger }
  if (path.startsWith('/api/support/') && path.endsWith('/actions') && method === 'GET') return { requests: S.org.external_actions }

  if (path === '/api/teams') return { teams: [] }
  if (path === '/api/workflows') return { workflows: [] }

  throw new Error(`${method} ${path} not staged in demo story`)
}

export async function demoApi<T>(path: string, init?: RequestInit): Promise<T> {
  const method = (init?.method ?? 'GET').toUpperCase()
  let body: Json | undefined
  if (init?.body) {
    try {
      body = JSON.parse(String(init.body)) as Json
    } catch {
      body = undefined
    }
  }
  await sleep(120 / world.speed)   // simulate network latency
  return (await handle(method, path.split('?')[0], body)) as T
}

function sleep(ms: number): Promise<void> {
  return new Promise((r) => setTimeout(r, ms))
}

// -- fake websocket -------------------------------------------------------------------

export interface DemoSocket {
  onmessage: ((msg: { data: string }) => void) | null
  onclose: (() => void) | null
  close(): void
}

/** Registers a live listener for the story run; returns a WebSocket stand-in.
 *  Events already emitted are replayed immediately (the caller dedupes by seq). */
export function demoSocket(
  runId: string,
  onEvent: (e: AgentEvent) => void,
  onClose?: () => void,
): DemoSocket {
  const run = world.runs.get(runId)
  if (!run) {
    // Unknown id: behave like an immediately-closing socket.
    const dead: DemoSocket = { onmessage: null, onclose: onClose ?? null, close() {} }
    window.setTimeout(() => dead.onclose?.(), 50)
    return dead
  }
  const deliver = (e: AgentEvent) => onEvent(e)
  const socket: DemoSocket = {
    onmessage: null,
    onclose: null,
    close() {
      run.listeners.delete(deliver)
      window.setTimeout(() => socket.onclose?.(), 30)
    },
  }
  run.listeners.add(deliver)
  for (const e of [...run.events]) deliver(e)
  return socket
}

