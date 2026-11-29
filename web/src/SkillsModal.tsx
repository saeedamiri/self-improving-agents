import { useCallback, useEffect, useState } from 'react'
import { api } from './api'
import type { SkillEntry, SkillProposal } from './types'

// Stage 7 governance views: candidate lineage, evaluation comparison,
// promotion, alerts, rollback (PHASE_2_PLAN.md §15.2).

interface CandidateView {
  id: string
  name: string
  role: string
  status: string
  source_episodes: string[]
  harmful_patterns?: string[]
  rejection_reasons?: string[]
  eval?: {
    suite_sha256?: string
    champion?: { splits?: Record<string, { cases: number; passed: number; uncertain: number; avg_steps: number }> }
    challenger?: { splits?: Record<string, { cases: number; passed: number; uncertain: number; avg_steps: number }> }
  } | null
}

function SplitBadges({ arm, splits }: { arm: string; splits?: Record<string, { cases: number; passed: number; uncertain: number }> }) {
  if (!splits) return <span className="text-[10px] text-slate-600">no data</span>
  return (
    <span className="inline-flex gap-1 flex-wrap">
      <span className="text-[9px] uppercase text-slate-500 mr-1">{arm}:</span>
      {Object.entries(splits).map(([split, v]) => (
        <span key={split}
          className={`rounded px-1 border text-[9px] font-mono ${
            v.uncertain > 0 ? 'border-orange-600 text-orange-400'
              : v.passed === v.cases ? 'border-emerald-700 text-emerald-400'
                : 'border-slate-700 text-slate-400'}`}>
          {split} {v.passed}/{v.cases}{v.uncertain > 0 ? ` (?${v.uncertain})` : ''}
        </span>
      ))}
    </span>
  )
}

function CandidateCard({ c, onChanged }: { c: CandidateView; onChanged: () => void }) {
  const [busy, setBusy] = useState(false)
  const [note, setNote] = useState('')

  const act = async (action: 'evaluate' | 'promote') => {
    setBusy(true); setNote('')
    try {
      const r = await api<Record<string, unknown>>(`/api/improvement/candidates/${c.id}/${action}`, {
        method: 'POST', body: JSON.stringify({}),
      })
      if (action === 'promote') {
        if (r.promoted) setNote(`PROMOTED — canary: ${String(r.canary)}`)
        else setNote(`REJECTED: ${JSON.stringify(r.reasons ?? r)}`)
      } else {
        setNote('evaluation complete - review splits below')
      }
      onChanged()
    } catch (e) {
      setNote(String(e))
    } finally {
      setBusy(false)
    }
  }

  const rollback = async () => {
    setBusy(true)
    try {
      await api(`/api/improvement/skills/${encodeURIComponent(c.name)}/rollback?role=${encodeURIComponent(c.role)}`,
        { method: 'POST', body: '{}' })
      setNote('rolled back to prior champion')
      onChanged()
    } catch (e) {
      setNote(String(e))
    } finally {
      setBusy(false)
    }
  }

  const statusColor = c.status === 'active' ? 'border-emerald-600 text-emerald-400'
    : c.status === 'rejected' || c.status === 'deprecated' ? 'border-red-700 text-red-400'
      : c.status === 'review' ? 'border-violet-600 text-violet-300'
        : 'border-amber-600 text-amber-400'

  return (
    <div className="rounded-lg border border-slate-800 bg-slate-900/60 p-3">
      <div className="flex items-center gap-2 mb-1">
        <span className="text-sm text-slate-200">{c.name}</span>
        <span className={`text-[10px] rounded px-1 border ${statusColor}`}>{c.status}</span>
        <span className="text-[10px] rounded px-1 border border-slate-700 text-slate-500">{c.role}</span>
        <div className="ml-auto flex gap-1">
          {c.status === 'candidate' && (
            <button disabled={busy} onClick={() => void act('evaluate')}
              className="rounded border border-violet-600 px-2 py-0.5 text-[10px] text-violet-300 hover:bg-violet-950">
              Evaluate
            </button>
          )}
          {(c.status === 'review' || c.status === 'candidate') && c.eval && (
            <button disabled={busy} onClick={() => void act('promote')}
              data-tour="skill-promote-btn"
              className="rounded bg-emerald-700 hover:bg-emerald-600 disabled:bg-slate-800 px-2 py-0.5 text-[10px]">
              Promote (gate + canary)
            </button>
          )}
          {(c.status === 'active' || c.status === 'deprecated') && (
            <button disabled={busy} onClick={() => void rollback()}
              data-tour="skill-rollback-btn"
              className="rounded border border-red-700 px-2 py-0.5 text-[10px] text-red-300 hover:bg-red-950">
              Rollback
            </button>
          )}
        </div>
      </div>
      <p className="text-[10px] text-slate-500">
        lineage: episodes [{(c.source_episodes ?? []).join(', ') || '—'}]
      </p>
      {c.eval && (
        <div className="mt-1 space-y-0.5">
          <SplitBadges arm="challenger" splits={c.eval.challenger?.splits} />
          <br />
          <SplitBadges arm="champion" splits={c.eval.champion?.splits} />
        </div>
      )}
      {(c.rejection_reasons?.length ?? 0) > 0 && (
        <ul className="mt-1 list-disc list-inside text-[10px] text-red-400">
          {c.rejection_reasons!.map((r, i) => <li key={i}>{r}</li>)}
        </ul>
      )}
      {note && <p className="mt-1 text-[10px] text-lime-300">{note}</p>}
    </div>
  )
}

