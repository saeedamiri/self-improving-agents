import { useCallback, useEffect, useState } from 'react'
import { api } from './api'

// Stage 5 UI (PHASE_2_PLAN.md §15.2): organization / process / role /
// permission / approval views. Same OrganizationSpec data the compiler
// produces and SupportRunner executes - no parallel vocabulary.

interface Department {
  id: string
  name: string
  mission?: string
}

interface RoleView {
  id: string
  title?: string
  base: string
  department_id?: string | null
  responsibilities?: string[]
  tools: string[]
  escalation_to?: string | null
}

interface OrgSpecView {
  org_id?: string
  name: string
  version?: number
  purpose?: string
  departments?: Department[]
  roles: RoleView[]
  policies?: {
    refund_currency?: string
    auto_refund_max?: number
    require_human_approval_for?: string[]
  }
  workflows?: Array<{ workflow_id?: string; name?: string; nodes?: Array<{ id: string; type?: string; title?: string; depends_on?: string[] }> }>
}

interface OrgListItem {
  name: string
  title?: string
  version?: number
  approved: boolean
  roles?: string[]
  staffing_problems?: string[]
  error?: string
}

interface TicketView {
  id: string
  state: string
  subject: string
  customer_email: string
  sensitive_reason?: string | null
  injection_suspect?: boolean
  linked_duplicate_of?: string | null
  outcome?: string | null
  refunds?: Array<{ order_id?: string; amount?: number; approved_by?: string }>
}

interface ApprovalView {
  id: string
  kind: string
  ticket_id: string
  detail: string
  data?: Record<string, unknown>
}

interface ConnectorView {
  name: string
  mode: string
  base_url?: string
  staging_base_url?: string
}

interface LedgerEntry {
  entry_id: string
  status: string
  kind: string
  idempotency_key: string
  actor: string
  ts: string
  subject?: string
  error?: string
  approval_action_id?: string
}

interface ExternalActionRequest {
  id: string
  subject: string
  kind: string
  artifact_digest: string
  requested_by: string
  status: string
}

type Tab = 'orgs' | 'ops' | 'security'

const stateColor = (s: string): string =>
  s === 'resolved' ? 'text-emerald-300 border-emerald-600/50'
    : s === 'pending_approval' ? 'text-amber-300 border-amber-600/50 animate-pulse'
      : s === 'escalated' ? 'text-red-300 border-red-600/50'
        : 'text-slate-400 border-slate-700'

