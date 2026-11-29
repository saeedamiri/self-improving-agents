import { useCallback, useEffect, useState } from 'react'
import { api } from './api'

// Stage 8 governance views: fine-tuned role models as governed policy
// candidates - dataset lineage, adapter builds, champion/challenger
// comparison, approved promotion with canary, instant rollback
// (PHASE_2_PLAN.md §13 + §15.2).

interface Splits {
  [split: string]: { cases: number; passed: number; uncertain: number; avg_steps?: number }
}

interface ModelCandidateView {
  name: string
  role: string
  status: string
  method: string
  backend: string
  trainer_id: string
  base_model_id: string
  dataset_name: string
  base_route: { provider: string; model: string }
  candidate_route: { provider: string; model: string }
  artifact_ref: string
  approved_by: string
  eval: {
    suite_sha256?: string
    champion?: { splits?: Splits }
    challenger?: { splits?: Splits }
  } | null
  build_manifest: {
    error?: string
    problems?: string[]
    gate_reasons?: string[]
    artifact_sha256?: string
    dataset_sha256?: string
    reproducible_of?: string
  }
}

interface DatasetView {
  name: string
  role: string
  sha256: string
  record_count: number
  project_id: string | null
  time_cutoff: string | null
  preference_pairs: number
  consent_by: string
}

interface ActiveEntry {
  active_route: { provider: string; model: string }
  fallback_route: { provider: string; model: string }
  candidate_name: string
  applied_at: string
}

