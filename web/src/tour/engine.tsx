// Tour engine (docs/DEMO_TOUR_PLAN.md §2): dependency-free spotlight
// walkthrough driver. Steps are data; a bridge exposes REAL app actions so
// tours click actual buttons instead of synthetic DOM hacks.
//
// Execution model: one async runner walks the steps. Every await re-checks
// an epoch counter - stop/next/pause cancel stale runners instantly.

import { useCallback, useEffect, useState } from 'react'
import type { CSSProperties, ReactElement } from 'react'

export interface TourStep {
  title: string
  body: string
  /** element to spotlight (data-tour attribute value) */
  sel?: string
  /** modal to open via the bridge before highlighting */
  open?: string
  /** type this text into `sel` */
  type?: string
  /** click `sel` */
  click?: boolean
  /** advance only once this element exists (gate opens, badge flips...) */
  waitForSel?: string
  /** breathing room before advancing (auto-play) */
  dwellMs?: number
  /** always wait for the human to press Next */
  manual?: boolean
}

export interface TourDef {
  id: string
  title: string
  blurb: string
  steps: TourStep[]
}

export interface TourBridge {
  openModal: (name: string) => void
  closeModals: () => void
}

let bridge: TourBridge | null = null
export function registerTourBridge(b: TourBridge | null): void {
  bridge = b
}

interface Rect { top: number; left: number; width: number; height: number }

interface TourState {
  def: TourDef | null
  idx: number
  playing: boolean
  card: { title: string; body: string } | null
  rect: Rect | null
}

const listeners = new Set<() => void>()
const state: TourState = { def: null, idx: 0, playing: false, card: null, rect: null }

function set(patch: Partial<TourState>): void {
  Object.assign(state, patch)
  listeners.forEach((l) => l())
}

function subscribe(l: () => void): () => void {
  listeners.add(l)
  return () => {
    listeners.delete(l)
  }
}

const sleep = (ms: number) => new Promise<void>((r) => setTimeout(r, ms))

// -- runner ---------------------------------------------------------------------------

let epoch = 0
let releaseWaiter: (() => void) | null = null

function releaseWait(): void {
  const r = releaseWaiter
  releaseWaiter = null
  r?.()
}

async function waitForEl(sel: string, timeoutMs = 10000): Promise<Element | null> {
  const end = Date.now() + timeoutMs
  while (Date.now() < end) {
    if (!state.def) return null
    const el = document.querySelector(`[data-tour="${sel}"]`)
    if (el) return el
    await sleep(120)
  }
  return null
}

async function typeInto(el: Element, text: string): Promise<void> {
  const proto = el instanceof HTMLTextAreaElement ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype
  const setter = Object.getOwnPropertyDescriptor(proto, 'value')?.set
  if (!setter) return
  for (let i = 1; i <= text.length; i++) {
    setter.call(el, text.slice(0, i))
    el.dispatchEvent(new Event('input', { bubbles: true }))
    await sleep(16)
  }
}

async function runFrom(from: number): Promise<void> {
  const def = state.def
  if (!def) return
  if (from >= def.steps.length) {
    stopTour()
    return
  }
  const myEpoch = ++epoch
  const alive = () => state.def === def && epoch === myEpoch

  for (let i = from; i < def.steps.length; i++) {
    const step = def.steps[i]
    // keep the previous spotlight until the new target exists - avoids the
    // dark-overlay flicker between steps (verifier feedback 2026-08-25)
    set({ idx: i, card: { title: step.title, body: step.body }, rect: step.sel ? state.rect : null })

    if (step.open && bridge) {
      bridge.openModal(step.open)   // exclusive-set inside App; no close flash
      await sleep(350)
      if (!alive()) return
    }

    let el: Element | null = null
    if (step.sel) {
      el = await waitForEl(step.sel)
      if (!alive()) return
      if (el) trackRect(el, myEpoch, i)
    }

    if (step.type && step.sel) {
      const target = el ?? document.querySelector(`[data-tour="${step.sel}"]`)
      if (target) await typeInto(target, step.type)
      if (!alive()) return
    }

    if (step.click && step.sel) {
      const target = el ?? document.querySelector(`[data-tour="${step.sel}"]`)
      ;(target as HTMLElement | null)?.click()
      await sleep(250)
      if (!alive()) return
    }

    if (step.waitForSel) {
      await sleep(step.dwellMs ?? 300)
      if (!alive()) return
      const found = await waitForEl(step.waitForSel)
      if (!alive()) return
      if (!found) {
        continue   // timed out: move on rather than deadlocking the tour
      }
      // spotlight the awaited element itself on the NEXT card
      continue
    }

    if (step.manual || !state.playing) {
      // Park for the human. A parked tour shows ▶ Play / Next controls -
      // flip playing off first so the UI reflects the wait.
      if (state.playing) {
        state.playing = false
        listeners.forEach((l) => l())
      }
      await new Promise<void>((resolve) => {
        releaseWaiter = resolve
      })
      if (!alive()) return
    } else {
      await sleep(step.dwellMs ?? 1500)
      if (!alive()) return
    }
  }
  stopTour()
}

