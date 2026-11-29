export interface RunInfo {
  id: string
  goal: string
  status:
    | 'created'
    | 'running'
    | 'pausing'
    | 'paused'
    | 'awaiting_approval'
    | 'awaiting_clarification'
    | 'completed'
    | 'deploy_failed'
    | 'cancelled'
    | 'rejected'
    | 'failed'
  created_at: string
  updated_at: string
}

export interface AgentEvent {
  seq: number
  ts: string
  type: string
  [key: string]: unknown
}

export interface SubtaskView {
  id: string
  title: string
  criteria: string[]
  status: 'pending' | 'running' | 'fixing' | 'done'
  summary?: string
  iterations?: number
}

export const TERMINAL_EVENTS = new Set(['run.finished'])

export interface SkillEntry {
  name: string
  role: string
  tags: string[]
  file: string
  source_run: string
  created: string
  content?: string
}

export interface ProposedSkill {
  action: string
  existing_name: string
  name: string
  role: string
  tags: string[]
  content: string
}

export interface SkillProposal {
  id: string
  run_id: string
  status: string
  rationale: string
  skills: ProposedSkill[]
}

export interface Metrics {
  total_runs: number
  by_status: Record<string, number>
  avg_duration_seconds: number
  fix_proposals_total: number
}

export function fmtTime(iso: string): string {
  return iso.slice(11, 19)
}

