import { useCallback, useEffect, useRef, useState } from 'react'
import OrganizationModal from './OrganizationModal'
import SkillsModal from './SkillsModal'
import WorkflowModal from './WorkflowModal'
import ModelsModal from './ModelsModal'
import AutonomyModal from './AutonomyModal'
import SettingsModal from './SettingsModal'
import { ClaudeLoginPrompt, withClaudeLogin } from './ClaudeLogin'
import { plainLanguageFor } from './plainLanguage'
import { TourHost, registerTourBridge, startTour } from './tour/engine'
import { TOURS } from './tour/tours'
import { api, buildSubtaskViews, isDemoMode, openRunSocket } from './api'
import { eventLine, fmtTime, type AgentEvent, type Metrics, type RunInfo } from './types'

function statusColor(status: RunInfo['status']): string {
  switch (status) {
    case 'running':
      return 'bg-amber-500/20 text-amber-300 border-amber-500/40'
    case 'pausing':
      return 'bg-orange-500/20 text-orange-300 border-orange-500/40'
    case 'paused':
      return 'bg-indigo-500/20 text-indigo-300 border-indigo-500/40'
    case 'awaiting_clarification':
      return 'bg-yellow-500/20 text-yellow-200 border-yellow-500/40'
    case 'awaiting_approval':
      return 'bg-fuchsia-500/20 text-fuchsia-300 border-fuchsia-500/40'
    case 'completed':
      return 'bg-emerald-500/20 text-emerald-300 border-emerald-500/40'
    case 'deploy_failed':
    case 'rejected':
    case 'cancelled':
    case 'failed':
      return 'bg-red-500/20 text-red-300 border-red-500/40'
    default:
      return 'bg-slate-500/20 text-slate-300 border-slate-500/40'
  }
}

function ControlButtons({
  runId,
  status,
  onChanged,
}: {
  runId: string
  status: RunInfo['status']
  onChanged: () => void
}) {
  const [busy, setBusy] = useState(false)
  const [note, setNote] = useState<string | null>(null)
  const act = async (action: 'pause' | 'resume' | 'cancel') => {
    setBusy(true)
    setNote(null)
    try {
      await api(`/api/runs/${runId}/${action}`, { method: 'POST', body: '{}' })
      onChanged()
    } catch (err) {
      setNote(err instanceof Error ? err.message : String(err))
    } finally {
      setBusy(false)
    }
  }
  if (!['running', 'pausing', 'paused'].includes(status)) return null
  return (
    <div className="ml-auto flex flex-col items-end gap-1">
      <div className="flex gap-2">
        {status === 'running' && (
          <button
            disabled={busy}
            onClick={() => void act('pause')}
            className="rounded border border-indigo-500/60 px-2 py-1 text-xs text-indigo-300 hover:bg-indigo-900/40"
          >
            Pause
          </button>
        )}
        {status === 'pausing' && (
          <button
            disabled
            className="rounded border border-orange-500/60 px-2 py-1 text-xs text-orange-300"
          >
            Pausing…
          </button>
        )}
        {status === 'paused' && (
          <button
            disabled={busy}
            onClick={() => void act('resume')}
            className="rounded bg-sky-600 hover:bg-sky-500 px-2 py-1 text-xs"
          >
            Resume
          </button>
        )}
        <button
          disabled={busy}
          onClick={() => void act('cancel')}
          className="rounded border border-red-500/60 px-2 py-1 text-xs text-red-300 hover:bg-red-900/40"
        >
          Cancel run
        </button>
      </div>
      {note && <p className="max-w-xs text-right text-[11px] text-red-400">{note}</p>}
    </div>
  )
}

async function sendDecision(runId: string, action: string, feedback = ''): Promise<string | null> {
  try {
    // A Claude run dropped its token when it parked here, and approve, reject
    // and improve all call the model again (learning, or another round), so
    // the server may ask for one.
    await withClaudeLogin((claude_token) =>
      api(`/api/runs/${runId}/decision`, {
        method: 'POST',
        body: JSON.stringify({ action, feedback, ...(claude_token ? { claude_token } : {}) }),
      }),
    )
    return null
  } catch (e) {
    return String(e)
  }
}

