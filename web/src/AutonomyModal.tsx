import { useCallback, useEffect, useState } from 'react'
import { api } from './api'

// Stage 9 governance views: bounded continuous autonomy - mined proposals,
// long-running programs with budgets/checkpoints/reviews, alerts and
// rollback (PHASE_2_PLAN.md §14 + §15.2).

interface MilestoneView {
  id: string
  title: string
  status: string
  depends_on: string[]
  attempts: number
  consecutive_failures: number
}

interface ProgramView {
  id: string
  goal: string
  kind: string
  proposal_id: string
  risk: string
  scope: string[]
  status: string
  milestones: MilestoneView[]
  budget: { llm_calls_max: number; llm_calls_used: number; days_max: number; days_used: number }
  checkpoints: { seq: number; ts: string; note: string; state_sha256: string }[]
  alerts: { seq: number; kind: string; severity: string; message: string; ts: string }[]
  created_at: string
  last_review_at: string
  review_interval_days: number
}

interface ProposalView {
  id: string
  kind: string
  source: string
  title: string
  detail: string
  risk: string
  expected_value: number
  confidence: number
  cost_estimate_calls: number
  scope: string[]
  status: string
  reasons: string[]
}

function statusBadge(status: string): string {
  switch (status) {
    case 'active':
      return 'border-emerald-600 text-emerald-400'
    case 'completed':
      return 'border-sky-600 text-sky-300'
    case 'paused':
    case 'awaiting_review':
      return 'border-amber-600 text-amber-400'
    case 'escalated':
      return 'border-orange-600 text-orange-400'
    default:
      return 'border-red-700 text-red-400'
  }
}

