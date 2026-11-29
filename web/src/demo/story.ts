// Demo story world (docs/DEMO_TOUR_PLAN.md Â§1): a seeded, deterministic
// script the REAL dashboard plays through its normal code paths. Only the
// transport underneath api()/openRunSocket() changes.

import type { AgentEvent, RunInfo } from '../types'

export interface Beat {
  /** ms offset from the previous beat */
  gap: number
  event: Omit<AgentEvent, 'seq' | 'ts'>
}

const GOAL = 'Create greet.py that defines greet(name) returning Hello, name!'

export const PLAN_GRAPH = {
  task_id: 't-demo',
  goal: GOAL,
  subtasks: [
    {
      id: 's1',
      title: 'greet module',
      acceptance_criteria: ['calling greet("SIA") returns "Hello, SIA!"'],
    },
  ],
}

/** The Quickstart timeline: plan -> build -> test -> verify -> HUMAN GATE.
 *  The gate pauses the clock; a decision fast-forwards the finale. */
export const GREET_TIMELINE: Beat[] = [
  { gap: 0, event: { type: 'run.created', goal: GOAL } },
  { gap: 500, event: { type: 'sandbox.ready', mode: 'LocalSandbox' } },
  { gap: 350, event: { type: 'sandbox.prepared', pip_exit: 0 } },
  { gap: 450, event: { type: 'plan.created', subtask_count: 1, graph: PLAN_GRAPH } },
  { gap: 350, event: { type: 'workflow.node_started', node_id: 's1', title: 'greet module' } },
  { gap: 250, event: { type: 'subtask.started', subtask_id: 's1', title: 'greet module' } },
  { gap: 420, event: { type: 'agent.action', agent: 'coder', step: 1, thought: 'create greet.py with a greet() function', tool: { name: 'write_file', args: { path: 'greet.py', content: 'def greet(name):\n    return f"Hello, {name}!"\n' } } } },
  { gap: 380, event: { type: 'tool.result', tool: 'write_file', ok: true, exit_code: 0 } },
  { gap: 420, event: { type: 'agent.action', agent: 'coder', step: 2, thought: 'execute it to verify output', tool: { name: 'run_cmd', args: { cmd: 'python -c "from greet import greet; print(greet(\'SIA\'))"' } } } },
  { gap: 460, event: { type: 'tool.result', tool: 'run_cmd', ok: true, exit_code: 0 } },
  { gap: 380, event: { type: 'agent.action', agent: 'coder', step: 3, thought: 'output matches the criterion', done: true, summary: 'greet.py written and verified' } },
  { gap: 400, event: { type: 'test.started', subtask_id: 's1', iteration: 1 } },
  { gap: 420, event: { type: 'agent.action', agent: 'tester', step: 1, thought: 'assert greet("SIA") == "Hello, SIA!"', tool: { name: 'run_cmd', args: { cmd: 'python -m pytest -q' } } } },
  { gap: 520, event: { type: 'tool.result', tool: 'run_cmd', ok: true, exit_code: 0 } },
  { gap: 320, event: { type: 'test.completed', subtask_id: 's1', iteration: 1, passed: true, summary: 'acceptance criteria met' } },
  { gap: 380, event: { type: 'subtask.completed', subtask_id: 's1', summary: 'verified after 0 fix(es)' } },
  { gap: 420, event: { type: 'verification.completed', subtask_id: 's1', passed: true, failures: [] } },
  { gap: 300, event: { type: 'workflow.node_finished', node_id: 's1', status: 'completed', summary: 'verified after 0 fix(es)' } },
  { gap: 650, event: { type: 'approval.requested', round: 0, files: ['greet.py'], max_rounds: 2 } },
]

/** Beats appended when the human approves. */
export const GREET_FINALE: Beat[] = [
  { gap: 0, event: { type: 'approval.received', action: 'approve', round: 0, feedback: '' } },
  { gap: 500, event: { type: 'deploy.started', mode: 'dry_run' } },
  { gap: 550, event: { type: 'deploy.completed', mode: 'dry_run', ok: true, message: 'DRY RUN: would package 1 file(s)' } },
  { gap: 400, event: { type: 'run.finished', status: 'completed' } },
]

