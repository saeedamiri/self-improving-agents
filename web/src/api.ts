import type { AgentEvent, RunInfo, SubtaskView } from './types'

// Demo mode (?demo=1): the scripted story world serves the SAME functions,
// so the real dashboard plays itself (docs/DEMO_TOUR_PLAN.md).
export function isDemoMode(): boolean {
  return typeof window !== 'undefined' && new URLSearchParams(window.location.search).has('demo')
}

// WP-01: door-lock token support, not a login system. A `?token=` on the
// initial URL is stored so the dashboard keeps working once an operator sets
// SIA_ACCESS_TOKEN server-side - visit the URL once with the token, it
// persists from then on. No token configured server-side means this is
// simply never sent and every request behaves exactly as before.
const TOKEN_STORAGE_KEY = 'sia_access_token'

function getAccessToken(): string | null {
  if (typeof window === 'undefined') return null
  const fromUrl = new URLSearchParams(window.location.search).get('token')
  if (fromUrl) {
    window.localStorage.setItem(TOKEN_STORAGE_KEY, fromUrl)
    return fromUrl
  }
  return window.localStorage.getItem(TOKEN_STORAGE_KEY)
}

type DemoTransport = typeof import('./demo/transport')
let demoTransport: Promise<DemoTransport> | null = null
function demo(): Promise<DemoTransport> {
  demoTransport ??= import('./demo/transport')
  return demoTransport
}

export async function api<T>(path: string, init?: RequestInit): Promise<T> {
  if (isDemoMode()) {
    const t = await demo()
    return t.demoApi<T>(path, init)
  }
  const token = getAccessToken()
  const res = await fetch(path, {
    headers: {
      'Content-Type': 'application/json',
      ...(token ? { Authorization: `Bearer ${token}` } : {}),
    },
    ...init,
  })
  if (!res.ok) {
    let detail = `HTTP ${res.status}`
    try {
      const body = (await res.json()) as { detail?: string }
      if (body?.detail) detail = body.detail
    } catch {
      /* keep status-code fallback */
    }
    throw new Error(`${init?.method ?? 'GET'} ${path} failed: ${detail}`)
  }
  return res.json() as Promise<T>
}

export function extractPlan(events: AgentEvent[]) {
  for (let i = events.length - 1; i >= 0; i--) {
    if (events[i].type === 'plan.created') return events[i].graph as { subtasks: Array<Record<string, unknown>> } | undefined
  }
  return undefined
}

export function buildSubtaskViews(events: AgentEvent[]): SubtaskView[] {
  const plan = extractPlan(events)
  if (!plan) return []
  const byId = new Map<string, SubtaskView & { iterations: number }>()
  for (const raw of plan.subtasks) {
    const s = raw as { id: string; title: string; acceptance_criteria?: string[] }
    byId.set(s.id, { id: s.id, title: s.title, criteria: s.acceptance_criteria ?? [], status: 'pending', iterations: 0 })
  }
  for (const e of events) {
    const sid = e.subtask_id as string | undefined
    if (!sid || !byId.has(sid)) continue
    const view = byId.get(sid)!
    if (e.type === 'subtask.started') view.status = 'running'
    if (e.type === 'test.started') view.iterations = Math.max(view.iterations, Number(e.iteration ?? view.iterations))
    if (e.type === 'test.completed' && !e.passed) view.status = 'fixing'
    if (e.type === 'subtask.completed') {
      view.status = 'done'
      view.summary = String(e.summary ?? '')
    }
  }
  return [...byId.values()]
}

export async function openRunSocket(
  runId: string,
  onEvent: (e: AgentEvent) => void,
  onClose?: () => void,
): Promise<WebSocket> {
  if (isDemoMode()) {
    const t = await demo()
    return t.demoSocket(runId, onEvent, onClose) as unknown as WebSocket
  }
  const proto = location.protocol === 'https:' ? 'wss' : 'ws'
  const token = getAccessToken()
  const tokenQuery = token ? `?token=${encodeURIComponent(token)}` : ''
  const ws = new WebSocket(`${proto}://${location.host}/ws/${runId}${tokenQuery}`)
  ws.onmessage = (msg) => {
    try {
      const event = JSON.parse(msg.data) as AgentEvent
      if (event.type === 'ping') return
      onEvent(event)
    } catch {
      /* ignore malformed frames */
    }
  }
  ws.onclose = () => onClose?.()
  return ws
}

export type { RunInfo }