function ProgramCard({ p, onChanged }: { p: ProgramView; onChanged: () => void }) {
  const [busy, setBusy] = useState(false)
  const [note, setNote] = useState('')
  const [reviewer, setReviewer] = useState('')

  const act = async (action: string, body: Record<string, unknown> = {}) => {
    setBusy(true)
    setNote('')
    try {
      const r = await api<Record<string, unknown>>(
        `/api/autonomy/programs/${encodeURIComponent(p.id)}/${action}`,
        { method: 'POST', body: JSON.stringify(body) })
      setNote(`${action} ok${r.status ? ` — ${String(r.status)}` : ''}`)
      onChanged()
    } catch (e) {
      setNote(String(e))
    } finally {
      setBusy(false)
    }
  }

  const review = async (decision: 'continue' | 'cancel') => {
    if (!reviewer.trim()) { setNote('review requires a named reviewer'); return }
    await act('review', { reviewer: reviewer.trim(), decision })
  }

  return (
    <div className="rounded-lg border border-slate-800 bg-slate-900/60 p-3">
      <div className="flex items-center gap-2 mb-1 flex-wrap">
        <span className="text-sm text-slate-200 font-mono">{p.id}</span>
        <span className={`text-[10px] rounded px-1 border ${statusBadge(p.status)}`}>{p.status}</span>
        <span className="text-[10px] rounded px-1 border border-slate-700 text-slate-500">{p.kind}</span>
        <span className="text-[10px] rounded px-1 border border-slate-700 text-slate-500">risk: {p.risk}</span>
        <div className="ml-auto flex gap-1 items-center flex-wrap">
          {(p.status === 'paused') && (
            <button disabled={busy} onClick={() => void act('resume')}
              className="rounded border border-emerald-700 px-2 py-0.5 text-[10px] text-emerald-300 hover:bg-emerald-950">Resume</button>
          )}
          {(p.status === 'active' || p.status === 'paused' || p.status === 'awaiting_review' || p.status === 'escalated') && (
            <>
              <input value={reviewer} onChange={(e) => setReviewer(e.target.value)} placeholder="reviewer"
                data-tour="autonomy-reviewer"
                className="w-24 rounded bg-slate-950 border border-slate-700 px-1.5 py-0.5 text-[10px]" />
              <button disabled={busy} onClick={() => void review('continue')}
                data-tour="autonomy-review-btn"
                className="rounded border border-violet-600 px-2 py-0.5 text-[10px] text-violet-300 hover:bg-violet-950">Review: continue</button>
              <button disabled={busy} onClick={() => void review('cancel')}
                className="rounded border border-red-700 px-2 py-0.5 text-[10px] text-red-300 hover:bg-red-950">Review: cancel</button>
            </>
          )}
          {(p.status === 'active') && (
            <>
              <button disabled={busy} onClick={() => void act('checkpoint', { note: 'operator checkpoint' })}
                className="rounded border border-sky-600 px-2 py-0.5 text-[10px] text-sky-300 hover:bg-sky-950">Checkpoint</button>
              <button disabled={busy} onClick={() => void act('pause')}
                className="rounded border border-amber-600 px-2 py-0.5 text-[10px] text-amber-300 hover:bg-amber-950">Pause</button>
            </>
          )}
          {(p.status !== 'completed' && p.status !== 'cancelled') && (
            <button disabled={busy} onClick={() => void act('cancel')}
              className="rounded border border-red-800 px-2 py-0.5 text-[10px] text-red-400 hover:bg-red-950">Cancel</button>
          )}
        </div>
      </div>
      <p className="text-[11px] text-slate-300">{p.goal}</p>
      <p className="text-[10px] text-slate-600 font-mono">
        budget {p.budget.llm_calls_used}/{p.budget.llm_calls_max} calls · day {p.budget.days_used}/{p.budget.days_max} ·
        {' '}review every {p.review_interval_days}d · scope {p.scope.join(', ') || '—'}
      </p>
      <div className="mt-1 flex gap-1 flex-wrap items-center">
        {p.milestones.map((m) => (
          <span key={m.id} title={`${m.title}${m.depends_on.length ? ` (after ${m.depends_on.join(', ')})` : ''}`}
            className={`rounded px-1 border text-[9px] font-mono ${
              m.status === 'done' ? 'border-emerald-700 text-emerald-400'
                : m.status === 'blocked' ? 'border-red-700 text-red-400'
                  : m.status === 'active' ? 'border-sky-600 text-sky-300'
                    : 'border-slate-700 text-slate-500'}`}>
            {m.id} {m.status}{m.consecutive_failures > 0 ? ` (!${m.consecutive_failures})` : ''}
          </span>
        ))}
        {p.checkpoints.length > 1 && (
          <span className="text-[9px] text-slate-600 font-mono ml-1">
            checkpoints: {p.checkpoints.map((c) => `#${c.seq}`).join(' ')}
          </span>
        )}
      </div>
      {p.alerts.slice(-3).map((a) => (
        <p key={a.seq} className={`mt-1 text-[10px] ${a.severity === 'critical' ? 'text-red-400' : a.severity === 'warn' ? 'text-amber-400' : 'text-slate-500'}`}>
          [{a.kind}] {a.message}
        </p>
      ))}
      {note && <p className="mt-1 text-[10px] text-lime-300">{note}</p>}
    </div>
  )
}

