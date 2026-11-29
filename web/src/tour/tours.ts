// Tour definitions (docs/DEMO_TOUR_PLAN.md §3). Steps drive the REAL UI
// through data-tour attributes + the bridge; the demo transport supplies
// the story. T1 Quickstart is the flagship.

import type { TourDef } from './engine'

export const QUICKSTART: TourDef = {
  id: 'T1',
  title: 'Quickstart',
  blurb: 'From plain language to a deployed result - with a human in charge.',
  steps: [
    {
      title: 'Welcome to SIA',
      body:
        'This is the real dashboard playing a scripted story. Watch agents plan, build, test and verify a task - then decide its fate yourself. Press Play to roll.',
      manual: true,
    },
    {
      title: 'Describe any goal',
      body: 'Plain language is the interface. SIA turns it into a validated task graph.',
      sel: 'goal-input',
      type: 'Create greet.py that defines greet(name) returning Hello, name!',
      dwellMs: 600,
    },
    {
      title: 'Pick the horsepower',
      body: 'Profiles map job size onto roles, tools and budgets. Standard fits everyday feature work.',
      sel: 'goal-mode',
      dwellMs: 900,
    },
    {
      title: 'Launch it',
      body: 'One click. A run appears in the sidebar and agents start immediately.',
      sel: 'goal-submit',
      click: true,
    },
    {
      title: 'Your run is live',
      body: 'Every run ever submitted lives here with its status badge.',
      sel: 'runs-list',
      waitForSel: 'run-item-demo-greet-1',
      dwellMs: 800,
    },
    {
      title: 'The Planner decomposes your goal',
      body: 'A validated TaskGraph with acceptance criteria - not vibes, structure.',
      sel: 'plan-panel',
      dwellMs: 1600,
    },
    {
      title: 'Agents work, evidence streams',
      body: 'Every action and tool result streams live: writes, executions, checks. Evidence outranks confidence.',
      sel: 'feed-panel',
      waitForSel: 'approval-bar',
      dwellMs: 400,
    },
    {
      title: 'The human gate',
      body: 'Verified work NEVER ships without you. Review the workspace files, then decide.',
      sel: 'approval-bar',
      dwellMs: 1400,
    },
    {
      title: 'Approve it',
      body: 'Your decision is recorded by name. Deploy runs only after this click.',
      sel: 'approve-btn',
      click: true,
    },
    {
      title: 'Deployed (dry-run) and done',
      body:
        'Watch the badge flip to completed as the deployer packages the result after your approval - that is the whole loop. Explore Skills, Models and Autonomy to see how SIA improves itself.',
      sel: 'run-status-badge',
      dwellMs: 2600,
      manual: true,
    },
  ],
}

export const SELF_REPAIR: TourDef = {
  id: 'T2',
  title: 'Self-repair',
  blurb: 'A test fails honestly; the same coder session fixes it; every fix is retested.',
  steps: [
    {
      title: 'Bounded loops, honest evidence',
      body: 'Watch a real failure become a real fix. The tester executes code and reports bugs - the debugger diagnoses - the SAME coder session repairs. Fix rounds are hard-capped.',
      manual: true,
    },
    {
      title: 'A countdown task',
      body: 'Deliberately tricky: the output order matters (3..2..1 Liftoff!).',
      sel: 'goal-input',
      type: 'Create countdown.py printing 3..2..1 then Liftoff!',
      dwellMs: 500,
    },
    {
      title: 'Launch',
      body: 'Start the run.',
      sel: 'goal-submit',
      click: true,
    },
    {
      title: 'First test round: FAILS',
      body: 'The coder wrote 1 2 3 - the tester executed it and reported the bug with evidence. No wishful thinking.',
      sel: 'feed-panel',
      waitForSel: 'fix-proposed-line',
      dwellMs: 300,
    },
    {
      title: 'Diagnose -> fix -> RETEST',
      body: 'The fix routes back into the same worker session. Watch round 2 pass - every fix is retested, never trusted.',
      sel: 'feed-panel',
      waitForSel: 'approval-bar',
      dwellMs: 300,
    },
    {
      title: 'Verified after 1 fix',
      body: 'The plan panel shows the iteration count. Approve the corrected work.',
      sel: 'approval-bar',
      dwellMs: 1500,
    },
    {
      title: 'Approve',
      body: 'Same gate, same rule: nothing ships without you.',
      sel: 'approve-btn',
      click: true,
    },
    {
      title: 'Completed - with a fix in its history',
      body: 'The run record shows exactly what failed, what was changed and what re-passed. That is forensic-grade self-repair.',
      sel: 'run-status-badge',
      dwellMs: 2400,
      manual: true,
    },
  ],
}

