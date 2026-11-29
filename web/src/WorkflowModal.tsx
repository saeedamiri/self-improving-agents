import { useCallback, useEffect, useMemo, useState } from 'react'
import { api } from './api'

// Stage 4 flowchart editor (PHASE_2_PLAN.md §9 / §16 item 4): graphs authored
// here are the SAME WorkflowSpec data the chat compiler produces and the
// generic DAG scheduler executes - validate -> save -> run round-trip.

type NodeType = 'agent' | 'integration' | 'human_gate' | 'fan_out' | 'fan_in'

interface WorkflowNodeView {
  id: string
  type: NodeType
  persona: string
  title: string
  description: string
  depends_on: string[]
  lane_id: string | null
  path_scope: string[] | null
  retry_budget?: number
  check_command?: string[] | null
}

interface WorkflowSpecView {
  workflow_id: string
  name: string
  nodes: WorkflowNodeView[]
  concurrency?: Record<string, number>
}

interface WorkflowListItem {
  name: string
  title?: string
  approved: boolean
  node_count?: number
  nodes?: Array<{ id: string }>
  error?: string
}

const NODE_TYPES: NodeType[] = ['agent', 'integration', 'human_gate', 'fan_out', 'fan_in']
const PERSONAS = ['coder', 'tester', 'debugger', 'verifier', 'researcher']

function typeColor(t: NodeType): string {
  switch (t) {
    case 'agent':
      return 'border-sky-500/50 bg-sky-950/40'
    case 'integration':
      return 'border-emerald-500/50 bg-emerald-950/40'
    case 'human_gate':
      return 'border-fuchsia-500/50 bg-fuchsia-950/40'
    case 'fan_out':
      return 'border-amber-500/50 bg-amber-950/40'
    case 'fan_in':
      return 'border-violet-500/50 bg-violet-950/40'
  }
}

/** Topological layering for column layout; cycle-safe (falls back to a tail). */
function layers(nodes: WorkflowNodeView[]): Map<string, number> {
  const byId = new Map(nodes.map((n) => [n.id, n]))
  const depth = new Map<string, number>()
  const visiting = new Set<string>()
  const walk = (id: string): number => {
    if (depth.has(id)) return depth.get(id)!
    if (visiting.has(id)) return 0 // cycle - validation will flag it
    visiting.add(id)
    const n = byId.get(id)
    const d = n && n.depends_on.length > 0 ? Math.max(...n.depends_on.map(walk)) + 1 : 0
    visiting.delete(id)
    depth.set(id, d)
    return d
  }
  nodes.forEach((n) => walk(n.id))
  return depth
}

function emptyNode(n: number): WorkflowNodeView {
  return {
    id: `n${n}`,
    type: 'agent',
    persona: 'coder',
    title: '',
    description: '',
    depends_on: [],
    lane_id: null,
    path_scope: null,
  }
}