export default function AutonomyModal({ onClose }: { onClose: () => void }) {
  const [programs, setPrograms] = useState<ProgramView[]>([])
  const [proposals, setProposals] = useState<ProposalView[]>([])
  const [starting, setStarting] = useState('')
  const [startNote, setStartNote] = useState('')

  const refresh = useCallback(() => {
    void api<{ programs: ProgramView[] }>('/api/autonomy/programs')
      .then((r) => setPrograms(r.programs))
      .catch(() => {})
    void api<{ proposals: ProposalView[] }>('/api/autonomy/proposals')
      .then((r) => setProposals(r.proposals))
      .catch(() => {})
  }, [])

  useEffect(() => { refresh() }, [refresh])

  const startProgram = async (proposalId: string) => {
    setStarting(proposalId)
    setStartNote('')
    try {
      await api('/api/autonomy/programs', {
        method: 'POST',
        body: JSON.stringify({
          proposal_id: proposalId,
          milestones: [
            { id: 'research', title: 'research the failure cluster' },
            { id: 'implement', title: 'implement the improvement', depends_on: ['research'] },
            { id: 'evaluate', title: 'evaluate on held-out evidence', depends_on: ['implement'] },
          ],
        }),
      })
      setStartNote(`program started from ${proposalId}`)
      refresh()
    } catch (e) {
      setStartNote(String(e))
    } finally {
      setStarting('')
    }
  }

  return (
    <div className="fixed inset-0 bg-black/70 flex items-center justify-center z-50" onClick={onClose}>
      <div
        className="w-[80%] max-w-4xl max-h-[85vh] rounded-lg border border-slate-700 bg-slate-950 flex flex-col"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="flex items-center justify-between px-4 h-10 border-b border-slate-800 shrink-0">
          <span className="font-semibold text-sm">Bounded autonomy programs</span>
          <button onClick={onClose} className="text-slate-500 hover:text-slate-300 text-sm">close</button>
        </div>

        <div className="flex-1 overflow-y-auto p-4 space-y-4">
          <section>
            <h3 className="text-xs uppercase tracking-wide text-emerald-400 mb-2">
              Programs — budgets, checkpoints, periodic human review, escalation
            </h3>
            {programs.length === 0 ? (
              <p className="text-xs text-slate-600">
                No long-running program is active. Start one from an eligible proposal below.
              </p>
            ) : (
              <div className="space-y-2">
                {programs.map((p, i) => (
                  <div key={p.id} data-tour={i === 0 ? 'autonomy-program-1' : undefined}>
                    <ProgramCard p={p} onChanged={refresh} />
                  </div>
                ))}
              </div>
            )}
          </section>

          <section>
            <h3 className="text-xs uppercase tracking-wide text-violet-400 mb-2">
              Proposals — mined deterministically from failure clusters / stale components /
              operational signals / org goals. Only LOW-risk, in-scope proposals may auto-start.
            </h3>
            {proposals.length === 0 ? (
              <p className="text-xs text-slate-600">No proposals yet - mine episodes first.</p>
            ) : (
              <div className="space-y-1">
                {proposals.map((p) => (
                  <div key={p.id} className="rounded border border-slate-800 bg-slate-900/40 px-3 py-2">
                    <div className="flex items-center gap-2 flex-wrap">
                      <span className="text-[11px] text-slate-200">{p.title}</span>
                      <span className={`text-[9px] rounded px-1 border ${
                        p.status === 'eligible' ? 'border-emerald-700 text-emerald-400'
                          : p.status === 'duplicate' ? 'border-slate-700 text-slate-500'
                            : 'border-amber-600 text-amber-400'}`}>{p.status}</span>
                      <span className="ml-auto">
                        {p.status === 'eligible' && (
                          <button disabled={starting === p.id} onClick={() => void startProgram(p.id)}
                            className="rounded border border-sky-600 px-2 py-0.5 text-[10px] text-sky-300 hover:bg-sky-950">
                            Start program
                          </button>
                        )}
                      </span>
                    </div>
                    <p className="text-[9px] text-slate-600 font-mono mt-0.5">
                      {p.source} · value {p.expected_value} × conf {p.confidence.toFixed(2)} · ~{p.cost_estimate_calls} calls ·
                      scope {p.scope.join(', ') || '—'}
                      {p.reasons.length > 0 && <> · {p.reasons.join('; ')}</>}
                    </p>
                  </div>
                ))}
              </div>
            )}
            {startNote && <p className="mt-1 text-[10px] text-lime-300">{startNote}</p>}
          </section>

          <section>
            <h3 className="text-xs uppercase tracking-wide text-slate-500 mb-1">How this works</h3>
            <p className="text-[11px] text-slate-500 leading-relaxed">
              Proposals are mined by deterministic code from durable run evidence - never model judgment.
              Programs run multi-day work under hard call/day budgets with checkpoints that restore byte-exact,
              periodic human reviews that pause when overdue, repeated-failure escalation, immutable hash-chained
              lineage, and monitors for drift/quality/safety/cost/intervention/policy staleness. Scope expansion,
              budget increases, evaluator changes, deployment and global promotion always need a named human.
            </p>
          </section>
        </div>
      </div>
    </div>
  )
}