/** Beats appended on reject / request-changes stay simple for now. */
export const GREET_REJECT: Beat[] = [
  { gap: 0, event: { type: 'approval.received', action: 'reject', round: 0, feedback: '' } },
  { gap: 350, event: { type: 'run.finished', status: 'rejected' } },
]

export const DEMO_GOAL = GOAL

// ---------------------------------------------------------------------------
// T2: the self-repair story - honest failure, same-session fix, retest pass
// ---------------------------------------------------------------------------

const CD_GOAL = 'Create countdown.py printing 3..2..1 then Liftoff!'

const cd_write = (content: string) =>
  ({ thought: 'write countdown.py (apply fix)', tool: { name: 'write_file', args: { path: 'countdown.py', content } } })

export const COUNTDOWN_TIMELINE: Beat[] = [
  { gap: 0, event: { type: 'run.created', goal: CD_GOAL } },
  { gap: 450, event: { type: 'sandbox.ready', mode: 'LocalSandbox' } },
  { gap: 300, event: { type: 'sandbox.prepared', pip_exit: 0 } },
  { gap: 420, event: { type: 'plan.created', subtask_count: 1, graph: { task_id: 't-cd', goal: CD_GOAL, subtasks: [{ id: 's1', title: 'countdown module', acceptance_criteria: ['output is 3 2 1 Liftoff! one per line'] }] } } },
  { gap: 300, event: { type: 'subtask.started', subtask_id: 's1', title: 'countdown module' } },
  { gap: 420, event: { type: 'agent.action', agent: 'coder', step: 1, ...cd_write("for i in [1, 2, 3]:\n    print(i)\nprint('Liftoff!')\n") } },
  { gap: 380, event: { type: 'tool.result', tool: 'write_file', ok: true, exit_code: 0 } },
  { gap: 340, event: { type: 'agent.action', agent: 'coder', step: 2, thought: 'looks right', done: true, summary: 'written' } },
  { gap: 400, event: { type: 'test.started', subtask_id: 's1', iteration: 1 } },
  { gap: 420, event: { type: 'agent.action', agent: 'tester', step: 1, thought: 'execute and compare', tool: { name: 'run_cmd', args: { cmd: 'python countdown.py' } } } },
  { gap: 460, event: { type: 'tool.result', tool: 'run_cmd', ok: true, exit_code: 0 } },
  { gap: 340, event: { type: 'test.completed', subtask_id: 's1', iteration: 1, passed: false, bug_count: 1, summary: 'order is 1 2 3 - expected 3 2 1' } },
  { gap: 380, event: { type: 'bug.found', source: 'tester', subtask_id: 's1', bugs: [{ title: 'counting up instead of down' }] } },
  { gap: 420, event: { type: 'fix.proposed', iteration: 1, root_cause: 'list literal ascending', fix_spec: 'iterate reversed(range(3, 0, -1))' } },
  { gap: 460, event: { type: 'fix.applied', iteration: 1, summary: 'coder resumed in the SAME session' } },
  { gap: 420, event: { type: 'agent.action', agent: 'coder', step: 3, ...cd_write("for i in reversed(range(1, 4)):\n    print(i)\nprint('Liftoff!')\n") } },
  { gap: 380, event: { type: 'tool.result', tool: 'write_file', ok: true, exit_code: 0 } },
  { gap: 340, event: { type: 'agent.action', agent: 'coder', step: 4, thought: 'fixed order', done: true, summary: 'countdown corrected' } },
  { gap: 400, event: { type: 'test.started', subtask_id: 's1', iteration: 2 } },
  { gap: 420, event: { type: 'agent.action', agent: 'tester', step: 2, thought: 're-execute', tool: { name: 'run_cmd', args: { cmd: 'python countdown.py' } } } },
  { gap: 460, event: { type: 'tool.result', tool: 'run_cmd', ok: true, exit_code: 0 } },
  { gap: 320, event: { type: 'test.completed', subtask_id: 's1', iteration: 2, passed: true, summary: '3 2 1 Liftoff! - matches' } },
  { gap: 380, event: { type: 'subtask.completed', subtask_id: 's1', summary: 'verified after 1 fix(es)' } },
  { gap: 400, event: { type: 'verification.completed', subtask_id: 's1', passed: true, failures: [] } },
  { gap: 300, event: { type: 'workflow.node_finished', node_id: 's1', status: 'completed', summary: 'verified after 1 fix(es)' } },
  { gap: 620, event: { type: 'approval.requested', round: 0, files: ['countdown.py'], max_rounds: 2 } },
]

