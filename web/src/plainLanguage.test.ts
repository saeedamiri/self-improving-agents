// WP-07: unit tests for the plain-language event mapping, run with Node's
// built-in test runner against the actual TypeScript source (no bundler,
// no new dependency - Node 22.6+ strips types natively). This repo has no
// JS/TS test framework otherwise; this is the narrowest possible addition
// that still exercises the real production code, not a reimplementation.
//
// Run: node --test src/plainLanguage.test.ts   (from web/)

import { test } from 'node:test'
import assert from 'node:assert/strict'
import { plainLanguageFor } from './plainLanguage.ts'
import type { AgentEvent } from './types.ts'

function ev(partial: Partial<AgentEvent> & { type: string }): AgentEvent {
  return { seq: 1, ts: '2026-08-27T00:00:00Z', ...partial }
}

test('unmapped event types return null (fall through to technical view)', () => {
  assert.equal(plainLanguageFor(ev({ type: 'agent.action' })), null)
  assert.equal(plainLanguageFor(ev({ type: 'subtask.started' })), null)
})

test('llm.circuit_open names the provider and gives a next step', () => {
  const r = plainLanguageFor(
    ev({ type: 'llm.circuit_open', provider: 'zen', consecutive_failures: 5, cooldown_until: 'x' }),
  )
  assert.ok(r)
  assert.match(r!.message, /zen/)
  assert.match(r!.message, /pause and retry/)
  assert.ok(r!.suggestion)
})

test('llm.retry only gets a plain message when non_retryable', () => {
  assert.equal(
    plainLanguageFor(ev({ type: 'llm.retry', non_retryable: false, error_class: 'timeout' })),
    null,
  )
  const r = plainLanguageFor(
    ev({ type: 'llm.retry', non_retryable: true, error_class: 'authentication' }),
  )
  assert.ok(r)
  assert.match(r!.suggestion!, /API key/)
})

test('escalation.requested explains fix-loop exhaustion, not just a raw dump', () => {
  const r = plainLanguageFor(
    ev({ type: 'escalation.requested', source: 'tester', fixes_used: 3, max_fixes: 3, failures: ['x'] }),
  )
  assert.ok(r)
  assert.match(r!.message, /tester/)
  assert.match(r!.message, /3 fix attempt/)
  assert.match(r!.suggestion!, /safe/)
})

test('deploy.failed reassures the approved work is unaffected', () => {
  const r = plainLanguageFor(ev({ type: 'deploy.failed' }))
  assert.ok(r)
  assert.match(r!.message, /verified correctly/)
})

test('tool.result: ok !== false never gets a plain-language failure message', () => {
  assert.equal(plainLanguageFor(ev({ type: 'tool.result', tool: 'run_cmd', ok: true })), null)
  // ok omitted entirely (older event shape) must also NOT be treated as a failure
  assert.equal(plainLanguageFor(ev({ type: 'tool.result', tool: 'run_cmd' })), null)
})

test('tool.result denial is framed as policy working as intended, not a bug', () => {
  const r = plainLanguageFor(
    ev({ type: 'tool.result', tool: 'run_cmd', ok: false, denial: 'not for you' }),
  )
  assert.ok(r)
  assert.match(r!.message, /blocked by policy/)
  assert.match(r!.suggestion!, /working as intended/)
})

test('tool.result timeout vs plain failure get distinct messages', () => {
  const timedOut = plainLanguageFor(
    ev({ type: 'tool.result', tool: 'run_cmd', ok: false, timed_out: true }),
  )
  assert.match(timedOut!.message, /too long/)

  const failed = plainLanguageFor(
    ev({ type: 'tool.result', tool: 'run_cmd', ok: false, exit_code: 1 }),
  )
  assert.match(failed!.message, /exit code 1/)
})

test('workflow.node_retry includes the attempt count', () => {
  const r = plainLanguageFor(
    ev({ type: 'workflow.node_retry', node_id: 'build', attempt: 2, max_attempts: 3 }),
  )
  assert.match(r!.message, /attempt 2 of 3/)
})