function ApprovalBar({
  runId,
  onDecided,
}: {
  runId: string
  onDecided: () => void
}) {
  const [feedback, setFeedback] = useState('')
  const [showFeedback, setShowFeedback] = useState(false)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')

  const act = async (action: string) => {
    setBusy(true)
    setError('')
    const err = await sendDecision(runId, action, feedback)
    setBusy(false)
    if (err) setError(err)
    else {
      setShowFeedback(false)
      setFeedback('')
      onDecided()
    }
  }

  return (
    <div className="border-b border-fuchsia-800/60 bg-fuchsia-950/30 px-4 py-3" data-tour="approval-bar">
      <div className="flex items-center gap-3">
        <span className="text-sm font-medium text-fuchsia-200">
          Human gate: review the work, then decide.
        </span>
        <div className="ml-auto flex gap-2">
          <button
            disabled={busy}
            onClick={() => void act('approve')}
            className="rounded-md bg-emerald-600 hover:bg-emerald-500 disabled:bg-slate-700 px-3 py-1.5 text-sm font-medium"
            data-tour="approve-btn"
          >
            Approve + deploy
          </button>
          <button
            disabled={busy}
            onClick={() => setShowFeedback((v) => !v)}
            className={`rounded-md px-3 py-1.5 text-sm font-medium ${
              showFeedback ? 'bg-amber-600 hover:bg-amber-500' : 'border border-amber-500/60 text-amber-300 hover:bg-amber-900/40'
            }`}
          >
            Request changes
          </button>
          <button
            disabled={busy}
            onClick={() => void act('reject')}
            className="rounded-md bg-red-700 hover:bg-red-600 disabled:bg-slate-700 px-3 py-1.5 text-sm font-medium"
          >
            Reject
          </button>
        </div>
      </div>
      {showFeedback && (
        <div className="mt-2">
          <textarea
            value={feedback}
            onChange={(e) => setFeedback(e.target.value)}
            rows={3}
            placeholder="Describe what should change... (routed back to the coders with their context)"
            className="w-full resize-none rounded-md bg-slate-900 border border-slate-700 p-2 text-sm focus:outline-none focus:border-amber-600"
          />
          <button
            disabled={busy || !feedback.trim()}
            onClick={() => void act('improve')}
            className="mt-1 rounded-md bg-amber-600 hover:bg-amber-500 disabled:bg-slate-700 disabled:text-slate-500 px-3 py-1.5 text-sm"
          >
            Send change request
          </button>
        </div>
      )}
      {error && <p className="text-xs text-red-400 mt-1">{error}</p>}
    </div>
  )
}