export const ORGS_SECURITY: TourDef = {
  id: 'T3',
  title: 'Organizations & security',
  blurb: 'A compiled company processes real tickets - refunds gated by signed human approval.',
  steps: [
    {
      title: 'Run a whole business operation',
      body: 'Describe a company in plain language; SIA compiles a validated OrganizationSpec with policy floors. This one is live with three tickets in flight.',
      manual: true,
    },
    {
      title: 'The Organizations console',
      body: 'Org specs are versioned and approval-gated - like everything consequential. Open the live org.',
      open: 'orgs',
      sel: 'org-item-1',
      click: true,
      dwellMs: 800,
    },
    {
      title: 'Operations view',
      body: 'Tickets, approvals, connector and ledger - the whole support operation.',
      sel: 'org-tab-ops',
      click: true,
      waitForSel: 'org-tickets',
      dwellMs: 400,
    },
    {
      title: 'A mixed ticket queue',
      body: 'Routine question: resolved. Angry legal threat: escalated by intake, never template-answered. Damaged shoe refund: PARKED - it exceeds the auto-approve policy.',
      sel: 'org-tickets',
      dwellMs: 2200,
    },
    {
      title: 'The human approval gate',
      body: 'The worker itself escalated: it cannot move 89.99 without you. Policy is enforced at the tool layer, not by asking nicely.',
      sel: 'org-approval-1',
      dwellMs: 1800,
    },
    {
      title: 'Approve the refund',
      body: 'Your name goes on a signed, artifact-bound approval token.',
      sel: 'org-approval-btn',
      click: true,
    },
    {
      title: 'The security ledger',
      body: 'Every external effect is auditable: switch to Security.',
      sel: 'org-tab-security',
      click: true,
      waitForSel: 'org-ledger',
      dwellMs: 400,
    },
    {
      title: 'Immutable audit ledger',
      body: 'The executed refund lands here: exactly once, idempotency-keyed, actor recorded. Tokens, connectors and egress scopes live in this tab too.',
      sel: 'org-ledger',
      dwellMs: 2200,
      manual: true,
    },
  ],
}

export const FLYWHEEL: TourDef = {
  id: 'T4',
  title: 'The flywheel',
  blurb: 'Failure -> proposal -> measured candidate -> promotion -> autonomy - SIA improving itself, governed.',
  steps: [
    {
      title: 'How SIA gets better at its job',
      body: 'Every finished run is mined. Good habits become candidate playbooks; only measured uplift plus YOUR approval makes them live. Watch the whole loop.',
      manual: true,
    },
    {
      title: 'A proposal from real failures',
      body: 'Mined deterministically from a failed run: the reverse-iteration habit that would have fixed the countdown bug.',
      open: 'skills',
      sel: 'skill-proposal-1',
      dwellMs: 2200,
    },
    {
      title: 'Approve the proposal',
      body: 'It becomes a governed candidate with lineage back to its source episodes.',
      sel: 'skill-approve-btn',
      dwellMs: 600,
      click: true,
    },
    {
      title: 'Champion vs challenger',
      body: 'The candidate is evaluated on a frozen suite - identical prompts, tools and budgets. Only measured results count. Green means it beat the champion where it matters and never broke the irrelevant split.',
      sel: 'skill-candidate-1',
      dwellMs: 2400,
    },
    {
      title: 'Promote through the gate',
      body: 'Deterministic floors (safety scan, duplicates, anti-overfit) plus canary - then it serves every future run. Rollback stays one click away.',
      sel: 'skill-promote-btn',
      click: true,
    },
    {
      title: 'Weights can be candidates too',
      body: 'Fine-tuned models go through the identical pipeline: governed datasets, reproducible builds, measured arms, approval + canary - with instant fallback routes.',
      open: 'models',
      sel: 'model-candidate-1',
      dwellMs: 2400,
    },
    {
      title: 'Bounded autonomy',
      body: 'SIA proposes its own improvements and runs them as programs: hard budgets, checkpoints, self-pausing reviews. This one awaits your weekly review.',
      open: 'autonomy',
      sel: 'autonomy-program-1',
      dwellMs: 2200,
    },
    {
      title: 'Release it',
      body: 'Only a NAMED human continues a paused program - sign yours first, then continue.',
      sel: 'autonomy-reviewer',
      type: 'owner',
      dwellMs: 500,
    },
    {
      title: 'Release it',
      body: 'Budget increases, scope expansions, deployments - always a named human. Continue the program.',
      sel: 'autonomy-review-btn',
      click: true,
      dwellMs: 800,
    },
    {
      title: 'The loop is closed',
      body: 'Failure -> learning -> measured promotion -> more autonomy - all reversible, all audited. That is a self-improving team you can actually trust.',
      manual: true,
    },
  ],
}

export const GRAND_TOUR: TourDef = {
  id: 'T5',
  title: 'Console grand tour',
  blurb: 'One beat per governance console - 45 seconds, whole platform.',
  steps: [
    {
      title: 'Five consoles, one platform',
      body: 'Everything SIA does on its own is governed somewhere you can see. Quick lap.',
      manual: true,
    },
    {
      title: 'Organizations',
      body: 'Compiled business operations with policy-enforced tools and human approval gates.',
      open: 'orgs',
      sel: 'orgs-modal',
      dwellMs: 1800,
    },
    {
      title: 'Skills',
      body: 'The self-improving playbook library: proposals, candidates, champions, rollback.',
      open: 'skills',
      sel: 'skills-proposals',
      dwellMs: 1800,
    },
    {
      title: 'Models',
      body: 'Fine-tuned role models as governed policy candidates - measured, approved, canaried.',
      open: 'models',
      sel: 'models-active',
      dwellMs: 1800,
    },
    {
      title: 'Autonomy',
      body: 'Long-running self-directed programs under budgets, checkpoints and periodic review.',
      open: 'autonomy',
      sel: 'autonomy-program-1',
      dwellMs: 1800,
    },
    {
      title: 'That is the platform',
      body: 'Close the console and submit a real goal whenever ready - demo mode ends where you started: with you in charge.',
      manual: true,
    },
  ],
}

export const TOURS: TourDef[] = [QUICKSTART, SELF_REPAIR, ORGS_SECURITY, FLYWHEEL, GRAND_TOUR]