function ProposalCard({ p, onDecided }: { p: SkillProposal; onDecided: () => void }) {
  const [busy, setBusy] = useState(false)

  const decide = async (action: 'approve' | 'reject') => {
    setBusy(true)
    try {
      await api(`/api/skills/proposals/${p.id}/decision`, {
        method: 'POST',
        body: JSON.stringify({ action }),
      })
      onDecided()
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="rounded-lg border border-lime-800/50 bg-slate-900/60 p-3">
      <div className="flex items-center justify-between gap-2 mb-1">
        <span className="font-mono text-[10px] text-slate-500">{p.id}</span>
        <div className="flex gap-2">
          <button
            disabled={busy}
            onClick={() => void decide('approve')}
            data-tour="skill-approve-btn"
            className="rounded bg-emerald-600 hover:bg-emerald-500 disabled:bg-slate-700 px-2 py-0.5 text-xs"
          >
            Approve
          </button>
          <button
            disabled={busy}
            onClick={() => void decide('reject')}
            className="rounded bg-red-700 hover:bg-red-600 disabled:bg-slate-700 px-2 py-0.5 text-xs"
          >
            Reject
          </button>
        </div>
      </div>
      <p className="text-xs text-slate-400 italic mb-2">{p.rationale}</p>
      {p.skills.map((s) => (
        <div key={s.name} className="mb-2">
          <div className="text-sm text-slate-200">
            {s.name} <span className="text-[10px] text-slate-500">({s.role})</span>
          </div>
          <pre className="mt-1 max-h-40 overflow-y-auto rounded bg-slate-950 border border-slate-800 p-2 text-[11px] font-mono text-slate-400 whitespace-pre-wrap">
            {s.content}
          </pre>
        </div>
      ))}
    </div>
  )
}

export default function SkillsModal({ onClose }: { onClose: () => void }) {
  const [skills, setSkills] = useState<SkillEntry[]>([])
  const [proposals, setProposals] = useState<SkillProposal[]>([])
  const [candidates, setCandidates] = useState<CandidateView[]>([])
  const [openFile, setOpenFile] = useState<string | null>(null)

  const refresh = useCallback(() => {
    void api<{ skills: SkillEntry[] }>('/api/skills').then((r) => setSkills(r.skills)).catch(() => {})
    void api<{ proposals: SkillProposal[] }>('/api/skills/proposals?status=pending')
      .then((r) => setProposals(r.proposals))
      .catch(() => {})
    void api<{ candidates: CandidateView[] }>('/api/improvement/candidates')
      .then((r) => setCandidates(r.candidates))
      .catch(() => {})
  }, [])

  useEffect(() => {
    refresh()
  }, [refresh])

  const open = openFile ? skills.find((s) => s.file === openFile) : null

  return (
    <div className="fixed inset-0 bg-black/70 flex items-center justify-center z-50" onClick={onClose}>
      <div
        className="w-[80%] max-w-4xl max-h-[85vh] rounded-lg border border-slate-700 bg-slate-950 flex flex-col"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="flex items-center justify-between px-4 h-10 border-b border-slate-800 shrink-0">
          <span className="font-semibold text-sm">Skills library</span>
          <button onClick={onClose} className="text-slate-500 hover:text-slate-300 text-sm">close</button>
        </div>

        <div className="flex-1 overflow-y-auto p-4 space-y-4">
          {candidates.length > 0 && (
            <section data-tour="skills-candidates">
              <h3 className="text-xs uppercase tracking-wide text-violet-400 mb-2">
                Governed candidates — promotion requires held-out benefit, safety floors, canary
              </h3>
              <div className="space-y-2">
                {candidates.map((c, i) => (
                  <div key={c.id} data-tour={i === 0 ? 'skill-candidate-1' : undefined}>
                    <CandidateCard c={c} onChanged={refresh} />
                  </div>
                ))}
              </div>
            </section>
          )}

          {proposals.length > 0 && (
            <section data-tour="skills-proposals">
              <h3 className="text-xs uppercase tracking-wide text-lime-400 mb-2">
                Pending proposals ({proposals.length}) - approving adds them to every future run
              </h3>
              <div className="space-y-3">
                {proposals.map((p, i) => (
                  <div key={p.id} data-tour={i === 0 ? 'skill-proposal-1' : undefined}>
                    <ProposalCard p={p} onDecided={refresh} />
                  </div>
                ))}
              </div>
            </section>
          )}

          <section>
            <h3 className="text-xs uppercase tracking-wide text-slate-500 mb-2">
              Approved playbooks ({skills.length})
            </h3>
            {skills.length === 0 ? (
              <p className="text-xs text-slate-600">
                None yet. Complete runs - the Skill Manager proposes playbooks automatically.
              </p>
            ) : (
              <ul className="space-y-1">
                {skills.map((s) => (
                  <li key={s.file}>
                    <button
                      onClick={() => setOpenFile(s.file)}
                      className={`w-full text-left rounded border px-3 py-2 hover:border-sky-600 ${
                        openFile === s.file ? 'border-sky-600 bg-slate-900' : 'border-slate-800'
                      }`}
                    >
                      <span className="text-sm text-slate-200">{s.name}</span>{' '}
                      <span className="text-[10px] rounded px-1 py-0.5 border border-slate-700 text-slate-500 ml-2">
                        {s.role}
                      </span>
                      {s.tags.length > 0 && (
                        <span className="ml-2 text-[10px] text-slate-600">{s.tags.join(', ')}</span>
                      )}
                    </button>
                  </li>
                ))}
              </ul>
            )}
          </section>

          {open && (
            <div className="rounded-lg border border-slate-800 bg-slate-950">
              <div className="px-3 h-8 flex items-center justify-between border-b border-slate-800">
                <span className="font-mono text-[10px] text-slate-500">{open.file}</span>
                <button onClick={() => setOpenFile(null)} className="text-xs text-slate-500 hover:text-slate-300">
                  hide
                </button>
              </div>
              <pre className="max-h-64 overflow-auto p-3 text-[11px] font-mono text-slate-400 whitespace-pre-wrap">
                {open.content}
              </pre>
            </div>
          )}
        </div>
      </div>
    </div>
  )
}
