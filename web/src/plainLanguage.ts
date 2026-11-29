import type { AgentEvent } from './types'

// WP-07: typed event -> plain-language message (+ optional actionable
// suggestion), for the non-technical reader. Every mapping here is
// grounded in a real event payload actually emitted by the backend
// (checked against src/sia/*, not guessed) - see each case's source
// comment. Events with no mapping keep rendering exactly as before
// (eventLine's technical view); this is a presentation layer, the
// underlying event log is untouched.

export interface PlainMessage {
  message: string
  suggestion?: string
}

export function plainLanguageFor(e: AgentEvent): PlainMessage | null {
  const t = e.type

  // src/sia/llm/client.py:425 - breaker.record_failure() opened the circuit
  if (t === 'llm.circuit_open') {
    return {
      message: `The ${e.provider} AI provider stopped responding after repeated failures - this run will pause and retry automatically once it recovers.`,
      suggestion: 'If this keeps happening, check the provider API key in Settings, or the provider\'s own status page.',
    }
  }

  // src/sia/llm/client.py:408-419 - a non-retryable provider failure
  if (t === 'llm.retry' && e.non_retryable) {
    const isAuth = e.error_class === 'authentication'
    return {
      message: `The AI provider rejected a request (${e.error_class}) and it can't be retried automatically.`,
      suggestion: isAuth
        ? 'The API key may be invalid or expired - check it in Settings.'
        : 'See technical details below for exactly what the provider said.',
    }
  }

  // src/sia/core/orchestrator.py:1479 - fix loop hit its cap
  if (t === 'escalation.requested') {
    return {
      message: `The ${e.source} couldn't get this passing after ${e.fixes_used} fix attempt(s), so it stopped and is asking for your review instead of looping forever.`,
      suggestion: 'This is a safe, intentional stop, not a crash - review the failure and decide how to proceed.',
    }
  }

  // src/sia/core/orchestrator.py:301 - a run went quiet longer than expected
  if (t === 'watchdog.triggered') {
    return {
      message: 'This run went quiet for longer than expected, so it was automatically paused rather than left hanging.',
      suggestion: 'Resume it from the run controls once you\'ve reviewed what it was doing.',
    }
  }

  // generic run-level failure
  if (t === 'run.failed') {
    return {
      message: 'This run hit an error it couldn\'t recover from and stopped.',
      suggestion: 'Check technical details below, or start a new run with adjusted instructions.',
    }
  }

  // deploy step failed AFTER human approval - the approved work itself is fine
  if (t === 'deploy.failed') {
    return {
      message: 'The work you approved was verified correctly - only the packaging/deployment step itself failed.',
      suggestion: 'Your approved patch is safe; only the deploy step needs attention.',
    }
  }

  // src/sia/core/orchestrator.py - change-request rounds used up
  if (t === 'approval.exhausted') {
    return {
      message: 'This run used up its allotted change-request rounds without reaching a state you approved.',
      suggestion: 'You can approve it as-is, reject it, or start a new run with clearer initial instructions.',
    }
  }

  // src/sia/core/scheduler.py - a workflow node retrying after failure
  if (t === 'workflow.node_retry') {
    return {
      message: `A step in this workflow ("${e.node_id}") failed and is being retried automatically (attempt ${e.attempt} of ${e.max_attempts}).`,
    }
  }

  // a workflow node/whole workflow cancelled because a dependency failed
  if (t === 'workflow.cancelled' || t === 'workflow.node_cancelled') {
    return {
      message: 'Part of this run was cancelled because something it depended on failed first.',
      suggestion: 'This is expected containment behavior - look at the earlier failure, not this cancellation.',
    }
  }

  // src/sia/tools/result.py:90-101 - a tool call that didn't succeed
  if (t === 'tool.result' && e.ok === false) {
    if (e.denial) {
      return {
        message: `A tool call was blocked by policy: ${e.denial}.`,
        suggestion: 'This is a safety control working as intended, not a bug to fix.',
      }
    }
    if (e.timed_out) {
      return {
        message: `A command took too long and was stopped (${e.tool}).`,
        suggestion: 'The agent will typically try a different approach automatically on the next attempt.',
      }
    }
    return {
      message: `A command failed (${e.tool}, exit code ${e.exit_code ?? '?'}).`,
      suggestion: 'Often self-corrected by the next fix round - check technical details if it keeps repeating.',
    }
  }

  return null
}
