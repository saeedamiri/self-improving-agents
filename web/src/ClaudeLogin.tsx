import { useEffect, useState } from 'react'

// Asks for a Claude auth token when the server says a run needs one
// (`claude_login_required`). The token goes into the single request that
// needs it and nowhere else: it is not kept after this dialog closes, not put
// in localStorage, not logged. The server holds it only for that run.

type Pending = { resolve: (token: string | null) => void }

let openPrompt: ((p: Pending) => void) | null = null

export function isClaudeLoginRequired(err: unknown): boolean {
  return String(err).includes('claude_login_required')
}

export function requestClaudeToken(): Promise<string | null> {
  return new Promise((resolve) => {
    if (!openPrompt) {
      resolve(null)
      return
    }
    openPrompt({ resolve })
  })
}

/** Send a request; if it needs a Claude login, ask once and resend with the token. */
export async function withClaudeLogin<T>(send: (claudeToken?: string) => Promise<T>): Promise<T> {
  try {
    return await send()
  } catch (e) {
    if (!isClaudeLoginRequired(e)) throw e
    const token = await requestClaudeToken()
    if (!token) throw new Error('Claude login needed — no token entered, nothing was started')
    return await send(token)
  }
}

export function ClaudeLoginPrompt() {
  const [pending, setPending] = useState<Pending | null>(null)
  const [value, setValue] = useState('')

  useEffect(() => {
    openPrompt = setPending
    return () => {
      openPrompt = null
    }
  }, [])

  if (!pending) return null

  const finish = (token: string | null) => {
    setValue('')
    setPending(null)
    pending.resolve(token)
  }

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/60" onClick={() => finish(null)}>
      <form
        className="w-[28rem] max-w-[calc(100vw-2rem)] rounded border border-slate-700 bg-slate-900 p-4 space-y-3"
        onClick={(e) => e.stopPropagation()}
        onSubmit={(e) => {
          e.preventDefault()
          if (value.trim()) finish(value.trim())
        }}
      >
        <h3 className="text-sm font-semibold text-slate-200">Claude login for this run</h3>
        <p className="text-[12px] text-slate-400">
          A role uses Claude and the Claude CLI on the server is not logged in. Paste a Claude
          auth token (run <code className="text-slate-300">claude setup-token</code> to get one).
          It is used for this run only and is never stored — the next run asks again.
        </p>
        <input
          type="password"
          name="claude-run-token"
          autoComplete="off"
          spellCheck={false}
          data-lpignore="true"
          autoFocus
          value={value}
          onChange={(e) => setValue(e.target.value)}
          placeholder="Claude auth token"
          className="w-full rounded bg-slate-950 border border-slate-700 px-2 py-1 text-xs text-slate-200"
        />
        <div className="flex justify-end gap-2">
          <button
            type="button"
            onClick={() => finish(null)}
            className="rounded border border-slate-700 px-3 py-1 text-xs text-slate-300"
          >
            Cancel
          </button>
          <button
            type="submit"
            disabled={!value.trim()}
            className="rounded bg-emerald-700 hover:bg-emerald-600 disabled:bg-slate-800 px-3 py-1 text-xs"
          >
            Use for this run
          </button>
        </div>
      </form>
    </div>
  )
}