// -- controls ---------------------------------------------------------------------------

let lastControl = 0
function debounced(): boolean {
  const now = Date.now()
  if (now - lastControl < 250) return true   // swallow rapid double-clicks
  lastControl = now
  return false
}

export function startTour(def: TourDef): void {
  stopTour()
  state.def = def
  state.playing = true
  listeners.forEach((l) => l())
  void runFrom(0)
}

export function stopTour(): void {
  const had = state.def !== null
  state.def = null
  state.playing = false
  state.card = null
  state.rect = null
  epoch += 1
  releaseWait()
  if (had) listeners.forEach((l) => l())
}

export function tourPauseResume(): void {
  if (!state.def || debounced()) return
  if (state.playing) {
    state.playing = false
    listeners.forEach((l) => l())
  } else {
    state.playing = true
    listeners.forEach((l) => l())
    const nextIdx = state.idx + 1
    void runFrom(nextIdx)
  }
}

export function tourNext(): void {
  if (!state.def || debounced()) return
  epoch += 1
  releaseWait()
  void runFrom(state.idx + 1)
}

export function tourPrev(): void {
  if (!state.def || debounced()) return
  epoch += 1
  releaseWait()
  void runFrom(Math.max(0, state.idx - 1))
}

// -- rect tracking -----------------------------------------------------------------------

let stopTracker: (() => void) | null = null

function trackRect(el: Element, myEpoch: number, stepIdx: number): void {
  // ONE tracker at a time: a leaked per-step interval would keep writing
  // stale rects and the spotlight would teleport between old targets
  // (glitch probe 2026-08-25: 23 jumps / 2.5s before this fix).
  stopTracker?.()
  let last: Rect | null = null
  const update = () => {
    if (epoch !== myEpoch || !state.def || state.idx !== stepIdx) return
    // Target unmounted (e.g. the gate closed after clicking Approve):
    // hide the spotlight instead of tracking a detached node at (0,0)
    // - the corner-collapse flicker from the glitch probe 2026-08-25.
    if (!el.isConnected) {
      if (last !== null) {
        last = null
        set({ rect: null })
      }
      return
    }
    const r = el.getBoundingClientRect()
    const next = { top: r.top, left: r.left, width: r.width, height: r.height }
    const p = last
    if (p &&
        Math.abs(p.top - next.top) < 0.5 && Math.abs(p.left - next.left) < 0.5 &&
        Math.abs(p.width - next.width) < 0.5 && Math.abs(p.height - next.height) < 0.5) {
      return   // unchanged - skip the re-render churn
    }
    last = next
    set({ rect: next })
  }
  update()
  window.addEventListener('resize', update)
  window.addEventListener('scroll', update, true)
  const iv = window.setInterval(update, 200)
  stopTracker = () => {
    window.clearInterval(iv)
    window.removeEventListener('resize', update)
    window.removeEventListener('scroll', update, true)
    if (stopTracker === cleanup) stopTracker = null
  }
  const cleanup = stopTracker
}

// -- React host -----------------------------------------------------------------------------