export default function WorkflowModal({
  onClose,
  onRunStarted,
}: {
  onClose: () => void
  onRunStarted: (runId: string) => void
}) {
  const [list, setList] = useState<WorkflowListItem[]>([])
  const [spec, setSpec] = useState<WorkflowSpecView>({
    workflow_id: '',
    name: 'new flow',
    nodes: [],
  })
  // workflow_id is filled lazily at save/run time (impure Date.now must not
  // run during render); loading an existing graph brings its own id.
  const specWithId = (): WorkflowSpecView => ({
    ...spec,
    workflow_id: spec.workflow_id || `wf-${Date.now().toString(36)}`,
  })
  const [selectedId, setSelectedId] = useState<string | null>(null)
  const [problems, setProblems] = useState<string[]>([])
  const [note, setNote] = useState('')
  const [saveName, setSaveName] = useState('my-flow')
  const [approveOnSave, setApproveOnSave] = useState(true)
  const [nlDescription, setNlDescription] = useState('')
  const [goal, setGoal] = useState('')
  const [busy, setBusy] = useState(false)

  const refreshList = useCallback(() => {
    void api<{ workflows: WorkflowListItem[] }>('/api/workflows')
      .then((r) => setList(r.workflows))
      .catch(() => {})
  }, [])
  useEffect(refreshList, [refreshList])

  const selected = useMemo(
    () => spec.nodes.find((n) => n.id === selectedId) ?? null,
    [spec.nodes, selectedId],
  )
  const layerOf = useMemo(() => layers(spec.nodes), [spec.nodes])
  const maxLayer = Math.max(-1, ...[...layerOf.values()])

  const patchSelected = (patch: Partial<WorkflowNodeView>) =>
    setSpec((s) => ({
      ...s,
      nodes: s.nodes.map((n) => (n.id === selectedId ? { ...n, ...patch } : n)),
    }))

  const addNode = () => {
    let i = spec.nodes.length + 1
    while (spec.nodes.some((n) => n.id === `n${i}`)) i += 1
    const fresh = emptyNode(i)
    setSpec((s) => ({ ...s, nodes: [...s.nodes, fresh] }))
    setSelectedId(fresh.id)
  }

  const deleteNode = () => {
    if (!selectedId) return
    setSpec((s) => ({
      ...s,
      nodes: s.nodes
        .filter((n) => n.id !== selectedId)
        .map((n) => ({ ...n, depends_on: n.depends_on.filter((d) => d !== selectedId) })),
    }))
    setSelectedId(null)
  }

  const validateGraph = async () => {
    setBusy(true)
    setNote('')
    try {
      const r = await api<{ valid: boolean; problems: string[] }>('/api/workflows/validate', {
        method: 'POST',
        body: JSON.stringify({ spec }),
      })
      setProblems(r.problems)
      setNote(r.valid ? 'graph validates ✓' : '')
    } catch (e) {
      setProblems([String(e)])
    } finally {
      setBusy(false)
    }
  }

  const saveGraph = async () => {
    setBusy(true)
    setNote('')
    try {
      await api('/api/workflows', {
        method: 'POST',
        body: JSON.stringify({ name: saveName, spec: specWithId(), approved: approveOnSave }),
      })
      setNote(`saved as "${saveName}"${approveOnSave ? ' (approved)' : ''}`)
      refreshList()
    } catch (e) {
      setNote(String(e))
    } finally {
      setBusy(false)
    }
  }

  const loadIntoEditor = async (name: string) => {
    setBusy(true)
    try {
      const r = await api<{ name: string; spec: WorkflowSpecView }>(`/api/workflows/${name}`)
      setSpec(r.spec)
      setSaveName(name)
      setSelectedId(null)
      setProblems([])
      setNote(`loaded "${name}"`)
    } catch (e) {
      setNote(String(e))
    } finally {
      setBusy(false)
    }
  }

  const compileDraft = async () => {
    if (!nlDescription.trim()) return
    setBusy(true)
    setNote('')
    try {
      const r = await api<{ draft_id: string; spec: WorkflowSpecView }>('/api/workflows/compile', {
        method: 'POST',
        body: JSON.stringify({ description: nlDescription }),
      })
      setSpec(r.spec)
      setSaveName(r.draft_id)
      setSelectedId(null)
      setProblems([])
      setNote(`compiled draft "${r.draft_id}" - review before approving`)
      refreshList()
    } catch (e) {
      setNote(String(e))
    } finally {
      setBusy(false)
    }
  }

  const runWorkflow = async () => {
    if (!goal.trim() || !saveName.trim()) return
    setBusy(true)
    try {
      await api('/api/workflows', {
        method: 'POST',
        body: JSON.stringify({ name: saveName, spec: specWithId(), approved: true }),
      })
      const r = await api<{ run_id: string }>('/api/runs', {
        method: 'POST',
        body: JSON.stringify({ goal, workflow_id: saveName }),
      })
      onRunStarted(r.run_id)
    } catch (e) {
      setNote(String(e))
    } finally {
      setBusy(false)
    }
  }

  const toggleDep = (target: string) => {
    if (!selected || target === selected.id) return
    const has = selected.depends_on.includes(target)
    patchSelected({
      depends_on: has
        ? selected.depends_on.filter((d) => d !== target)
        : [...selected.depends_on, target],
    })
  }

  const columns: WorkflowNodeView[][] = Array.from({ length: maxLayer + 1 }, () => [])
  for (const n of spec.nodes) columns[layerOf.get(n.id) ?? 0].push(n)

  return (
    <div className="fixed inset-0 bg-black/70 flex items-center justify-center z-50" onClick={onClose}>
      <div
        className="w-[92%] max-w-6xl h-[88vh] rounded-lg border border-slate-700 bg-slate-950 flex flex-col"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="flex items-center gap-3 px-4 h-11 border-b border-slate-800">
          <span className="text-sm font-semibold text-slate-200">Workflow editor</span>
          <span className="text-[10px] text-slate-500">same WorkflowSpec the scheduler executes</span>
          <button onClick={onClose} className="ml-auto text-slate-500 hover:text-slate-300 text-sm">
            close
          </button>
        </div>

        <div className="flex flex-1 min-h-0">
          {/* Left: library + compile */}
          <aside className="w-56 shrink-0 border-r border-slate-800 overflow-y-auto p-3 space-y-3">
            <div>
              <p className="text-[10px] uppercase tracking-wide text-slate-500 mb-1">Saved</p>
              {list.length === 0 && <p className="text-xs text-slate-600">nothing saved yet</p>}
              <ul className="space-y-1">
                {list.map((w) => (
                  <li key={w.name}>
                    <button
                      disabled={busy}
                      onClick={() => void loadIntoEditor(w.name)}
                      className={`w-full text-left rounded px-2 py-1.5 text-xs ${
                        w.error ? 'text-red-400' : 'text-slate-300 hover:bg-slate-800'
                      }`}
                    >
                      <span className="font-mono">{w.name}</span>{' '}
                      {w.approved ? (
                        <span className="text-[9px] rounded px-1 border border-emerald-700 text-emerald-400">approved</span>
                      ) : (
                        <span className="text-[9px] rounded px-1 border border-slate-700 text-slate-500">draft</span>
                      )}
                    </button>
                  </li>
                ))}
              </ul>
            </div>
            <div>
              <p className="text-[10px] uppercase tracking-wide text-slate-500 mb-1">
                Compile from plain language
              </p>
              <textarea
                value={nlDescription}
                onChange={(e) => setNlDescription(e.target.value)}
                rows={3}
                placeholder="e.g. two coders build frontend and backend in parallel, then merge and I check the result"
                className="w-full resize-none rounded bg-slate-900 border border-slate-700 p-1.5 text-[11px]"
              />
              <button
                disabled={busy || !nlDescription.trim()}
                onClick={() => void compileDraft()}
                className="mt-1 w-full rounded bg-violet-600 hover:bg-violet-500 disabled:bg-slate-800 px-2 py-1 text-[11px]"
              >
                Compile draft
              </button>
            </div>
          </aside>

          {/* Center: canvas */}
          <main className="flex-1 flex flex-col min-h-0">
            <div className="flex items-center gap-2 px-3 h-10 border-b border-slate-800">
              <input
                value={spec.name}
                onChange={(e) => setSpec((s) => ({ ...s, name: e.target.value }))}
                className="rounded bg-slate-900 border border-slate-700 px-2 py-1 text-xs w-44"
                placeholder="workflow name"
              />
              <button onClick={addNode} disabled={busy} className="rounded border border-sky-600 px-2 py-1 text-xs text-sky-300 hover:bg-sky-900/40">
                + Node
              </button>
              <button onClick={() => void validateGraph()} disabled={busy} className="rounded border border-emerald-600 px-2 py-1 text-xs text-emerald-300 hover:bg-emerald-900/40">
                Validate
              </button>
              {problems.length > 0 && (
                <span className="text-[10px] text-red-400 truncate max-w-xs" title={problems.join('\n')}>
                  ✗ {problems.length} problem(s)
                </span>
              )}
              {note && <span className="text-[10px] text-lime-300 truncate max-w-xs">{note}</span>}
            </div>

            <div className="flex-1 overflow-auto p-4 relative">
              {spec.nodes.length === 0 && (
                <p className="text-xs text-slate-600">No nodes yet - add one or compile a draft.</p>
              )}
              <div className="flex gap-8 min-h-full">
                {columns.map((col, ci) => (
                  <div key={ci} className="flex flex-col gap-6 justify-start pt-2 min-w-44">
                    {col.map((n) => (
                      <div key={n.id} className="relative">
                        {ci > 0 &&
                          n.depends_on.map((d) => {
                            const src = spec.nodes.find((x) => x.id === d)
                            return src && (layerOf.get(d) ?? 0) < ci ? (
                              <div key={d} className="absolute -left-8 top-1/2 w-8 border-t border-dashed border-slate-600" />
                            ) : null
                          })}
                        <button
                          onClick={() => setSelectedId(selectedId === n.id ? null : n.id)}
                          className={`w-44 text-left rounded-lg border p-2 ${typeColor(n.type)} ${
                            selectedId === n.id ? 'ring-2 ring-white/60' : ''
                          }`}
                        >
                          <div className="flex items-center justify-between gap-1">
                            <span className="font-mono text-[10px] text-slate-400">{n.id}</span>
                            <span className="text-[9px] uppercase tracking-wide text-slate-400">{n.type}</span>
                          </div>
                          <p className="text-xs text-slate-200 truncate">{n.title || '(untitled)'}</p>
                          {(n.depends_on.length > 0 || n.path_scope || n.lane_id) && (
                            <p className="text-[9px] text-slate-500 mt-1 truncate">
                              {[
                                n.depends_on.length > 0 ? `← ${n.depends_on.join(',')}` : null,
                                n.lane_id ? `lane:${n.lane_id}` : null,
                                n.path_scope?.length ? `scope:${n.path_scope.join(',')}` : null,
                              ]
                                .filter(Boolean)
                                .join(' · ')}
                            </p>
                          )}
                        </button>
                      </div>
                    ))}
                  </div>
                ))}
              </div>
            </div>

            {problems.length > 0 && (
              <ul className="border-t border-red-900/60 bg-red-950/20 px-4 py-2 list-disc list-inside text-[11px] text-red-300 max-h-24 overflow-y-auto">
                {problems.map((p, i) => (
                  <li key={i}>{p}</li>
                ))}
              </ul>
            )}
          </main>

          {/* Right: inspector + save/run */}
          <aside className="w-72 shrink-0 border-l border-slate-800 overflow-y-auto p-3 space-y-3">
            {selected ? (
              <>
                <p className="text-[10px] uppercase tracking-wide text-slate-500">Inspector</p>
                <label className="block text-[11px] text-slate-400">
                  id
                  <input
                    value={selected.id}
                    onChange={(e) => patchSelected({ id: e.target.value })}
                    className="mt-0.5 w-full rounded bg-slate-900 border border-slate-700 px-2 py-1 text-xs font-mono"
                  />
                </label>
                <label className="block text-[11px] text-slate-400">
                  type
                  <select
                    value={selected.type}
                    onChange={(e) => patchSelected({ type: e.target.value as NodeType })}
                    className="mt-0.5 w-full rounded bg-slate-900 border border-slate-700 px-2 py-1 text-xs"
                  >
                    {NODE_TYPES.map((t) => (
                      <option key={t} value={t}>{t}</option>
                    ))}
                  </select>
                </label>
                {selected.type === 'agent' && (
                  <label className="block text-[11px] text-slate-400">
                    persona
                    <select
                      value={selected.persona}
                      onChange={(e) => patchSelected({ persona: e.target.value })}
                      className="mt-0.5 w-full rounded bg-slate-900 border border-slate-700 px-2 py-1 text-xs"
                    >
                      {PERSONAS.map((p) => (
                        <option key={p} value={p}>{p}</option>
                      ))}
                    </select>
                  </label>
                )}
                <label className="block text-[11px] text-slate-400">
                  title
                  <input
                    value={selected.title}
                    onChange={(e) => patchSelected({ title: e.target.value })}
                    className="mt-0.5 w-full rounded bg-slate-900 border border-slate-700 px-2 py-1 text-xs"
                  />
                </label>
                <label className="block text-[11px] text-slate-400">
                  path scope (comma-separated, exclusive territory)
                  <input
                    value={selected.path_scope?.join(', ') ?? ''}
                    onChange={(e) => {
                      const parts = e.target.value.split(',').map((s) => s.trim()).filter(Boolean)
                      patchSelected({ path_scope: parts.length > 0 ? parts : null })
                    }}
                    placeholder="src/, docs/"
                    className="mt-0.5 w-full rounded bg-slate-900 border border-slate-700 px-2 py-1 text-xs font-mono"
                  />
                </label>
                <label className="block text-[11px] text-slate-400">
                  lane (same lane runs serialized)
                  <input
                    value={selected.lane_id ?? ''}
                    onChange={(e) => patchSelected({ lane_id: e.target.value.trim() || null })}
                    placeholder="frontend"
                    className="mt-0.5 w-full rounded bg-slate-900 border border-slate-700 px-2 py-1 text-xs"
                  />
                </label>
                {(selected.type === 'integration' || selected.type === 'fan_in') && (
                  <label className="block text-[11px] text-slate-400">
                    whole-product check command (space-separated; failing exit contains dependents)
                    <input
                      value={selected.check_command?.join(' ') ?? ''}
                      onChange={(e) => {
                        const parts = e.target.value.trim().length > 0 ? e.target.value.trim().split(/\s+/) : null
                        patchSelected({ check_command: parts })
                      }}
                      placeholder="python verify.py"
                      className="mt-0.5 w-full rounded bg-slate-900 border border-slate-700 px-2 py-1 text-xs font-mono"
                    />
                  </label>
                )}
                <div>
                  <p className="text-[11px] text-slate-400 mb-1">depends on</p>
                  <div className="flex flex-wrap gap-1">
                    {spec.nodes.filter((n) => n.id !== selected.id).map((n) => {
                      const on = selected.depends_on.includes(n.id)
                      return (
                        <button
                          key={n.id}
                          onClick={() => toggleDep(n.id)}
                          className={`rounded px-1.5 py-0.5 text-[10px] font-mono border ${
                            on ? 'bg-sky-800 border-sky-500 text-sky-200' : 'border-slate-700 text-slate-400'
                          }`}
                        >
                          {n.id}
                        </button>
                      )
                    })}
                  </div>
                </div>
                <button
                  onClick={deleteNode}
                  className="w-full rounded border border-red-700 px-2 py-1 text-xs text-red-300 hover:bg-red-950"
                >
                  Delete node
                </button>
              </>
            ) : (
              <p className="text-xs text-slate-600">Select a node to edit it.</p>
            )}

            <hr className="border-slate-800" />
            <label className="block text-[11px] text-slate-400">
              save as
              <input
                value={saveName}
                onChange={(e) => setSaveName(e.target.value)}
                className="mt-0.5 w-full rounded bg-slate-900 border border-slate-700 px-2 py-1 text-xs font-mono"
              />
            </label>
            <label className="flex items-center gap-1.5 text-[11px] text-slate-400">
              <input type="checkbox" checked={approveOnSave} onChange={(e) => setApproveOnSave(e.target.checked)} />
              approved (runnable)
            </label>
            <button
              disabled={busy || !saveName.trim()}
              onClick={() => void saveGraph()}
              className="w-full rounded bg-emerald-700 hover:bg-emerald-600 disabled:bg-slate-800 px-2 py-1.5 text-xs"
            >
              Save graph
            </button>

            <hr className="border-slate-800" />
            <label className="block text-[11px] text-slate-400">
              goal for this workflow
              <textarea
                value={goal}
                onChange={(e) => setGoal(e.target.value)}
                rows={2}
                placeholder="what should this graph build?"
                className="mt-0.5 w-full resize-none rounded bg-slate-900 border border-slate-700 px-2 py-1 text-xs"
              />
            </label>
            <button
              disabled={busy || !goal.trim() || !saveName.trim()}
              onClick={() => void runWorkflow()}
              className="w-full rounded bg-sky-600 hover:bg-sky-500 disabled:bg-slate-800 px-2 py-1.5 text-xs font-medium"
            >
              Validate → Save → Run
            </button>
            <p className="text-[9px] leading-relaxed text-slate-600">
              Runs go through the generic DAG scheduler: parallel agents with disjoint
              scopes/lanes execute concurrently; human_gate nodes park until you decide
              them from the run feed.
            </p>
          </aside>
        </div>
      </div>
    </div>
  )
}