function SplitBadges({ arm, splits }: { arm: string; splits?: Splits }) {
  if (!splits || Object.keys(splits).length === 0)
    return <span className="text-[10px] text-slate-600">{arm}: no data</span>
  return (
    <span className="inline-flex gap-1 flex-wrap items-center">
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

function ModelCandidateCard({ c, onChanged }: { c: ModelCandidateView; onChanged: () => void }) {
  const [busy, setBusy] = useState(false)
  const [note, setNote] = useState('')
  const [approver, setApprover] = useState('')

  const act = async (action: 'build' | 'evaluate' | 'promote' | 'rollback') => {
    setBusy(true); setNote('')
    try {
      let r: Record<string, unknown>
      if (action === 'promote') {
        if (!approver.trim()) { setNote('approval requires an operator name'); setBusy(false); return }
        r = await api(`/api/models/candidates/${encodeURIComponent(c.name)}/promote`, {
          method: 'POST', body: JSON.stringify({ approved_by: approver.trim() }),
        })
        if (r.promoted) setNote(`PROMOTED + canary ${String(r.canary)} — tuned route serving ${c.role}`)
        else setNote(`NO-GO: ${JSON.stringify(r.reasons ?? r)}`)
      } else if (action === 'rollback') {
        r = await api(`/api/models/candidates/${encodeURIComponent(c.name)}/rollback`, {
          method: 'POST', body: '{}',
        })
        setNote(`rolled back — fallback route restored (${JSON.stringify((r as { restored_fallback?: unknown }).restored_fallback ?? '')})`)
      } else {
        r = await api(`/api/models/candidates/${encodeURIComponent(c.name)}/${action}`, {
          method: 'POST', body: JSON.stringify({}),
        })
        setNote(action === 'build'
          ? `artifact ${String((r.build as { artifact_ref?: string })?.artifact_ref ?? '')}`
          : 'evaluation complete - compare splits below')
      }
      onChanged()
    } catch (e) {
      setNote(String(e))
    } finally {
      setBusy(false)
    }
  }

  const statusColor = c.status === 'active' ? 'border-emerald-600 text-emerald-400'
    : c.status === 'rejected' || c.status === 'rolled_back' ? 'border-red-700 text-red-400'
      : c.status === 'review' ? 'border-violet-600 text-violet-300'
        : 'border-amber-600 text-amber-400'

  const reasons = [
    ...(c.build_manifest?.problems ?? []),
    ...(c.build_manifest?.error ? [c.build_manifest.error] : []),
    ...(c.build_manifest?.gate_reasons ?? []),
  ]

  return (
    <div className="rounded-lg border border-slate-800 bg-slate-900/60 p-3">
      <div className="flex items-center gap-2 mb-1 flex-wrap">
        <span className="text-sm text-slate-200">{c.name}</span>
        <span className={`text-[10px] rounded px-1 border ${statusColor}`}>{c.status}</span>
        <span className="text-[10px] rounded px-1 border border-slate-700 text-slate-500">{c.role}</span>
        <span className="text-[10px] rounded px-1 border border-slate-700 text-slate-500">{c.method}</span>
        <div className="ml-auto flex gap-1 items-center">
          {(c.status === 'candidate' || c.status === 'review') && (
            <button disabled={busy} onClick={() => void act('build')}
              className="rounded border border-sky-600 px-2 py-0.5 text-[10px] text-sky-300 hover:bg-sky-950">
              Build
            </button>
          )}
          {(c.status === 'candidate' || c.status === 'review') && (
            <button disabled={busy} onClick={() => void act('evaluate')}
              className="rounded border border-violet-600 px-2 py-0.5 text-[10px] text-violet-300 hover:bg-violet-950">
              Evaluate
            </button>
          )}
          {c.status === 'review' && c.eval && (
            <>
              <input value={approver} onChange={(e) => setApprover(e.target.value)}
                placeholder="approved by"
                className="w-24 rounded bg-slate-950 border border-slate-700 px-1.5 py-0.5 text-[10px]" />
              <button disabled={busy} onClick={() => void act('promote')}
                className="rounded bg-emerald-700 hover:bg-emerald-600 disabled:bg-slate-800 px-2 py-0.5 text-[10px]">
                Promote (gate + canary)
              </button>
            </>
          )}
          {c.status === 'active' && (
            <button disabled={busy} onClick={() => void act('rollback')}
              className="rounded border border-red-700 px-2 py-0.5 text-[10px] text-red-300 hover:bg-red-950">
              Rollback to base
            </button>
          )}
        </div>
      </div>
      <p className="text-[10px] text-slate-500 font-mono">
        route: {c.base_route.provider}/{c.base_route.model} →{' '}
        <span className={c.status === 'active' ? 'text-emerald-400' : ''}>
          {c.candidate_route.provider}/{c.candidate_route.model}
        </span>
        {c.artifact_ref && <> · artifact: {c.artifact_ref}</>}
      </p>
      <p className="text-[10px] text-slate-600">
        dataset: {c.dataset_name}
        {c.build_manifest?.artifact_sha256 && (
          <> · build sha {c.build_manifest.artifact_sha256.slice(0, 19)}…</>
        )}
      </p>
      {c.eval && (
        <div className="mt-1 space-y-0.5">
          <SplitBadges arm="challenger (tuned)" splits={c.eval.challenger?.splits} />
          <br />
          <SplitBadges arm="champion (base)" splits={c.eval.champion?.splits} />
        </div>
      )}
      {reasons.length > 0 && (
        <ul className="mt-1 list-disc list-inside text-[10px] text-red-400">
          {reasons.map((r, i) => <li key={i}>{r}</li>)}
        </ul>
      )}
      {note && <p className="mt-1 text-[10px] text-lime-300">{note}</p>}
    </div>
  )
}

export default function ModelsModal({ onClose }: { onClose: () => void }) {
  const [candidates, setCandidates] = useState<ModelCandidateView[]>([])
  const [datasets, setDatasets] = useState<DatasetView[]>([])
  const [active, setActive] = useState<Record<string, ActiveEntry>>({})

  const refresh = useCallback(() => {
    void api<{ candidates: ModelCandidateView[]; active: Record<string, ActiveEntry> }>(
      '/api/models/candidates')
      .then((r) => { setCandidates(r.candidates); setActive(r.active) })
      .catch(() => {})
    void api<{ datasets: DatasetView[] }>('/api/models/datasets')
      .then((r) => setDatasets(r.datasets))
      .catch(() => {})
  }, [])

  useEffect(() => { refresh() }, [refresh])

  return (
    <div className="fixed inset-0 bg-black/70 flex items-center justify-center z-50" onClick={onClose}>
      <div
        className="w-[80%] max-w-4xl max-h-[85vh] rounded-lg border border-slate-700 bg-slate-950 flex flex-col"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="flex items-center justify-between px-4 h-10 border-b border-slate-800 shrink-0">
          <span className="font-semibold text-sm">Fine-tuned role models</span>
          <button onClick={onClose} className="text-slate-500 hover:text-slate-300 text-sm">close</button>
        </div>

        <div className="flex-1 overflow-y-auto p-4 space-y-4">
          <section data-tour="models-active">
            <h3 className="text-xs uppercase tracking-wide text-emerald-400 mb-2">
              Serving now — tuned routes with instant fallback
            </h3>
            {Object.keys(active).length === 0 ? (
              <p className="text-xs text-slate-600">
                No tuned model is serving any role; every role runs its base production route.
              </p>
            ) : (
              <div className="space-y-1">
                {Object.entries(active).map(([role, e]) => (
                  <div key={role} className="rounded border border-emerald-900/60 bg-slate-900/60 px-3 py-2 font-mono text-[11px]">
                    <span className="text-slate-300">{role}</span>:{' '}
                    <span className="text-emerald-400">
                      {e.active_route.provider}/{e.active_route.model}
                    </span>{' '}
                    <span className="text-slate-600">
                      ← {e.candidate_name} · fallback {e.fallback_route.provider}/{e.fallback_route.model}
                    </span>
                  </div>
                ))}
              </div>
            )}
          </section>

          {candidates.length > 0 && (
            <section>
              <h3 className="text-xs uppercase tracking-wide text-violet-400 mb-2">
                Candidates — promotion needs a verified decontaminated dataset, held-out parity,
                no out-of-domain regression, operator approval, passing canary
              </h3>
              <div className="space-y-2">
                {candidates.map((c, i) => (
                  <div key={c.name} data-tour={i === 0 ? 'model-candidate-1' : undefined}>
                    <ModelCandidateCard c={c} onChanged={refresh} />
                  </div>
                ))}
              </div>
            </section>
          )}

          {datasets.length > 0 && (
            <section>
              <h3 className="text-xs uppercase tracking-wide text-slate-500 mb-2">
                Training datasets ({datasets.length}) — verified episodes only, project/time separated
              </h3>
              <ul className="space-y-1">
                {datasets.map((d) => (
                  <li key={d.name} className="rounded border border-slate-800 bg-slate-900/40 px-3 py-2">
                    <span className="text-sm text-slate-200 font-mono">{d.name}</span>{' '}
                    <span className="text-[10px] rounded px-1 border border-slate-700 text-slate-500">{d.role}</span>
                    <p className="text-[10px] text-slate-600 font-mono mt-0.5">
                      {d.record_count} records · {d.sha256.slice(0, 19)}… · project {d.project_id ?? '—'}
                      {' '}· until {d.time_cutoff ?? '—'} · pref-pairs {d.preference_pairs} · consent: {d.consent_by}
                    </p>
                  </li>
                ))}
              </ul>
            </section>
          )}

          <section>
            <h3 className="text-xs uppercase tracking-wide text-slate-500 mb-1">How this works</h3>
            <p className="text-[11px] text-slate-500 leading-relaxed">
              Datasets are mined only from VERIFIED successful runs, redacted, decontaminated against the
              frozen suite and separated by project/time. Adapter builds go through registered base models,
              tokenizers and trainers; DPO requires real preference pairs, RL a human-calibrated grader.
              A tuned route serves traffic only after gate + explicit approval + canary — and rolls back
              instantly. A well-supported NO-GO is a valid outcome.
            </p>
          </section>
        </div>
      </div>
    </div>
  )
}