export function useTourState(): TourState {
  const [, force] = useState(0)
  useEffect(() => subscribe(() => force((n) => n + 1)), [])
  return state
}

export function TourHost(): ReactElement | null {
  const s = useTourState()

  const onKey = useCallback(
    (e: KeyboardEvent) => {
      if (!s.def) return
      if (e.key === 'Escape') stopTour()
      if (e.key === 'ArrowRight' && !s.playing) tourNext()
      if (e.key === 'ArrowLeft' && !s.playing) tourPrev()
    },
    [s.def, s.playing],
  )
  useEffect(() => {
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [onKey])

  if (!s.def || !s.card) return null
  const total = s.def.steps.length
  const r = s.rect

  return (
    <div className="fixed inset-0 z-[90]" data-tour="tour-overlay">
      {r ? (
        <>
          <div
            className="absolute inset-0 bg-black/70"
            style={{ clipPath: spotClip(r), transition: 'clip-path 0.2s ease' }}
          />
          <div
            className="absolute rounded-md ring-2 ring-sky-400/90 pointer-events-none transition-all duration-200"
            style={{ top: r.top - 6, left: r.left - 6, width: r.width + 12, height: r.height + 12 }}
            data-tour="tour-ring"
          />
        </>
      ) : (
        <div className="absolute inset-0 bg-black/60" />
      )}

      <div
        className="absolute z-[95] w-[340px] rounded-lg border border-sky-800 bg-slate-950/95 shadow-2xl p-4"
        style={cardPos(r)}
        data-tour="tour-card"
      >
        <div className="flex items-center gap-2 mb-1">
          <span className="text-[10px] font-mono uppercase tracking-wide text-sky-400">{s.def.title}</span>
          <span className="ml-auto text-[10px] font-mono text-slate-500">
            {String(s.idx + 1).padStart(2, '0')} / {String(total).padStart(2, '0')}
          </span>
        </div>
        <h3 className="text-sm font-semibold text-slate-100">{s.card.title}</h3>
        <p className="mt-1 text-xs text-slate-400 leading-relaxed">{s.card.body}</p>
        <div className="mt-3 flex items-center gap-2">
          <button
            onClick={tourPauseResume}
            className="rounded border border-slate-700 px-2 py-0.5 text-[11px] text-slate-300 hover:border-sky-600"
          >
            {s.playing ? '⏸ Pause' : '▶ Play'}
          </button>
          {!s.playing && (
            <>
              <button onClick={tourPrev} className="rounded border border-slate-700 px-2 py-0.5 text-[11px] text-slate-300 hover:border-sky-600">
                ← Prev
              </button>
              <button onClick={tourNext} className="rounded border border-sky-600 bg-sky-950 px-2 py-0.5 text-[11px] text-sky-300 hover:bg-sky-900">
                Next →
              </button>
            </>
          )}
          <button onClick={stopTour} className="ml-auto text-[11px] text-slate-500 hover:text-slate-300">
            Exit
          </button>
        </div>
        <div className="mt-2 flex gap-1">
          {s.def.steps.map((_, i) => (
            <span key={i} className={`h-1 flex-1 rounded ${i <= s.idx ? 'bg-sky-500' : 'bg-slate-800'}`} />
          ))}
        </div>
      </div>
    </div>
  )
}

function spotClip(r: Rect): string {
  const pad = 6
  const t = r.top - pad
  const l = r.left - pad
  const w = r.width + pad * 2
  const h = r.height + pad * 2
  return [
    'polygon(evenodd,',
    '0 0, 100% 0, 100% 100%, 0 100%, 0 0,',
    `${l}px ${t}px, ${l}px ${t + h}px, ${l + w}px ${t + h}px, ${l + w}px ${t}px, ${l}px ${t}px)`,
  ].join(' ')
}

function cardPos(r: Rect | null): CSSProperties {
  if (!r) return { bottom: 40, right: 40 }
  const below = r.top + r.height + 16
  const left = Math.max(12, Math.min(r.left, window.innerWidth - 360))
  if (below + 190 < window.innerHeight) return { top: below, left }
  return { top: Math.max(12, r.top - 206), left }
}