// ---------------------------------------------------------------------------
// Governance-console story data (T3/T4/T5)
// ---------------------------------------------------------------------------

export const SKILLS_STORY = {
  skills: [{
    name: 'run-script-before-done',
    role: 'coder',
    tags: ['verification', 'governed'],
    file: 'playbooks/coder/run-script-before-done.md',
    source_run: 'demo-greet-1',
    created: '2026-08-25T09:00:00Z',
    content: 'Always execute the script and compare output to the criterion before declaring done.',
  }],
  proposals: [{
    id: 'prop-demo-1',
    run_id: 'demo-countdown-1',
    status: 'pending',
    rationale: 'countdown run needed a same-session fix; capture the reverse-iteration habit',
    skills: [{
      action: 'create',
      existing_name: '',
      name: 'reverse-iteration-countdowns',
      role: 'coder',
      tags: ['correctness'],
      content: 'When output order matters, verify direction by executing BEFORE done (e.g. countdowns: reversed(range)).',
    }],
  }],
  candidates: [] as Array<Record<string, unknown>>,
}

export const MODELS_STORY = {
  datasets: [{
    name: 'ds-coder-demo', role: 'coder',
    sha256: 'sha256:3f7a1c9e2b8d', record_count: 1,
    project_id: 'default', time_cutoff: '2026-09-01T00:00:00+00:00',
    preference_pairs: 0, consent_by: 'owner',
  }],
  candidates: [{
    name: 'coder-lora-sft-demo', role: 'coder', status: 'review',
    method: 'sft', backend: 'deterministic', trainer_id: 'lora-sft-v1',
    base_model_id: 'qwen-2.5-coder-7b', dataset_name: 'ds-coder-demo',
    base_route: { provider: 'zen', model: 'x-preview-f-free' },
    candidate_route: { provider: 'ollama', model: 'sia-coder-lora-v1' },
    artifact_ref: 'adapters/coder-lora-sft-demo-71c09a7bdf75',
    approved_by: '',
    eval: {
      suite_sha256: 'sha256:9c2f',
      champion: { splits: { held_out: { cases: 2, passed: 1, uncertain: 0, avg_steps: 2 }, regression: { cases: 1, passed: 1, uncertain: 0, avg_steps: 2 } } },
      challenger: { splits: { held_out: { cases: 2, passed: 2, uncertain: 0, avg_steps: 2 }, regression: { cases: 1, passed: 1, uncertain: 0, avg_steps: 2 } } },
    },
    build_manifest: { artifact_sha256: 'sha256:71c09a', dataset_sha256: 'sha256:3f7a1c9e2b8d' },
  }],
  active: {} as Record<string, unknown>,
}