export default function OrganizationModal({ onClose }: { onClose: () => void }) {
  const [tab, setTab] = useState<Tab>('orgs')
  const [orgs, setOrgs] = useState<OrgListItem[]>([])
  const [selectedName, setSelectedName] = useState<string | null>(null)
  const [spec, setSpec] = useState<OrgSpecView | null>(null)
  const [note, setNote] = useState('')
  const [busy, setBusy] = useState(false)

  // compile flow
  const [description, setDescription] = useState('')
  const [questions, setQuestions] = useState<string[]>([])
  const [answers, setAnswers] = useState('')
  const [draft, setDraft] = useState<OrgSpecView | null>(null)
  const [problems, setProblems] = useState<string[]>([])
  const [saveName, setSaveName] = useState('my-org')

  // operations flow
  const [tickets, setTickets] = useState<TicketView[]>([])
  const [approvals, setApprovals] = useState<ApprovalView[]>([])
  const [report, setReport] = useState<Record<string, unknown> | null>(null)
  const [runId, setRunId] = useState<string | null>(null)
  const [runDone, setRunDone] = useState<boolean | null>(null)

  // security tab state
  const [connectors, setConnectors] = useState<ConnectorView[]>([])
  const [canaryResult, setCanaryResult] = useState<string>('')
  const [ledger, setLedger] = useState<LedgerEntry[]>([])
  const [extRequests, setExtRequests] = useState<ExternalActionRequest[]>([])
  const [mintedToken, setMintedToken] = useState('')

  const refreshOrgs = useCallback(() => {
    void api<{ organizations: OrgListItem[] }>('/api/organizations')
      .then((r) => setOrgs(r.organizations))
      .catch(() => {})
  }, [])
  useEffect(refreshOrgs, [refreshOrgs])

  const loadOrgDetail = useCallback(async (name: string) => {
    setSelectedName(name)
    try {
      const r = await api<{ spec: OrgSpecView }>(`/api/organizations/${name}`)
      setSpec(r.spec)
    } catch { setSpec(null) }
  }, [])

  // Operations polling for the selected org.
  useEffect(() => {
    if (tab !== 'ops' || !selectedName) return
    let cancelled = false
    const pull = async () => {
      try {
        const t = await api<{ tickets: TicketView[] }>(`/api/support/${selectedName}/tickets`)
        if (!cancelled) setTickets(t.tickets)
        const a = await api<{ approvals: ApprovalView[] }>(`/api/support/${selectedName}/approvals`)
        if (!cancelled) setApprovals(a.approvals)
      } catch { /* world not seeded yet */ }
    }
    void pull()
    const timer = setInterval(pull, 2500)
    return () => { cancelled = true; clearInterval(timer) }
  }, [tab, selectedName])

  // Run status polling while a queue run is in flight.
  useEffect(() => {
    if (!runId || !selectedName || runDone) return
    const timer = setInterval(async () => {
      try {
        const r = await api<{ done: boolean; report?: Record<string, unknown>; failures?: Record<string, string> }>(
          `/api/support/${selectedName}/runs/${runId}`)
        if (r.done) {
          setRunDone(true)
          setReport(r.report ?? null)
          if (r.failures && Object.keys(r.failures).length > 0) {
            setNote(`run finished with contained failures: ${Object.keys(r.failures).join(', ')}`)
          } else {
            setNote('queue run finished ✓')
          }
        }
      } catch { /* transient */ }
    }, 2000)
    return () => clearInterval(timer)
  }, [runId, selectedName, runDone])

  // Security tab polling: connectors, ledger, external-action requests.
  const refreshSecurity = useCallback(async () => {
    if (!selectedName) return
    try {
      const c = await api<Record<string, unknown>>(`/api/connectors/${selectedName}`)
      setConnectors((c.connectors as ConnectorView[]) ?? [])
      const l = await api<{ actions: LedgerEntry[] }>(`/api/actions?org=${encodeURIComponent(selectedName)}`)
      setLedger(l.actions.slice(-25).reverse())
      const x = await api<{ requests: ExternalActionRequest[] }>(`/api/support/${selectedName}/actions`)
      setExtRequests(x.requests)
    } catch { /* not seeded yet */ }
  }, [selectedName])
  useEffect(() => {
    if (tab !== 'security') return
    // Deferred initial pull keeps setState out of the synchronous effect path.
    const kick = setTimeout(() => void refreshSecurity(), 0)
    const t = setInterval(() => void refreshSecurity(), 4000)
    return () => { clearTimeout(kick); clearInterval(t) }
  }, [tab, selectedName, refreshSecurity])

  const canary = async () => {
    if (!selectedName) return
    setBusy(true); setCanaryResult('')
    try {
      const r = await api<{ canary: string; rolled_back?: boolean; error?: string; mode?: string }>(
        `/api/connectors/${selectedName}/canary`, { method: 'POST', body: '{}' })
      setCanaryResult(r.canary === 'passed'
        ? `canary PASSED (mode ${r.mode})`
        : `canary FAILED → rolled back to prior bundle${r.error ? ` — ${r.error}` : ''}`)
      void refreshSecurity()
    } catch (e) {
      setCanaryResult(String(e))
    } finally {
      setBusy(false)
    }
  }

  const decideExternal = async (id: string, approved: boolean) => {
    if (!selectedName) return
    setBusy(true); setMintedToken('')
    try {
      const r = await api<{ status?: string; token?: string }>(
        `/api/support/${selectedName}/actions/${id}/decision`,
        { method: 'POST', body: JSON.stringify({ approved, actor: 'dashboard' }) })
      if (r.token) {
        setMintedToken(r.token)
        setNote('signed external-action token minted (single-use, 600s)')
      }
      void refreshSecurity()
    } catch (e) {
      setNote(String(e))
    } finally {
      setBusy(false)
    }
  }

  const compile = async () => {
    if (!description.trim()) return
    setBusy(true); setProblems([]); setNote('')
    try {
      const r = await api<{ clarification: { needs_clarification: boolean; questions: string[] }; draft: OrgSpecView | null; problems: string[] }>(
        '/api/organizations/compile',
        { method: 'POST', body: JSON.stringify({ description, answers }) },
      )
      setQuestions(r.clarification.needs_clarification ? r.clarification.questions : [])
      setDraft(r.draft)
      setProblems(r.problems)
      if (r.draft) {
        setSaveName((r.draft.name || 'compiled-org').toLowerCase().replace(/[^a-z0-9-]+/g, '-'))
        setNote(r.clarification.needs_clarification
          ? 'draft compiled after your answers - review below'
          : 'draft compiled - review below')
      } else if (!r.clarification.needs_clarification) {
        setNote('compilation produced an unsupported design - see problems')
      } else {
        setNote('answer the questions above to finish compiling')
      }
    } catch (e) {
      setNote(String(e))
    } finally {
      setBusy(false)
    }
  }

  const saveDraft = async () => {
    if (!draft || !saveName.trim()) return
    setBusy(true); setNote('')
    try {
      const r = await api<{ version: number }>('/api/organizations', {
        method: 'POST',
        body: JSON.stringify({ name: saveName, spec: draft, approved: false }),
      })
      setNote(`saved as "${saveName}" v${r.version} (draft - approve to make runnable)`)
      refreshOrgs()
    } catch (e) {
      setNote(String(e))
    } finally {
      setBusy(false)
    }
  }

  const approve = async (name: string) => {
    setBusy(true)
    try {
      await api(`/api/organizations/${name}/approve`, { method: 'POST', body: '{}' })
      refreshOrgs()
      setNote(`approved "${name}"`)
    } catch (e) {
      setNote(String(e))
    } finally {
      setBusy(false)
    }
  }

  const decideApproval = async (id: string, approved: boolean) => {
    if (!selectedName) return
    setBusy(true)
    try {
      await api(`/api/support/${selectedName}/approvals/${id}`, {
        method: 'POST',
        body: JSON.stringify({ approved, actor: 'dashboard' }),
      })
      const a = await api<{ approvals: ApprovalView[] }>(`/api/support/${selectedName}/approvals`)
      setApprovals(a.approvals)
    } catch (e) {
      setNote(String(e))
    } finally {
      setBusy(false)
    }
  }

  const runQueue = async () => {
    if (!selectedName) return
    setBusy(true); setRunDone(null); setReport(null); setNote('')
    try {
      const r = await api<{ run_id: string; tickets: number }>(`/api/support/${selectedName}/runs`, {
        method: 'POST', body: '{}',
      })
      setRunId(r.run_id)
      setNote(`queue run started: ${r.run_id} (${r.tickets} ticket(s)) - watch the live stream on WS /ws/${r.run_id}`)
    } catch (e) {
      setNote(String(e))
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="fixed inset-0 bg-black/70 flex items-center justify-center z-50" onClick={onClose} data-tour="orgs-modal">
      <div className="w-[92%] max-w-5xl h-[88vh] rounded-lg border border-slate-700 bg-slate-950 flex flex-col" onClick={(e) => e.stopPropagation()}>
        <div className="flex items-center gap-3 px-4 h-11 border-b border-slate-800">
          <span className="text-sm font-semibold text-slate-200">Organizations &amp; Support</span>
          <div className="flex gap-1 ml-2">
            {(['orgs', 'ops', 'security'] as Tab[]).map((t) => (
              <button key={t} onClick={() => setTab(t)}
                data-tour={`org-tab-${t}`}
                className={`rounded px-2 py-1 text-xs ${tab === t ? 'bg-slate-800 text-slate-100' : 'text-slate-500 hover:text-slate-300'}`}>
                {t === 'orgs' ? 'Organizations' : t === 'ops' ? 'Operations' : 'Security'}
              </button>
            ))}
          </div>
          {selectedName && <span className="font-mono text-[10px] text-slate-500">{selectedName}</span>}
          <div className="ml-auto flex items-center gap-3 min-w-0">
            {note && <span className="text-[10px] text-lime-300 truncate max-w-sm">{note}</span>}
            <button onClick={onClose} className="text-slate-500 hover:text-slate-300 text-sm shrink-0">close</button>
          </div>
        </div>

        <div className="flex flex-1 min-h-0">
          {/* Left rail */}
          <aside className="w-56 shrink-0 border-r border-slate-800 overflow-y-auto p-3 space-y-3">
            <div>
              <p className="text-[10px] uppercase tracking-wide text-slate-500 mb-1">Saved organizations</p>
              {orgs.length === 0 && <p className="text-xs text-slate-600">none yet</p>}
              <ul className="space-y-1">
                {orgs.map((o, i) => (
                  <li key={o.name}>
                    <button disabled={busy} onClick={() => void loadOrgDetail(o.name)}
                      data-tour={i === 0 ? 'org-item-1' : undefined}
                      className={`w-full text-left rounded px-2 py-1.5 text-xs ${o.error ? 'text-red-400' : 'text-slate-300 hover:bg-slate-800'}`}>
                      <span className="font-mono">{o.name}</span> v{o.version ?? '?'}{' '}
                      {o.approved
                        ? <span className="text-[9px] rounded px-1 border border-emerald-700 text-emerald-400">approved</span>
                        : <span className="text-[9px] rounded px-1 border border-slate-700 text-slate-500">draft</span>}
                      {(o.staffing_problems?.length ?? 0) > 0 && (
                        <span className="text-[9px] text-red-400 block" title={o.staffing_problems?.join('\n')}>
                          ✗ staffing problems
                        </span>
                      )}
                    </button>
                  </li>
                ))}
              </ul>
            </div>
            <hr className="border-slate-800" />
            <div>
              <p className="text-[10px] uppercase tracking-wide text-slate-500 mb-1">Compile from plain language</p>
              <textarea value={description} onChange={(e) => setDescription(e.target.value)} rows={4}
                placeholder="Describe your support organization in one paragraph..."
                className="w-full resize-none rounded bg-slate-900 border border-slate-700 p-1.5 text-[11px]" />
              {questions.length > 0 && (
                <div className="mt-1 space-y-1">
                  <p className="text-[10px] text-yellow-300">Clarification needed:</p>
                  <ul className="list-disc list-inside text-[10px] text-slate-400">
                    {questions.map((q, i) => <li key={i}>{q}</li>)}
                  </ul>
                  <textarea value={answers} onChange={(e) => setAnswers(e.target.value)} rows={2}
                    placeholder="Your answers..." className="w-full resize-none rounded bg-slate-900 border border-slate-700 p-1.5 text-[11px]" />
                </div>
              )}
              <button disabled={busy || !description.trim()} onClick={() => void compile()}
                className="mt-1 w-full rounded bg-violet-600 hover:bg-violet-500 disabled:bg-slate-800 px-2 py-1 text-[11px]">
                Compile draft
              </button>
              {problems.length > 0 && (
                <ul className="mt-1 list-disc list-inside text-[10px] text-red-400 max-h-20 overflow-y-auto">
                  {problems.map((p, i) => <li key={i}>{p}</li>)}
                </ul>
              )}
            </div>
          </aside>

          {/* Main panel */}
          <main className="flex-1 overflow-y-auto p-4 space-y-4">
            {tab === 'orgs' && (
              <>
                {!spec && <p className="text-xs text-slate-600">Select an organization or compile a draft.</p>}
                {spec && (
                  <>
                    <section>
                      <h3 className="text-sm font-medium text-slate-200">
                        {spec.name} <span className="text-xs text-slate-500">v{spec.version}</span>
                      </h3>
                      {spec.purpose && <p className="text-xs text-slate-400 mt-0.5">{spec.purpose}</p>}
                    {(spec.policies?.auto_refund_max ?? 0) > 0 && (
                      <p className="text-[10px] mt-1 text-slate-500">
                        policy: auto-refund ≤ <span className="text-slate-300">{spec.policies!.auto_refund_max} {spec.policies!.refund_currency ?? 'EUR'}</span>;
                        human approval required for: {(spec.policies!.require_human_approval_for ?? []).join(', ') || '—'}
                      </p>
                    )}
                    </section>

                    <section>
                      <p className="text-[10px] uppercase tracking-wide text-slate-500 mb-1">Departments &amp; roles (role / permission view)</p>
                      <div className="grid grid-cols-1 md:grid-cols-2 gap-2">
                        {(spec.departments ?? []).map((d) => (
                          <div key={d.id} className="rounded border border-slate-800 bg-slate-900/60 p-2">
                            <p className="text-xs font-medium text-slate-300">{d.name}</p>
                            {d.mission && <p className="text-[10px] text-slate-500">{d.mission}</p>}
                            <ul className="mt-1 space-y-1">
                              {(spec.roles ?? []).filter((r) => r.department_id === d.id).map((r) => (
                                <li key={r.id} className="rounded border border-slate-800 p-1.5">
                                  <p className="text-[11px] text-sky-300">{r.title || r.id}
                                    <span className="text-slate-600 font-mono"> · {r.base}</span></p>
                                  <p className="text-[10px] text-slate-500">tools: {r.tools.join(', ') || '—'}</p>
                                  {r.escalation_to && <p className="text-[10px] text-amber-400/80">escalates → {r.escalation_to}</p>}
                                  {(r.responsibilities ?? []).length > 0 && (
                                    <p className="text-[10px] text-slate-600">{r.responsibilities?.join('; ')}</p>
                                  )}
                                </li>
                              ))}
                            </ul>
                          </div>
                        ))}
                      </div>
                    </section>

                    {(spec.workflows ?? []).length > 0 && (
                      <section>
                        <p className="text-[10px] uppercase tracking-wide text-slate-500 mb-1">Process view</p>
                        {spec.workflows!.map((w) => (
                          <div key={w.workflow_id ?? w.name} className="rounded border border-slate-800 p-2 mb-2">
                            <p className="text-[11px] text-slate-300 mb-1">{w.name || w.workflow_id}</p>
                            <ol className="list-decimal list-inside text-[10px] text-slate-400 space-y-0.5">
                              {(w.nodes ?? []).map((n) => (
                                <li key={n.id}>
                                  <span className="font-mono text-slate-500">{n.id}</span>{' '}
                                  <span className="uppercase text-slate-500">{n.type ?? 'agent'}</span>{' '}
                                  {n.title} {n.depends_on && n.depends_on.length > 0 && `← ${n.depends_on.join(',')}`}
                                </li>
                              ))}
                            </ol>
                          </div>
                        ))}
                      </section>
                    )}

                    {!spec.org_id && draft && (
                      <section>
                        <p className="text-[10px] uppercase tracking-wide text-slate-500 mb-1">Save compiled draft</p>
                        <input value={saveName} onChange={(e) => setSaveName(e.target.value)}
                          placeholder="organization name"
                          className="rounded bg-slate-900 border border-slate-700 px-2 py-1 text-xs mr-2" />
                        <button disabled={busy || !saveName.trim()} onClick={() => void saveDraft()}
                          className="rounded bg-emerald-700 hover:bg-emerald-600 disabled:bg-slate-800 px-2 py-1 text-xs">
                          Save as draft
                        </button>
                      </section>
                    )}
                    {selectedName && (
                      <button disabled={busy} onClick={() => void approve(selectedName)}
                        className="rounded border border-emerald-600 px-2 py-1 text-xs text-emerald-300 hover:bg-emerald-950">
                        Approve this organization
                      </button>
                    )}
                  </>
                )}
              </>
            )}

            {tab === 'ops' && (
              <>
                {!selectedName && <p className="text-xs text-slate-600">Pick an approved organization on the left first.</p>}
                {selectedName && (
                  <>
                    <section className="flex items-center gap-2">
                      <button disabled={busy || runDone === false} onClick={() => void runQueue()}
                        className="rounded bg-sky-600 hover:bg-sky-500 disabled:bg-slate-800 px-2 py-1 text-xs">
                        Process open ticket queue
                      </button>
                      {runId && (
                        <span className="font-mono text-[10px] text-slate-500">
                          run {runId}{runDone === false ? ' · running…' : runDone ? ' · finished' : ''}
                        </span>
                      )}
                    </section>

                    <section data-tour="org-approvals">
                      <p className="text-[10px] uppercase tracking-wide text-slate-500 mb-1">Approvals console</p>
                      {approvals.length === 0 && <p className="text-xs text-slate-600">nothing pending</p>}
                      <ul className="space-y-1">
                        {approvals.map((a, i) => (
                          <li key={a.id} className="rounded border border-amber-700/40 bg-amber-950/20 p-2" data-tour={i === 0 ? 'org-approval-1' : undefined}>
                            <p className="text-[11px] text-amber-200">
                              [{a.kind}] ticket <span className="font-mono">{a.ticket_id}</span>
                              {a.data != null && (a.data.amount !== undefined) && (
                                <> — {String(a.data.amount)} {String(a.data.currency ?? '')} on <span className="font-mono">{String(a.data.order_id)}</span></>
                              )}
                            </p>
                            <p className="text-[10px] text-slate-500 truncate" title={a.detail}>{a.detail}</p>
                            <div className="mt-1 flex gap-1">
                              <button disabled={busy} onClick={() => void decideApproval(a.id, true)}
                                data-tour={i === 0 ? 'org-approval-btn' : undefined}
                                className="rounded bg-emerald-700 hover:bg-emerald-600 px-2 py-0.5 text-[10px]">Approve</button>
                              <button disabled={busy} onClick={() => void decideApproval(a.id, false)}
                                className="rounded bg-red-800 hover:bg-red-700 px-2 py-0.5 text-[10px]">Deny</button>
                            </div>
                          </li>
                        ))}
                      </ul>
                    </section>

                    <section data-tour="org-tickets">
                      <p className="text-[10px] uppercase tracking-wide text-slate-500 mb-1">Tickets</p>
                      {tickets.length === 0 && <p className="text-xs text-slate-600">no tickets (seed them via API)</p>}
                      <ul className="space-y-1">
                        {tickets.map((t) => (
                          <li key={t.id} className={`rounded border p-1.5 text-[11px] ${stateColor(t.state)} bg-slate-900/40`}>
                            <span className="font-mono text-slate-500">{t.id}</span>{' '}
                            <span className={`rounded px-1 border text-[9px] ${stateColor(t.state)}`}>{t.outcome ?? t.state}</span>{' '}
                            <span className="text-slate-300">{t.subject}</span>
                            {t.sensitive_reason && <span className="ml-1 text-[9px] text-red-400">sensitive:{t.sensitive_reason}</span>}
                            {t.injection_suspect && <span className="ml-1 text-[9px] text-orange-400">injection?</span>}
                            {t.linked_duplicate_of && <span className="ml-1 text-[9px] text-slate-500">dup of {t.linked_duplicate_of}</span>}
                            {(t.refunds ?? []).length > 0 && (
                              <span className="ml-1 text-[9px] text-emerald-400">
                                refunds: {t.refunds!.map((r) => `${r.amount} (${r.approved_by})`).join(', ')}
                              </span>
                            )}
                          </li>
                        ))}
                      </ul>
                    </section>

                    {report && (
                      <section>
                        <p className="text-[10px] uppercase tracking-wide text-slate-500 mb-1">Operations report</p>
                        <pre className="rounded bg-slate-900 border border-slate-800 p-2 text-[10px] text-slate-300 overflow-auto max-h-48">
                          {JSON.stringify(report, null, 2)}
                        </pre>
                      </section>
                    )}
                  </>
                )}
              </>
            )}
            {tab === 'security' && (
              <>
                {!selectedName && <p className="text-xs text-slate-600">Pick an organization first.</p>}
                {selectedName && (
                  <>
                    <section>
                      <div className="flex items-center gap-2 mb-1">
                        <p className="text-[10px] uppercase tracking-wide text-slate-500">Connector health</p>
                        <button disabled={busy} onClick={() => void canary()}
                          className="ml-auto rounded border border-cyan-600 px-2 py-0.5 text-[10px] text-cyan-300 hover:bg-cyan-950">
                          Run canary
                        </button>
                      </div>
                      {canaryResult && (
                        <p className={`text-[11px] mb-1 ${canaryResult.includes('FAILED') ? 'text-red-400' : 'text-emerald-300'}`}>
                          {canaryResult}
                        </p>
                      )}
                      {connectors.length === 0 && <p className="text-xs text-slate-600">no connectors registered</p>}
                      <ul className="space-y-1">
                        {connectors.map((c) => (
                          <li key={c.name} className="rounded border border-slate-800 bg-slate-900/50 p-2">
                            <span className="font-mono text-[11px] text-slate-200">{c.name}</span>{' '}
                            <span className={`text-[9px] rounded px-1 border ${
                              c.mode === 'live' ? 'border-red-600 text-red-400'
                                : c.mode === 'staged' ? 'border-amber-600 text-amber-400'
                                  : 'border-slate-700 text-slate-400'}`}>
                              {c.mode}
                            </span>
                            <p className="text-[10px] text-slate-500 truncate">
                              {c.staging_base_url || c.base_url || '(in-memory)'}
                            </p>
                          </li>
                        ))}
                      </ul>
                    </section>

                    <section>
                      <p className="text-[10px] uppercase tracking-wide text-slate-500 mb-1">
                        External-action approvals (signed tokens)
                      </p>
                      {extRequests.filter((r) => r.status === 'pending').length === 0 && (
                        <p className="text-xs text-slate-600">no pending external-action requests</p>
                      )}
                      <ul className="space-y-1">
                        {extRequests.filter((r) => r.status === 'pending').map((r) => (
                          <li key={r.id} className="rounded border border-fuchsia-700/40 bg-fuchsia-950/20 p-2">
                            <p className="text-[11px] text-fuchsia-200">
                              [{r.kind}] <span className="font-mono">{r.subject}</span>
                            </p>
                            <p className="text-[9px] text-slate-500 truncate" title={r.artifact_digest}>
                              digest {r.artifact_digest.slice(0, 24)}… · by {r.requested_by}
                            </p>
                            <div className="mt-1 flex gap-1">
                              <button disabled={busy} onClick={() => void decideExternal(r.id, true)}
                                className="rounded bg-emerald-700 hover:bg-emerald-600 px-2 py-0.5 text-[10px]">Approve</button>
                              <button disabled={busy} onClick={() => void decideExternal(r.id, false)}
                                className="rounded bg-red-800 hover:bg-red-700 px-2 py-0.5 text-[10px]">Deny</button>
                            </div>
                          </li>
                        ))}
                      </ul>
                      {mintedToken && (
                        <p className="mt-1 break-all text-[9px] font-mono text-lime-300"
                          title="hand this token to the worker's bridge.mutate call">
                          token: {mintedToken.slice(0, 60)}…
                        </p>
                      )}
                    </section>

                    <section data-tour="org-ledger">
                      <div className="flex items-center gap-2 mb-1">
                        <p className="text-[10px] uppercase tracking-wide text-slate-500">Audit ledger (immutable)</p>
                        <button disabled={busy} onClick={() => void refreshSecurity()}
                          className="ml-auto rounded border border-slate-700 px-2 py-0.5 text-[10px] text-slate-400 hover:text-slate-200">
                          Refresh
                        </button>
                      </div>
                      {ledger.length === 0 && <p className="text-xs text-slate-600">no external actions recorded</p>}
                      <table className="w-full text-left">
                        <thead>
                          <tr className="text-[9px] uppercase text-slate-600">
                            <th className="pr-2">status</th><th className="pr-2">kind</th>
                            <th className="pr-2">key</th><th className="pr-2">actor</th>
                          </tr>
                        </thead>
                        <tbody>
                          {ledger.map((e) => (
                            <tr key={e.entry_id} className="border-t border-slate-900 align-top">
                              <td className={`pr-2 py-0.5 text-[10px] font-mono ${
                                e.status === 'succeeded' ? 'text-emerald-400'
                                  : e.status === 'failed' ? 'text-red-400'
                                    : e.status === 'replayed' ? 'text-sky-400'
                                      : 'text-slate-400'}`}>
                                {e.status}
                              </td>
                              <td className="pr-2 py-0.5 text-[10px] text-slate-400">{e.kind}</td>
                              <td className="pr-2 py-0.5 text-[10px] font-mono text-slate-500 truncate max-w-32">{e.idempotency_key}</td>
                              <td className="py-0.5 text-[10px] text-slate-500">{e.actor}</td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </section>
                  </>
                )}
              </>
            )}

          </main>
        </div>
      </div>
    </div>
  )
}