export function eventLine(e: AgentEvent): { label: string; detail: string; cls: string } {
  const t = e.type
  if (t === 'run.created') return { label: t, detail: String(e.goal ?? ''), cls: 'text-sky-400' }
  if (t === 'sandbox.ready') return { label: t, detail: String(e.mode ?? ''), cls: 'text-slate-400' }
  if (t === 'sandbox.prepared') {
    const pip = e.pip_exit
    return { label: t, detail: pip === 0 || pip === '0' ? 'test runner ready' : `pip exit: ${String(pip)}`, cls: 'text-slate-400' }
  }
  if (t === 'plan.created') {
    const n = e.subtask_count ?? '?'
    return { label: t, detail: `plan with ${n} subtask(s)`, cls: 'text-violet-400' }
  }
  if (t === 'subtask.started') return { label: t, detail: `[${e.subtask_id}] ${e.title}`, cls: 'text-amber-300' }
  if (t === 'subtask.completed')
    return { label: t, detail: `[${e.subtask_id}] ${e.summary}`, cls: 'text-emerald-400' }
  if (t === 'agent.action') {
    const tool = e.tool as { name?: string } | null
    const thought = String(e.thought ?? '')
    const what = tool?.name ? `${tool.name}()` : e.done ? 'DONE' : ''
    return {
      label: `${e.agent} #${e.step}`,
      detail: [thought, what].filter(Boolean).join(' - '),
      cls: e.done ? 'text-emerald-300' : 'text-slate-300',
    }
  }
  if (t === 'tool.result') {
    const ok = e.ok !== false
    const detail = !ok
      ? e.denial
        ? `${e.tool} DENIED: ${e.denial}`
        : e.timed_out
          ? `${e.tool} TIMED OUT after ${e.duration_ms ?? '?'}ms`
          : `${e.tool} FAILED (exit ${e.exit_code ?? '?'})${e.error ? `: ${String(e.error).slice(0, 200)}` : ''}`
      : `${e.tool} ok`
    return { label: t, detail, cls: ok ? 'text-slate-500' : 'text-red-400' }
  }
  if (t === 'test.started') return { label: t, detail: `[${e.subtask_id}] round ${e.iteration}`, cls: 'text-cyan-300' }
  if (t === 'test.completed') {
    const passed = Boolean(e.passed)
    return {
      label: t,
      detail: `round ${e.iteration}: ${passed ? 'PASSED' : 'FAILED'}${e.bug_count ? ` (${e.bug_count} bug(s))` : ''} - ${e.summary}`,
      cls: passed ? 'text-emerald-400' : 'text-red-400',
    }
  }
  if (t === 'bug.found') {
    const bugs = (e.bugs as Array<{ title?: string }> | undefined) ?? []
    return {
      label: `${t} (${e.source ?? 'tester'})`,
      detail: `[${e.subtask_id}] ${bugs.map((b) => b.title).join('; ') || 'unspecified'}`,
      cls: 'text-red-400',
    }
  }
  if (t === 'fix.proposed')
    return { label: t, detail: `round ${e.iteration}: ${e.root_cause}`, cls: 'text-orange-300' }
  if (t === 'fix.applied')
    return { label: t, detail: `round ${e.iteration}: coder resumed - ${e.summary}`, cls: 'text-sky-300' }
  if (t === 'verification.completed') {
    const passed = Boolean(e.passed)
    const failures = (e.failures as string[] | undefined) ?? []
    return {
      label: t,
      detail: passed ? 'verifier accepted the work' : `verifier rejected: ${failures.join('; ')}`,
      cls: passed ? 'text-emerald-400' : 'text-red-400',
    }
  }
  if (t === 'approval.requested')
    return {
      label: t,
      detail: `round ${e.round}: waiting for human review (${(e.files as string[] | undefined)?.length ?? 0} file(s))`,
      cls: 'text-fuchsia-400',
    }
  if (t === 'approval.received') {
    const fb = String(e.feedback ?? '')
    return {
      label: t,
      detail: `human decision: ${e.action}${fb ? ` - "${fb}"` : ''}`,
      cls: e.action === 'approve' ? 'text-emerald-400' : e.action === 'reject' ? 'text-red-400' : 'text-amber-300',
    }
  }
  if (t === 'improvement.started')
    return { label: t, detail: `round ${e.round}: routing feedback to coders - ${e.feedback}`, cls: 'text-amber-300' }
  if (t === 'approval.exhausted')
    return { label: t, detail: 'change-request rounds exhausted', cls: 'text-red-400' }
  if (t === 'deploy.started') return { label: t, detail: `mode: ${e.mode}`, cls: 'text-cyan-300' }
  if (t === 'deploy.completed')
    return { label: t, detail: `[${e.mode}] ${e.ok ? 'OK' : 'FAILED'} - ${e.message}`, cls: e.ok ? 'text-emerald-400' : 'text-red-400' }
  if (t === 'deploy.failed') return { label: t, detail: String(e.error ?? ''), cls: 'text-red-400' }
  if (t === 'skill.proposed')
    return {
      label: t,
      detail: `proposal ${e.proposal_id} - ${(e.names as string[] | undefined)?.join(', ')}`,
      cls: 'text-lime-300',
    }
  if (t === 'skill.none')
    return { label: t, detail: String(e.rationale ?? ''), cls: 'text-slate-500' }
  if (t === 'run.paused') return { label: t, detail: String(e.reason ?? ''), cls: 'text-indigo-300' }
  if (t === 'run.resumed') return { label: t, detail: 'continuing', cls: 'text-sky-300' }
  if (t === 'run.cancelled') return { label: t, detail: String(e.reason ?? ''), cls: 'text-red-400' }
  if (t === 'repo.loaded') return { label: t, detail: `${e.source} (${e.files_copied} files)`, cls: 'text-teal-300' }
  if (t === 'repo.baseline')
    return {
      label: t,
      detail: `baseline commit ${String(e.commit ?? '?').slice(0, 8)}`,
      cls: 'text-teal-300',
    }
  if (t === 'patch.generated' || (t === 'approval.requested' && e.patch)) {
    const patch = (e.patch ?? {}) as { empty?: boolean; path?: string }
    return {
      label: t === 'patch.generated' ? t : 'patch attached',
      detail: patch.empty ? '(no changes vs baseline)' : String(patch.path ?? ''),
      cls: 'text-cyan-300',
    }
  }
  if (t === 'llm.attempt_started')
    return {
      label: t,
      detail: `${e.provider}/${e.model} in flight (attempt ${e.attempt}, deadline ${e.deadline_seconds}s)`,
      cls: 'text-slate-600',
    }
  if (t === 'llm.call')
    return {
      label: t,
      detail: `${e.provider}/${e.model} responded in ${e.latency_ms}ms (${e.total_tokens ?? e.prompt_tokens}+${e.completion_tokens} tok)`,
      cls: 'text-slate-500',
    }
  if (t === 'llm.retry')
    return {
      label: t,
      detail: `attempt ${e.attempt} failed (${e.error_class}): ${e.error}`,
      cls: 'text-orange-300',
    }
  if (t === 'llm.parse_failure')
    return { label: t, detail: `${e.schema} attempt ${e.attempt}: ${e.error}`, cls: 'text-orange-400' }
  if (t === 'llm.structured_ok')
    return { label: t, detail: `${e.schema} parsed on attempt ${e.attempt}`, cls: 'text-slate-500' }
  if (t === 'clarification.requested')
    return {
      label: t,
      detail: (e.questions as string[] | undefined)?.join(' | ') ?? 'planner has questions',
      cls: 'text-yellow-300',
    }
  if (t === 'clarification.answered')
    return { label: t, detail: String(e.answers ?? ''), cls: 'text-emerald-300' }
  if (t === 'watchdog.triggered')
    return { label: t, detail: String(e.reason ?? ''), cls: 'text-red-300' }
  if (t === 'workflow.loaded')
    return { label: t, detail: `${e.workflow_id} (${e.node_count} nodes) - scheduler-driven run`, cls: 'text-violet-400' }
  if (t === 'workflow.node_started')
    return {
      label: t,
      detail: `[${e.node_id}] ${e.title ?? ''}${e.node_type && e.node_type !== 'agent' ? ` (${e.node_type})` : ''}${e.lane ? ` lane:${e.lane}` : ''}`,
      cls: 'text-amber-300',
    }
  if (t === 'workflow.node_finished') {
    const ok = e.status === 'completed'
    return { label: t, detail: `[${e.node_id}] ${e.status}${e.error ? ` - ${e.error}` : e.summary ? ` - ${e.summary}` : ''}`, cls: ok ? 'text-emerald-400' : 'text-red-400' }
  }
  if (t === 'workflow.skipped')
    return { label: t, detail: `[${e.node_id}] ${e.reason ?? 'contained'}`, cls: 'text-slate-500' }
  if (t === 'workflow.condition_false')
    return { label: t, detail: `[${e.node_id}] skipped: condition false`, cls: 'text-slate-500' }
  if (t === 'workflow.node_retry')
    return { label: t, detail: `[${e.node_id}] attempt ${e.attempt}/${e.max_attempts} - ${e.error ?? ''}`, cls: 'text-orange-300' }
  if (t === 'workflow.gate_waiting')
    return { label: t, detail: `[${e.node_id}] parked for operator decision`, cls: 'text-fuchsia-400' }
  if (t === 'workflow.gate_resolved')
    return { label: t, detail: `[${e.node_id}] ${e.approved ? 'approved' : 'rejected'} by operator`, cls: e.approved ? 'text-emerald-400' : 'text-red-400' }
  if (t === 'workflow.integration_check') {
    const passed = Boolean(e.passed)
    return {
      label: t,
      detail: `[${e.node_id}] ${passed ? 'whole-product check passed' : 'FAILED'} - ${e.command} (exit ${e.exit_code})`,
      cls: passed ? 'text-emerald-400' : 'text-red-400',
    }
  }
  if (t === 'workflow.cancelled' || t === 'workflow.node_cancelled')
    return { label: t, detail: String(e.node_id ?? e.reason ?? ''), cls: 'text-red-400' }
  if (t === 'escalation.requested') {
    const failures = (e.failures as string[] | undefined) ?? []
    return {
      label: t,
      detail: `[${e.subtask_id}] ${e.source} gave up after ${e.fixes_used}/${e.max_fixes} fixes - ${failures.join('; ')}`,
      cls: 'text-red-400',
    }
  }
  if (t === 'llm.circuit_open')
    return {
      label: t,
      detail: `${e.provider} provider circuit opened after ${e.consecutive_failures} consecutive failures (cooldown until ${e.cooldown_until})`,
      cls: 'text-red-400',
    }
  if (t === 'run.failed') return { label: t, detail: String(e.error ?? ''), cls: 'text-red-400' }
  if (t === 'run.finished') return { label: t, detail: `status: ${e.status}`, cls: e.status === 'completed' ? 'text-emerald-400' : 'text-red-400' }
  return { label: t, detail: JSON.stringify(e).slice(0, 120), cls: 'text-slate-400' }
}