export const AUTONOMY_STORY = {
  proposals: [
    { id: 'prop-aut-1', kind: 'improvement', source: 'failure_cluster', title: 'fix recurring worker failures in countdown scripts', detail: 'cluster of 2 failed episodes', risk: 'low', expected_value: 3, confidence: 0.8, cost_estimate_calls: 12, scope: ['skills'], status: 'eligible', reasons: [] },
    { id: 'prop-aut-2', kind: 'improvement', source: 'org_goal', title: 'rewrite orchestrator core', detail: 'approved org goal', risk: 'medium', expected_value: 5, confidence: 0.8, cost_estimate_calls: 30, scope: ['src'], status: 'ineligible', reasons: ["risk class 'medium' requires human authorization before any program may start (low-risk only under bounded autonomy)"] },
  ],
  programs: [{
    id: 'pgm-demo-9f2c', goal: 'reduce recurring countdown-timer worker failures via a governed playbook',
    kind: 'improvement', proposal_id: 'prop-aut-1', risk: 'low', scope: ['skills'],
    status: 'awaiting_review',
    milestones: [
      { id: 'research', title: 'study failure cluster', status: 'done', depends_on: [], attempts: 1, consecutive_failures: 0 },
      { id: 'implement', title: 'draft corrective playbook', status: 'done', depends_on: ['research'], attempts: 1, consecutive_failures: 0 },
      { id: 'evaluate', title: 'evaluate on held-out episodes', status: 'pending', depends_on: ['implement'], attempts: 0, consecutive_failures: 0 },
    ],
    budget: { llm_calls_max: 22, llm_calls_used: 8, days_max: 6, days_used: 3 },
    checkpoints: [
      { seq: 0, ts: '2026-09-01T08:00:00+00:00', note: 'program creation', state_sha256: 'sha256:a1' },
      { seq: 1, ts: '2026-09-01T18:00:00+00:00', note: 'day 1: research complete', state_sha256: 'sha256:b2' },
      { seq: 2, ts: '2026-09-02T18:30:00+00:00', note: 'day 2: playbook drafted', state_sha256: 'sha256:c3' },
    ],
    alerts: [
      { seq: 1, kind: 'intervention', severity: 'warn', message: 'periodic human review due (interval 7d) - program paused', ts: '2026-09-09T09:00:00+00:00' },
      { seq: 2, kind: 'cost', severity: 'critical', message: 'budget exhausted: requested 5 calls at 12/12', ts: '2026-09-10T10:00:00+00:00' },
    ],
    created_at: '2026-09-01T08:00:00+00:00', last_review_at: '2026-09-01T08:00:00+00:00',
    review_interval_days: 7, metrics_history: [], shadow_admissions: [],
  }],
  alerts: [],
}

export const ORG_STORY = {
  list: [{ name: 'acme-care', title: 'Acme Care (v1)', version: 1, approved: true, roles: ['Support Agent'] }],
  specs: {
    'acme-care': {
      name: 'acme-care', version: 1,
      purpose: 'resolve customer issues within policy',
      departments: [{ id: 'd', name: 'Care' }],
      roles: [{ id: 'agent', title: 'Support Agent', base: 'support-agent', department_id: 'd', responsibilities: ['answer questions', 'apply refund policy'], tools: ['get_ticket', 'search_kb', 'get_order', 'save_note', 'draft_reply', 'send_reply', 'request_refund', 'escalate_ticket'], escalation_to: null }],
      policies: { refund_currency: 'EUR', auto_refund_max: 20, require_human_approval_for: ['refund above threshold'] },
    },
  } as Record<string, unknown>,
  tickets: [
    { id: 'tk-routine', state: 'resolved', subject: 'where is my order', customer_email: 'ann@x.com', outcome: 'resolved', refunds: [] as Array<{ order_id?: string; amount?: number; approved_by?: string }> },
    { id: 'tk-refund-big', state: 'pending_approval', subject: 'damaged shoe', customer_email: 'ann@x.com', outcome: 'pending_approval', refunds: [] as Array<{ order_id?: string; amount?: number; approved_by?: string }> },
    { id: 'tk-hostile', state: 'escalated', subject: 'outrageous', customer_email: 'ann@x.com', sensitive_reason: 'lawyer', outcome: 'escalated', refunds: [] as Array<{ order_id?: string; amount?: number; approved_by?: string }> },
  ],
  approvals: [
    { id: 'appr-demo-1', kind: 'human_refund', ticket_id: 'tk-refund-big', detail: 'refund EUR 89.99 above the 20.0 auto-approve threshold', data: { amount: 89.99, order_id: 'o1' } },
  ],
  connector: { name: 'acme-care', mode: 'staged', base_url: 'https://payments.acme.example', staging_base_url: 'https://staging.payments.acme.example' },
  ledger: [] as Array<Record<string, unknown>>,
  external_actions: [] as Array<Record<string, unknown>>,
}

export function demoRunInfo(id: string, status: RunInfo['status'], created: string): RunInfo {
  const goal = id.startsWith('demo-greet') ? GOAL
    : id.startsWith('demo-countdown') ? CD_GOAL
      : '(demo run)'
  return { id, goal, status, created_at: created, updated_at: created }
}