function WorkflowGateBar({ runId, nodeId, onResolved }: { runId: string; nodeId: string; onResolved: () => void }) {
  const [feedback, setFeedback] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')

  const decide = async (approved: boolean) => {
    setBusy(true)
    setError('')
    try {
      await api(`/api/runs/${runId}/gates/${encodeURIComponent(nodeId)}`, {
        method: 'POST',
        body: JSON.stringify({ approved, feedback }),
      })
      setFeedback('')
      onResolved()
    } catch (e) {
      setError(String(e))
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="border-b border-fuchsia-800/60 bg-violet-950/30 px-4 py-3">
      <div className="flex items-center gap-3">
        <span className="text-sm font-medium text-violet-200">
          Workflow gate <span className="font-mono text-xs">{nodeId}</span> is parked - decide to continue.
        </span>
        <div className="ml-auto flex gap-2">
          <button
            disabled={busy}
            onClick={() => void decide(true)}
            className="rounded-md bg-emerald-600 hover:bg-emerald-500 disabled:bg-slate-700 px-3 py-1.5 text-sm font-medium"
          >
            Approve
          </button>
          <button
            disabled={busy || !feedback.trim()}
            onClick={() => void decide(false)}
            className="rounded-md bg-red-700 hover:bg-red-600 disabled:bg-slate-700 px-3 py-1.5 text-sm font-medium"
          >
            Reject
          </button>
        </div>
      </div>
      <input
        value={feedback}
        onChange={(e) => setFeedback(e.target.value)}
        placeholder="optional decision note (required for reject)"
        className="mt-2 w-full rounded-md bg-slate-900 border border-slate-700 p-1.5 text-xs focus:outline-none focus:border-violet-600"
      />
      {error && <p className="text-xs text-red-400 mt-1">{error}</p>}
    </div>
  )
}

// WP-06: gated request -> approve -> execute flow, mirroring ApprovalBar's
// shape but calling the /api/repos/{owner}/{repo}/pulls/* endpoints.
function CreatePrPanel({ defaultTitle }: { defaultTitle: string }) {
  const [open, setOpen] = useState(false)
  const [owner, setOwner] = useState('')
  const [repo, setRepo] = useState('')
  const [title, setTitle] = useState(defaultTitle)
  const [head, setHead] = useState('')
  const [base, setBase] = useState('main')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [action, setAction] = useState<{ id: string; status: string; html_url?: string } | null>(null)

  const request = async () => {
    if (!owner.trim() || !repo.trim() || !head.trim()) return
    setBusy(true)
    setError('')
    try {
      const r = await api<{ id: string }>(`/api/repos/${owner}/${repo}/pulls/request`, {
        method: 'POST',
        body: JSON.stringify({ title, head, base, body: 'Opened by SIA after human approval of the run.' }),
      })
      setAction({ id: r.id, status: 'pending' })
    } catch (e) {
      setError(String(e))
    } finally {
      setBusy(false)
    }
  }

  const decide = async (approved: boolean) => {
    if (!action) return
    setBusy(true)
    setError('')
    try {
      await api(`/api/repos/${owner}/${repo}/pulls/requests/${action.id}/decision`, {
        method: 'POST',
        body: JSON.stringify({ approved }),
      })
      setAction({ ...action, status: approved ? 'approved' : 'denied' })
    } catch (e) {
      setError(String(e))
    } finally {
      setBusy(false)
    }
  }

  const execute = async () => {
    if (!action) return
    setBusy(true)
    setError('')
    try {
      const r = await api<{ result: { html_url: string } }>(
        `/api/repos/${owner}/${repo}/pulls/requests/${action.id}/execute`,
        { method: 'POST' },
      )
      setAction({ ...action, status: 'executed', html_url: r.result.html_url })
    } catch (e) {
      setError(String(e))
    } finally {
      setBusy(false)
    }
  }

  if (!open) {
    return (
      <div className="px-4 py-2 border-b border-slate-800">
        <button
          onClick={() => setOpen(true)}
          className="rounded border border-slate-700 hover:border-emerald-500 hover:text-emerald-300 px-2 py-1 text-xs text-slate-400"
        >
          Create Pull Request
        </button>
      </div>
    )
  }

  return (
    <div className="px-4 py-3 border-b border-slate-800 bg-slate-900/40 space-y-2">
      <div className="grid grid-cols-2 gap-2">
        <input placeholder="owner" value={owner} onChange={(e) => setOwner(e.target.value)}
          className="rounded bg-slate-950 border border-slate-700 px-2 py-1 text-xs text-slate-200" />
        <input placeholder="repo" value={repo} onChange={(e) => setRepo(e.target.value)}
          className="rounded bg-slate-950 border border-slate-700 px-2 py-1 text-xs text-slate-200" />
        <input placeholder="title" value={title} onChange={(e) => setTitle(e.target.value)}
          className="col-span-2 rounded bg-slate-950 border border-slate-700 px-2 py-1 text-xs text-slate-200" />
        <input placeholder="head branch" value={head} onChange={(e) => setHead(e.target.value)}
          className="rounded bg-slate-950 border border-slate-700 px-2 py-1 text-xs text-slate-200" />
        <input placeholder="base branch" value={base} onChange={(e) => setBase(e.target.value)}
          className="rounded bg-slate-950 border border-slate-700 px-2 py-1 text-xs text-slate-200" />
      </div>

      {!action && (
        <button disabled={busy || !owner.trim() || !repo.trim() || !head.trim()} onClick={() => void request()}
          className="rounded bg-emerald-700 hover:bg-emerald-600 disabled:bg-slate-800 px-3 py-1 text-xs">
          Request approval to open PR
        </button>
      )}
      {action && action.status === 'pending' && (
        <div className="flex gap-2">
          <button disabled={busy} onClick={() => void decide(true)}
            className="rounded bg-emerald-600 hover:bg-emerald-500 px-3 py-1 text-xs">Approve</button>
          <button disabled={busy} onClick={() => void decide(false)}
            className="rounded bg-red-700 hover:bg-red-600 px-3 py-1 text-xs">Deny</button>
        </div>
      )}
      {action && action.status === 'approved' && (
        <button disabled={busy} onClick={() => void execute()}
          className="rounded bg-sky-700 hover:bg-sky-600 px-3 py-1 text-xs">Open PR on GitHub</button>
      )}
      {action && action.status === 'executed' && action.html_url && (
        <a href={action.html_url} target="_blank" rel="noreferrer" className="text-xs text-sky-400 underline">
          PR opened — {action.html_url}
        </a>
      )}
      {action && action.status === 'denied' && <p className="text-xs text-slate-500">Denied.</p>}
      {error && <p className="text-xs text-red-400">{error}</p>}
    </div>
  )
}

function ClarificationBar({
  runId,
  questions,
  onAnswered,
}: {
  runId: string
  questions: string[]
  onAnswered: () => void
}) {
  const [answer, setAnswer] = useState('')
  const [busy, setBusy] = useState(false)

  const send = async () => {
    if (!answer.trim() || busy) return
    setBusy(true)
    try {
      await api(`/api/runs/${runId}/decision`, {
        method: 'POST',
        body: JSON.stringify({ action: 'clarify', feedback: answer }),
      })
      onAnswered()
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="border-b border-yellow-800/60 bg-yellow-950/30 px-4 py-3">
      <p className="text-sm font-medium text-yellow-200 mb-2">
        Planner needs clarification:
      </p>
      <ul className="list-disc list-inside text-xs text-slate-300 space-y-1 mb-2">
        {questions.map((q, i) => (
          <li key={i}>{q}</li>
        ))}
      </ul>
      <textarea
        value={answer}
        onChange={(e) => setAnswer(e.target.value)}
        rows={2}
        placeholder="Your answers (one per question, in order)"
        className="w-full resize-none rounded-md bg-slate-900 border border-slate-700 p-2 text-sm focus:outline-none focus:border-yellow-600"
      />
      <button
        disabled={busy || !answer.trim()}
        onClick={() => void send()}
        className="mt-1 rounded bg-yellow-600 hover:bg-yellow-500 disabled:bg-slate-700 px-3 py-1.5 text-xs"
      >
        Send answers
      </button>
    </div>
  )
}

function FileModal({ runId, path, onClose }: { runId: string; path: string; onClose: () => void }) {
  const [content, setContent] = useState<string>('loading...')
  useEffect(() => {
    api<{ content: string }>(`/api/runs/${runId}/file?path=${encodeURIComponent(path)}`)
      .then((r) => setContent(r.content))
      .catch((e) => setContent(`failed to load: ${e}`))
  }, [runId, path])
  return (
    <div className="fixed inset-0 bg-black/70 flex items-center justify-center z-50" onClick={onClose}>
      <div
        className="w-[80%] max-w-4xl max-h-[85vh] rounded-lg border border-slate-700 bg-slate-950 flex flex-col"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="flex items-center justify-between px-4 h-10 border-b border-slate-800">
          <span className="font-mono text-xs text-slate-400">{path}</span>
          <button onClick={onClose} className="text-slate-500 hover:text-slate-300">close</button>
        </div>
        <pre className="overflow-auto p-4 text-xs font-mono text-slate-300 whitespace-pre-wrap">{content}</pre>
      </div>
    </div>
  )
}

// WP-20: repository selection. repo_path has been accepted by POST /api/runs
// since Stage 2 but was never sent from here, so every repository run had to be
// driven by curl. Offered as a picker over the server's permitted roots rather
// than a free-text path box - you can only choose something already allowed,
// which makes the control and the convenience the same thing.
interface IngestRoot {
  root: string
  exists: boolean
  repositories: string[]
  error?: string
}

function NewTaskForm({ onCreated }: { onCreated: (runId: string) => void }) {
  const [goal, setGoal] = useState('')
  const [mode, setMode] = useState('auto')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [roots, setRoots] = useState<IngestRoot[] | null>(null)
  const [repoPath, setRepoPath] = useState('')

  useEffect(() => {
    void api<{ roots: IngestRoot[] }>('/api/settings/ingest-roots')
      .then((r) => setRoots(r.roots))
      .catch(() => setRoots([]))
  }, [])

  const choices = (roots ?? [])
    .filter((r) => r.exists)
    .flatMap((r) => r.repositories.map((name) => ({ label: name, path: `${r.root}/${name}` })))

  const submit = async () => {
    if (!goal.trim() || busy) return
    setBusy(true)
    setError('')
    try {
      const res = await withClaudeLogin((claude_token) =>
        api<{ run_id: string }>('/api/runs', {
          method: 'POST',
          body: JSON.stringify({
            goal,
            mode,
            repo_path: repoPath || null,
            ...(claude_token ? { claude_token } : {}),
          }),
        }),
      )
      setGoal('')
      onCreated(res.run_id)
    } catch (e) {
      setError(String(e))
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="p-3 border-b border-slate-800">
      <textarea
        value={goal}
        onChange={(e) => setGoal(e.target.value)}
        onKeyDown={(e) => {
          if (e.key === 'Enter' && !e.shiftKey) {
            e.preventDefault()
            void submit()
          }
        }}
        placeholder="Describe a coding task... (Enter to submit)"
        rows={3}
        data-tour="goal-input"
        className="w-full resize-none rounded-md bg-slate-900 border border-slate-700 p-2 text-sm text-slate-200 placeholder:text-slate-600 focus:outline-none focus:border-sky-600"
      />
      {error && <p className="text-xs text-red-400 mt-1">{error}</p>}
      <div className="mt-2">
        <select
          value={repoPath}
          onChange={(e) => setRepoPath(e.target.value)}
          className="w-full rounded-md bg-slate-900 border border-slate-700 px-2 py-1.5 text-xs text-slate-300"
          data-tour="goal-repo"
        >
          <option value="">no repository — start from an empty workspace</option>
          {choices.map((c) => (
            <option key={c.path} value={c.path}>{c.label}</option>
          ))}
        </select>
        {roots !== null && choices.length === 0 && (
          <p className="mt-1 text-[11px] text-amber-300">
            No repositories available. Add a directory to <span className="font-mono">ingest.allowed_roots</span>{' '}
            in config/settings.yaml — only permitted roots can be used.
          </p>
        )}
      </div>

      <div className="mt-2 flex gap-2">
        <select
          value={mode}
          onChange={(e) => setMode(e.target.value)}
          className="flex-1 rounded-md bg-slate-900 border border-slate-700 px-2 py-1.5 text-xs text-slate-300"
          data-tour="goal-mode"
        >
          <option value="auto">auto (default)</option>
          <option value="simple">simple (fast)</option>
          <option value="economy">economy</option>
          <option value="standard">standard</option>
          <option value="advanced">advanced</option>
        </select>
        <button
          onClick={() => void submit()}
          disabled={busy || !goal.trim()}
          className="flex-1 rounded-md bg-sky-600 hover:bg-sky-500 disabled:bg-slate-700 disabled:text-slate-500 py-1.5 text-xs font-medium"
          data-tour="goal-submit"
        >
          {busy ? 'Starting...' : 'Start run'}
        </button>
      </div>
    </div>
  )
}

function RunsList({
  runs,
  selected,
  onSelect,
}: {
  runs: RunInfo[]
  selected: string | null
  onSelect: (id: string) => void
}) {
  if (runs.length === 0) {
    return <p className="p-3 text-xs text-slate-600">No runs yet. Submit a task above.</p>
  }
  return (
    <ul className="overflow-y-auto" data-tour="runs-list">
      {runs.map((r) => (
        <li key={r.id} data-tour={r.id.startsWith('demo-') ? `run-item-${r.id}` : undefined}>
          <button
            onClick={() => onSelect(r.id)}
            className={`w-full text-left px-3 py-2 border-l-2 ${
              selected === r.id
                ? 'border-sky-500 bg-slate-800/60'
                : 'border-transparent hover:bg-slate-800/30'
            }`}
          >
            <div className="flex items-center justify-between gap-2">
              <span className="text-xs font-mono text-slate-500">{r.id}</span>
              <span className={`rounded px-1.5 py-0.5 text-[10px] border ${statusColor(r.status)}`}>
                {r.status}
              </span>
            </div>
            <p className="text-sm text-slate-300 truncate">{r.goal}</p>
          </button>
        </li>
      ))}
    </ul>
  )
}

function TourPicker() {
  const [open, setOpen] = useState(false)
  const start = (id: string) => {
    setOpen(false)
    // every tour replays from a pristine story world
    void import('./demo/transport')
      .then((m) => m.resetDemoWorld())
      .catch(() => {})
      .finally(() => {
        const t = TOURS.find((x) => x.id === id)
        if (t) startTour(t)
      })
  }
  return (
    <div className="relative" data-tour="tour-button">
      <button
        onClick={() => setOpen((v) => !v)}
        className="rounded bg-sky-600 hover:bg-sky-500 px-2 py-1 text-xs font-medium"
      >
        ▶ Tour
      </button>
      {open && (
        <div className="absolute right-0 top-8 w-72 rounded-lg border border-sky-800 bg-slate-950/95 shadow-2xl p-2 z-[80]">
          {TOURS.map((t) => (
            <button
              key={t.id}
              onClick={() => start(t.id)}
              className="w-full text-left rounded px-2 py-1.5 hover:bg-sky-950"
            >
              <span className="text-xs font-medium text-sky-300">{t.id} · {t.title}</span>
              <p className="text-[10px] text-slate-500 leading-snug">{t.blurb}</p>
            </button>
          ))}
          <p className="px-2 pt-1 text-[9px] text-slate-600">
            demo story resets automatically on each start
          </p>
        </div>
      )}
    </div>
  )
}

function PlanPanel({ subtasks }: { subtasks: ReturnType<typeof buildSubtaskViews> }) {  if (subtasks.length === 0) return null
  return (
    <div className="flex gap-2 overflow-x-auto px-4 py-3 border-b border-slate-800" data-tour="plan-panel">
      {subtasks.map((s) => (
        <div key={s.id} className="min-w-52 rounded-lg border border-slate-800 bg-slate-900/60 p-3">
          <div className="flex items-center justify-between mb-1">
            <span className="font-mono text-[10px] text-slate-500">{s.id}</span>
            <div className="flex items-center gap-1">
              {(s.iterations ?? 0) > 0 && (
                <span className="text-[10px] rounded px-1.5 py-0.5 border border-slate-700 text-slate-400" title="test rounds">
                  x{s.iterations}
                </span>
              )}
              <span
                className={`text-[10px] rounded px-1.5 py-0.5 border ${
                  s.status === 'done'
                    ? 'text-emerald-300 border-emerald-500/40'
                    : s.status === 'fixing'
                      ? 'text-orange-300 border-orange-500/40 animate-pulse'
                      : s.status === 'running'
                        ? 'text-amber-300 border-amber-500/40 animate-pulse'
                        : 'text-slate-500 border-slate-700'
                }`}
              >
                {s.status}
              </span>
            </div>
          </div>
          <p className="text-xs text-slate-200">{s.title}</p>
          {s.summary && <p className="mt-1 text-[10px] text-slate-500 line-clamp-2">{s.summary}</p>}
        </div>
      ))}
    </div>
  )
}

// WP-03: latency signal - after a threshold, explain the wait instead of
// leaving a bare pulsing "agents working..." that reads as broken during
// Zen's free-tier 20-140s/call latency.
const SLOW_CALL_THRESHOLD_SECONDS = 8

function WaitingIndicator({ lastEventTs }: { lastEventTs: string | undefined }) {
  const [elapsed, setElapsed] = useState(0)

  useEffect(() => {
    if (!lastEventTs) return
    const startMs = new Date(lastEventTs).getTime()
    const tick = () => setElapsed(Math.max(0, Math.round((Date.now() - startMs) / 1000)))
    tick()
    const id = setInterval(tick, 1000)
    return () => clearInterval(id)
  }, [lastEventTs])

  if (elapsed < SLOW_CALL_THRESHOLD_SECONDS) {
    return <div className="text-slate-600 animate-pulse mt-1">agents working...</div>
  }
  return (
    <div className="text-slate-500 mt-1">
      agents working... still waiting on the model provider ({elapsed}s) — free-tier models
      can take up to ~2 minutes per call, this is expected
    </div>
  )
}

// WP-07: plain-language message by default for events that have one, with
// a per-row "technical details" toggle - never a raw stack trace up front,
// full technical view always one click away. Events with no plain-language
// mapping render exactly as before.
function EventRow({ e }: { e: AgentEvent }) {
  const [showDetails, setShowDetails] = useState(false)
  const line = eventLine(e)
  const plain = plainLanguageFor(e)

  if (!plain) {
    return (
      <div
        className="whitespace-pre-wrap break-all"
        data-tour={e.type === 'fix.proposed' ? 'fix-proposed-line' : undefined}
      >
        <span className="text-slate-600">[{fmtTime(e.ts)}]</span>{' '}
        <span className={`${line.cls} font-semibold`}>{line.label}</span>{' '}
        <span className="text-slate-400">{line.detail}</span>
      </div>
    )
  }

  return (
    <div className="whitespace-pre-wrap break-all">
      <span className="text-slate-600">[{fmtTime(e.ts)}]</span>{' '}
      <span className={line.cls}>{plain.message}</span>{' '}
      <button
        onClick={() => setShowDetails((v) => !v)}
        className="text-[10px] text-slate-600 hover:text-slate-400 underline"
      >
        {showDetails ? 'hide details' : 'technical details'}
      </button>
      {plain.suggestion && (
        <div className="text-[11px] text-slate-500 ml-4">→ {plain.suggestion}</div>
      )}
      {showDetails && (
        <div className="text-[11px] text-slate-500 ml-4">
          <span className={`${line.cls} font-semibold`}>{line.label}</span> {line.detail}
        </div>
      )}
    </div>
  )
}

export default function App() {
  const [runs, setRuns] = useState<RunInfo[]>([])
  const [selected, setSelected] = useState<string | null>(null)
  const [events, setEvents] = useState<AgentEvent[]>([])
  const [files, setFiles] = useState<string[]>([])
  const [fileOpen, setFileOpen] = useState<string | null>(null)
  const [gateOpen, setGateOpen] = useState(false)
  const [skillsOpen, setSkillsOpen] = useState(false)
  const [modelsOpen, setModelsOpen] = useState(false)
const [autonomyOpen, setAutonomyOpen] = useState(false)
  const [settingsOpen, setSettingsOpen] = useState(false)
  const [workflowsOpen, setWorkflowsOpen] = useState(false)
  const [orgsOpen, setOrgsOpen] = useState(false)
  const [metrics, setMetrics] = useState<Metrics | null>(null)
  const [clarifyQuestions, setClarifyQuestions] = useState<string[] | null>(null)
  const wsRef = useRef<WebSocket | null>(null)
  const feedRef = useRef<HTMLDivElement>(null)

  const refreshRuns = useCallback(() => {
    void api<RunInfo[]>('/api/runs').then(setRuns).catch(() => {})
  }, [])

  useEffect(() => {
    refreshRuns()
    const t = setInterval(refreshRuns, 4000)
    const m = setInterval(() => {
      void api<Metrics>('/api/metrics').then(setMetrics).catch(() => {})
    }, 15000)
    void api<Metrics>('/api/metrics').then(setMetrics).catch(() => {})
    return () => {
      clearInterval(t)
      clearInterval(m)
    }
  }, [refreshRuns])

  useEffect(() => () => wsRef.current?.close(), [])

  useEffect(() => {
    feedRef.current?.scrollTo({ top: feedRef.current.scrollHeight })
  }, [events])

  const openRun = useCallback(async (runId: string) => {
    setSelected(runId)
    setFiles([])
    wsRef.current?.close()
    let latestSeq = 0
    try {
      const data = await api<RunInfo & { events: AgentEvent[] }>(`/api/runs/${runId}`)
      latestSeq = data.events.reduce((m, e) => Math.max(m, e.seq ?? 0), 0)
      setEvents(data.events)
    } catch {
      setEvents([])
    }

    const seen = new Set<number>()
    const ws = await openRunSocket(runId, (e) => {
      if (e.seq <= latestSeq && !seen.has(e.seq)) {
        // replayed frames we already have from REST snapshot are skipped server-side,
        // but guard anyway
        if (seen.has(e.seq)) return
      }
      seen.add(e.seq)
      setEvents((prev) => [...prev.filter((p) => p.seq !== e.seq), e])
      if (e.type === 'subtask.completed') {
        void api<{ files: string[] }>(`/api/runs/${runId}/files`).then((r) => setFiles(r.files)).catch(() => {})
      }
      if (e.type === 'approval.requested') {
        setGateOpen(true)
        void api<{ files: string[] }>(`/api/runs/${runId}/files`).then((r) => setFiles(r.files)).catch(() => {})
        refreshRuns()
      }
      if (e.type === 'clarification.requested') {
        setClarifyQuestions((e.questions as string[] | undefined) ?? [])
        refreshRuns()
      }
      if (e.type === 'clarification.answered') {
        setClarifyQuestions(null)
      }
      if (e.type === 'approval.received' || e.type === 'run.finished') {
        setGateOpen(false)
        setClarifyQuestions(null)
        refreshRuns()
      }
    })
    wsRef.current = ws

    void api<{ files: string[] }>(`/api/runs/${runId}/files`).then((r) => setFiles(r.files)).catch(() => {})
    refreshRuns()
  }, [refreshRuns])

  // Tour bridge (docs/DEMO_TOUR_PLAN.md §2): lets tour steps open the real
  // consoles instead of poking the DOM. openModal is an EXCLUSIVE set - the
  // target opens, others close - with no close/reopen flash when staying.
  useEffect(() => {
    registerTourBridge({
      openModal: (name) => {
        const map: Record<string, (v: boolean) => void> = {
          orgs: setOrgsOpen,
          workflows: setWorkflowsOpen,
          skills: setSkillsOpen,
          models: setModelsOpen,
          autonomy: setAutonomyOpen,
        }
        for (const [n, set] of Object.entries(map)) set(n === name)
      },
      closeModals: () => {
        setOrgsOpen(false)
        setWorkflowsOpen(false)
        setSkillsOpen(false)
        setModelsOpen(false)
        setAutonomyOpen(false)
      },
    })
    return () => registerTourBridge(null)
  }, [])

  const subtasks = buildSubtaskViews(events)
  const finished = events.some((e) => e.type === 'run.finished')
  // Stage 4: a human_gate node parks the scheduler mid-run until decided.
  const pendingGateNodeId = (() => {
    let pending: string | null = null
    for (const e of events) {
      if (e.type === 'workflow.gate_waiting') pending = String(e.node_id ?? '')
      else if (e.type === 'workflow.gate_resolved') pending = null
      else if (e.type === 'run.finished' || e.type === 'workflow.cancelled') {
        pending = null
        break
      }
    }
    return pending
  })()

  return (
    <div className="h-screen flex flex-col bg-slate-950 text-slate-200">
      <header className="flex items-center gap-3 px-4 h-12 border-b border-slate-800 shrink-0">
        <h1 className="font-semibold tracking-tight">SIA</h1>
        <span className="text-xs text-slate-500">self-improving agents</span>
        {metrics && (
          <span className="hidden md:flex items-center gap-3 ml-4 text-[10px] font-mono text-slate-500">
            <span>runs: {metrics.total_runs}</span>
            <span className="text-emerald-500/80">done: {metrics.by_status['completed'] ?? 0}</span>
            <span>avg: {Math.round(metrics.avg_duration_seconds)}s</span>
            <span>fixes: {metrics.fix_proposals_total}</span>
          </span>
        )}
        <div className="ml-auto flex items-center gap-3">
          {isDemoMode() && TOURS.length > 0 && (
            <TourPicker />
          )}
          <button
            onClick={() => setOrgsOpen(true)}
            className="rounded border border-slate-700 hover:border-emerald-500 hover:text-emerald-300 px-2 py-1 text-xs text-slate-400"
            data-tour="nav-orgs"
          >
            Organizations
          </button>
          <button
            onClick={() => setWorkflowsOpen(true)}
            className="rounded border border-slate-700 hover:border-violet-500 hover:text-violet-300 px-2 py-1 text-xs text-slate-400"
          >
            Workflows
          </button>
          <button
            onClick={() => setSkillsOpen(true)}
            className="rounded border border-slate-700 hover:border-lime-600 hover:text-lime-300 px-2 py-1 text-xs text-slate-400"
          >
            Skills
          </button>
          <button
            onClick={() => setModelsOpen(true)}
            className="rounded border border-slate-700 hover:border-cyan-500 hover:text-cyan-300 px-2 py-1 text-xs text-slate-400"
          >
            Models
          </button>
          <button
            onClick={() => setAutonomyOpen(true)}
            className="rounded border border-slate-700 hover:border-orange-500 hover:text-orange-300 px-2 py-1 text-xs text-slate-400"
          >
            Autonomy
          </button>
          <button
            onClick={() => setSettingsOpen(true)}
            className="rounded border border-slate-700 hover:border-teal-500 hover:text-teal-300 px-2 py-1 text-xs text-slate-400"
          >
            Settings
          </button>
          <span className="font-mono text-[10px] text-slate-600">
            {runs.filter((r) => r.status === 'running').length} running ·{' '}
            {runs.filter((r) => r.status === 'awaiting_approval').length} awaiting review
          </span>
        </div>
      </header>

      <div className="flex flex-1 min-h-0">
        {/* Sidebar */}
        <aside className="w-80 shrink-0 border-r border-slate-800 flex flex-col min-h-0">
          <NewTaskForm onCreated={(id) => void openRun(id)} />
          <RunsList runs={runs} selected={selected} onSelect={(id) => void openRun(id)} />
        </aside>

        {/* Main */}
        <main className="flex-1 flex flex-col min-h-0">
          {!selected ? (
            <div className="flex-1 grid place-items-center text-slate-600 text-sm">
              Submit a task or pick a run to watch agents work live.
            </div>
          ) : (
            <>
              <div className="px-4 py-2 border-b border-slate-800 flex items-center gap-3">
                <span className="font-mono text-xs text-slate-500">{selected}</span>
                {(() => {
                  const st = runs.find((r) => r.id === selected)?.status
                  return (
                    <span
                      className={`rounded px-1.5 py-0.5 text-[10px] border ${statusColor(st ?? 'created')}`}
                      data-tour="run-status-badge"
                    >
                      {st ?? 'created'}
                    </span>
                  )
                })()}
                <ControlButtons
                  runId={selected}
                  status={runs.find((r) => r.id === selected)?.status ?? 'created'}
                  onChanged={refreshRuns}
                />
              </div>

              {gateOpen && (
                <ApprovalBar
                  runId={selected}
                  onDecided={() => {
                    refreshRuns()
                    // keep the WS open - deploy/finish events still stream
                  }}
                />
              )}

              {pendingGateNodeId && selected && (
                <WorkflowGateBar
                  runId={selected}
                  nodeId={pendingGateNodeId}
                  onResolved={refreshRuns}
                />
              )}

              {files.length > 0 && (
                <div className="px-4 py-2 border-b border-slate-800 flex flex-wrap gap-1.5 items-center">
                  <span className="text-xs text-slate-500 mr-1">workspace:</span>
                  {files.map((f) => (
                    <button
                      key={f}
                      onClick={() => setFileOpen(f)}
                      className="font-mono text-[11px] rounded border border-slate-700 bg-slate-900 hover:border-sky-600 hover:text-sky-300 px-2 py-0.5 text-slate-300"
                    >
                      {f}
                    </button>
                  ))}
                </div>
              )}

              {files.length > 0 && runs.find((r) => r.id === selected)?.status === 'completed' && (
                <CreatePrPanel defaultTitle={runs.find((r) => r.id === selected)?.goal ?? ''} />
              )}

              <PlanPanel subtasks={subtasks} />

              <div ref={feedRef} className="flex-1 overflow-y-auto p-4 font-mono text-xs leading-relaxed" data-tour="feed-panel">
                {events.map((e) => (
                  <EventRow key={`${e.seq}-${e.ts}`} e={e} />
                ))}
                {!finished && events.length > 0 && !gateOpen && (
                  <WaitingIndicator lastEventTs={events[events.length - 1]?.ts} />
                )}
              {clarifyQuestions && (
                <ClarificationBar
                  runId={selected}
                  questions={clarifyQuestions}
                  onAnswered={() => {
                    setClarifyQuestions(null)
                    refreshRuns()
                  }}
                />
              )}

              {gateOpen && (
                  <div className="text-fuchsia-400 animate-pulse mt-1">waiting for your decision...</div>
                )}
              </div>
            </>
          )}
        </main>
      </div>

      {fileOpen && selected && (
        <FileModal runId={selected} path={fileOpen} onClose={() => setFileOpen(null)} />
      )}
      {skillsOpen && <SkillsModal onClose={() => setSkillsOpen(false)} />}
      {modelsOpen && <ModelsModal onClose={() => setModelsOpen(false)} />}
      {autonomyOpen && <AutonomyModal onClose={() => setAutonomyOpen(false)} />}
      {settingsOpen && <SettingsModal onClose={() => setSettingsOpen(false)} />}
      <ClaudeLoginPrompt />
      {orgsOpen && <OrganizationModal onClose={() => setOrgsOpen(false)} />}
      {workflowsOpen && (
        <WorkflowModal
          onClose={() => setWorkflowsOpen(false)}
          onRunStarted={(id) => {
            setWorkflowsOpen(false)
            void openRun(id)
          }}
        />
      )}
      <TourHost />
    </div>
  )
}
