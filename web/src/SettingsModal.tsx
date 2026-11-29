import { useCallback, useEffect, useState } from 'react'
import { api } from './api'

// WP-05: runtime-configurable provider keys / role routes - reuses
// SkillsModal's structure (fixed overlay, click-outside close, scrollable
// body with sections).

interface ProviderView {
  base_url: string
  api_key_masked: string | null
}

interface RoleView {
  provider: string
  model: string
}

// WP-19: model discovery + an honest cost signal.
//
// The models endpoint returns no pricing field - only id, object, created,
// owned_by, shutdown_date - so `unknown` genuinely means unknown, never
// "paid". We never render a price, only what we can actually justify.

interface ModelOption {
  id: string
  // `subscription`: the Claude CLI provider - counts against a Claude plan's
  // usage limits rather than billing per token.
  cost: 'local' | 'free' | 'subscription' | 'unknown'
}

interface ProviderModels {
  provider: string
  status: 'ok' | 'auth-error' | 'bad-endpoint' | 'unreachable'
  detail: string
  models: ModelOption[]
}

/** Providers whose base URL is well known, so adding one is two clicks + a key. */
const PROVIDER_PRESETS: { name: string; base_url: string; note: string }[] = [
  { name: 'ollama', base_url: 'http://localhost:11434/v1', note: 'local, free, no key' },
  { name: 'deepseek', base_url: 'https://api.deepseek.com/v1', note: 'needs an API key' },
  { name: 'zen', base_url: 'https://opencode.ai/zen/v1', note: 'mixed free and paid models' },
]

function CostBadge({ cost }: { cost: ModelOption['cost'] }) {
  const style =
    cost === 'local'
      ? 'bg-emerald-900/60 text-emerald-300 border-emerald-800'
      : cost === 'free'
        ? 'bg-sky-900/60 text-sky-300 border-sky-800'
        : cost === 'subscription'
          ? 'bg-violet-900/60 text-violet-300 border-violet-800'
          : 'bg-amber-900/50 text-amber-300 border-amber-800'
  const label =
    cost === 'local' ? 'local' : cost === 'free' ? 'free' : cost === 'subscription' ? 'subscription' : 'cost unknown'
  return (
    <span className={`rounded border px-1.5 py-0.5 text-[10px] leading-none ${style}`}>{label}</span>
  )
}

/** Fetch a provider's models on demand. Doubles as the connection test. */
function useProviderModels() {
  const [byProvider, setByProvider] = useState<Record<string, ProviderModels>>({})
  const [loading, setLoading] = useState<string | null>(null)

  const load = useCallback(async (name: string) => {
    if (!name.trim()) return
    setLoading(name)
    try {
      const r = await api<ProviderModels>(`/api/settings/providers/${encodeURIComponent(name)}/models`)
      setByProvider((prev) => ({ ...prev, [name]: r }))
    } catch (e) {
      setByProvider((prev) => ({
        ...prev,
        [name]: { provider: name, status: 'unreachable', detail: String(e), models: [] },
      }))
    } finally {
      setLoading(null)
    }
  }, [])

  return { byProvider, loading, load }
}

function StatusLine({ r }: { r: ProviderModels }) {
  if (r.status === 'ok') {
    const free = r.models.filter((m) => m.cost === 'local' || m.cost === 'free').length
    return (
      <span className="text-[11px] text-lime-300">
        reachable — {r.models.length} model(s), {free} free/local
        {r.detail && <span className="text-slate-400"> · {r.detail}</span>}
      </span>
    )
  }
  const hint =
    r.status === 'bad-endpoint'
      ? 'reachable, but it does not list models — type the model name instead'
      : r.status === 'auth-error'
        ? 'rejected the key'
        : 'could not be reached'
  return <span className="text-[11px] text-amber-300">{r.status} — {hint}</span>
}

function ProviderRow({ name, p }: { name: string; p: ProviderView }) {
  return (
    <div className="rounded border border-slate-800 bg-slate-900/60 px-3 py-2 flex items-center gap-3">
      <span className="text-sm text-slate-200 w-32 truncate">{name}</span>
      <span className="text-[11px] text-slate-500 flex-1 truncate">{p.base_url}</span>
      <span className="text-[11px] font-mono text-slate-400">
        {p.api_key_masked ?? <span className="text-slate-600">no key</span>}
      </span>
    </div>
  )
}

function AddProviderForm({
  onSaved,
  models,
}: {
  onSaved: () => void
  models: ReturnType<typeof useProviderModels>
}) {
  const [name, setName] = useState('')
  const [baseUrl, setBaseUrl] = useState('')
  const [apiKey, setApiKey] = useState('')
  const [busy, setBusy] = useState(false)
  const [note, setNote] = useState('')

  const save = async () => {
    if (!name.trim() || !baseUrl.trim()) return
    setBusy(true)
    setNote('')
    try {
      await api('/api/settings/providers', {
        method: 'PUT',
        body: JSON.stringify({ name: name.trim(), base_url: baseUrl.trim(), api_key: apiKey.trim() || null }),
      })
      setNote('saved - takes effect on the next call, no restart')
      // Test it immediately: a provider saved but unreachable is worth knowing
      // about now rather than when a run fails.
      await models.load(name.trim())
      setName('')
      setBaseUrl('')
      setApiKey('')
      onSaved()
    } catch (e) {
      setNote(String(e))
    } finally {
      setBusy(false)
    }
  }

  const preset = (p: (typeof PROVIDER_PRESETS)[number]) => {
    setName(p.name)
    setBaseUrl(p.base_url)
    setNote(p.note)
  }

  return (
    <div className="rounded border border-slate-800 bg-slate-900/40 p-3 space-y-2">
      <div className="flex items-center gap-2 flex-wrap">
        <span className="text-[11px] text-slate-500">presets:</span>
        {PROVIDER_PRESETS.map((p) => (
          <button
            key={p.name}
            data-tour={`preset-${p.name}`}
            onClick={() => preset(p)}
            className="rounded border border-slate-700 bg-slate-900 hover:bg-slate-800 px-2 py-0.5 text-[11px] text-slate-300"
          >
            {p.name}
          </button>
        ))}
      </div>
      <div className="grid grid-cols-3 gap-2">
        <input
          placeholder="provider name (e.g. deepseek)"
          value={name}
          onChange={(e) => setName(e.target.value)}
          className="rounded bg-slate-950 border border-slate-700 px-2 py-1 text-xs text-slate-200"
        />
        <input
          placeholder="base URL"
          value={baseUrl}
          onChange={(e) => setBaseUrl(e.target.value)}
          className="rounded bg-slate-950 border border-slate-700 px-2 py-1 text-xs text-slate-200"
        />
        <input
          placeholder="API key (optional)"
          type="password"
          value={apiKey}
          onChange={(e) => setApiKey(e.target.value)}
          className="rounded bg-slate-950 border border-slate-700 px-2 py-1 text-xs text-slate-200"
        />
      </div>
      <div className="flex items-center gap-2">
        <button
          disabled={busy || !name.trim() || !baseUrl.trim()}
          onClick={() => void save()}
          className="rounded bg-emerald-700 hover:bg-emerald-600 disabled:bg-slate-800 px-3 py-1 text-xs"
        >
          Save provider
        </button>
        {note && <span className="text-[11px] text-lime-300">{note}</span>}
      </div>
    </div>
  )
}

function RoleRow({ name, r }: { name: string; r: RoleView }) {
  return (
    <div className="rounded border border-slate-800 bg-slate-900/60 px-3 py-2 flex items-center gap-3">
      <span className="text-sm text-slate-200 w-24">{name}</span>
      <span className="text-[11px] text-slate-500">{r.provider}</span>
      <span className="text-[11px] font-mono text-slate-400">{r.model}</span>
    </div>
  )
}

function AddRoleForm({ onSaved }: { onSaved: () => void }) {
  const [name, setName] = useState('')
  const [provider, setProvider] = useState('')
  const [model, setModel] = useState('')
  const [busy, setBusy] = useState(false)
  const [note, setNote] = useState('')

  const save = async () => {
    if (!name.trim() || !provider.trim() || !model.trim()) return
    setBusy(true)
    setNote('')
    try {
      await api('/api/settings/roles', {
        method: 'PUT',
        body: JSON.stringify({ name: name.trim(), provider: provider.trim(), model: model.trim() }),
      })
      setNote('saved - overrides both the static config and any tuned-model promotion')
      setName('')
      setProvider('')
      setModel('')
      onSaved()
    } catch (e) {
      setNote(String(e))
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="rounded border border-slate-800 bg-slate-900/40 p-3 space-y-2">
      <div className="grid grid-cols-3 gap-2">
        <input
          placeholder="role (e.g. planner)"
          value={name}
          onChange={(e) => setName(e.target.value)}
          className="rounded bg-slate-950 border border-slate-700 px-2 py-1 text-xs text-slate-200"
        />
        <input
          placeholder="provider name"
          value={provider}
          onChange={(e) => setProvider(e.target.value)}
          className="rounded bg-slate-950 border border-slate-700 px-2 py-1 text-xs text-slate-200"
        />
        <input
          placeholder="model"
          value={model}
          onChange={(e) => setModel(e.target.value)}
          className="rounded bg-slate-950 border border-slate-700 px-2 py-1 text-xs text-slate-200"
        />
      </div>
      <div className="flex items-center gap-2">
        <button
          disabled={busy || !name.trim() || !provider.trim() || !model.trim()}
          onClick={() => void save()}
          className="rounded bg-emerald-700 hover:bg-emerald-600 disabled:bg-slate-800 px-3 py-1 text-xs"
        >
          Save role override
        </button>
        {note && <span className="text-[11px] text-lime-300">{note}</span>}
      </div>
    </div>
  )
}

interface RepoView {
  full_name: string
  private: boolean
  default_branch: string
}

function GitHubSection() {
  const [token, setToken] = useState('')
  const [busy, setBusy] = useState(false)
  const [note, setNote] = useState('')
  const [repos, setRepos] = useState<RepoView[] | null>(null)

  const connect = async () => {
    if (!token.trim()) return
    setBusy(true)
    setNote('')
    try {
      await api('/api/repos/connect', { method: 'POST', body: JSON.stringify({ token: token.trim() }) })
      setToken('')
      setNote('connected - listing repositories...')
      const r = await api<{ repos: RepoView[] }>('/api/repos/list')
      setRepos(r.repos)
      setNote(`connected — ${r.repos.length} repositories`)
    } catch (e) {
      setNote(String(e))
    } finally {
      setBusy(false)
    }
  }

  return (
    <section>
      <h3 className="text-xs uppercase tracking-wide text-slate-500 mb-2">
        GitHub connection — WP-06, patch → pull request
      </h3>
      <p className="text-[11px] text-slate-600 mb-2">
        Paste a personal access token (repo scope). Not full OAuth — see{' '}
        <code>src/sia/plugins/connectors/github.py</code> for why. The token is stored via the
        existing secret broker and never returned by any endpoint.
      </p>
      <div className="rounded border border-slate-800 bg-slate-900/40 p-3 space-y-2">
        <div className="flex gap-2">
          <input
            placeholder="ghp_..."
            type="password"
            value={token}
            onChange={(e) => setToken(e.target.value)}
            className="flex-1 rounded bg-slate-950 border border-slate-700 px-2 py-1 text-xs text-slate-200"
          />
          <button
            disabled={busy || !token.trim()}
            onClick={() => void connect()}
            className="rounded bg-emerald-700 hover:bg-emerald-600 disabled:bg-slate-800 px-3 py-1 text-xs"
          >
            Connect
          </button>
        </div>
        {note && <p className="text-[11px] text-lime-300">{note}</p>}
      </div>
      {repos && repos.length > 0 && (
        <ul className="mt-2 space-y-1">
          {repos.map((r) => (
            <li key={r.full_name} className="rounded border border-slate-800 bg-slate-900/60 px-3 py-1.5 flex items-center gap-2">
              <span className="text-xs text-slate-200 font-mono">{r.full_name}</span>
              {r.private && <span className="text-[10px] rounded px-1 border border-amber-700 text-amber-400">private</span>}
              <span className="text-[10px] text-slate-500 ml-auto">{r.default_branch}</span>
            </li>
          ))}
        </ul>
      )}
    </section>
  )
}

/** WP-19: pick one provider+model and apply it to every role at once.
 *
 * Per-role overrides still exist below for anyone who needs them, but the
 * common operator question is "which model is this thing using", and that
 * should be one control rather than seven. */
const ALL_ROLES = ['default', 'planner', 'coder', 'tester', 'debugger', 'verifier', 'researcher']

function ActiveModelSection({
  providers,
  configured,
  models,
  onSaved,
}: {
  providers: Record<string, ProviderView>
  configured: string[]
  models: ReturnType<typeof useProviderModels>
  onSaved: () => void
}) {
  const [provider, setProvider] = useState('')
  const [model, setModel] = useState('')
  const [busy, setBusy] = useState(false)
  const [note, setNote] = useState('')

  const known = models.byProvider[provider]
  const options = known?.status === 'ok' ? known.models : []
  const chosen = options.find((m) => m.id === model)
  // A provider that cannot list models is usable, just not browsable.
  const freeText = known != null && known.status !== 'ok'

  const apply = async () => {
    if (!provider.trim() || !model.trim()) return

    // Confirm whenever we cannot positively establish the model is free. A
    // hand-typed model (provider does not list them) is unknown by definition.
    if (chosen?.cost === 'subscription') {
      const proceed = window.confirm(
        `"${model}" runs through the Claude CLI and counts against your Claude plan's usage.\n\n` +
          'Each run will ask for a Claude auth token (from `claude setup-token`) unless the ' +
          'CLI on the server is already logged in. The token is used for that run only and ' +
          'is never stored.\n\nMake it active for all roles?',
      )
      if (!proceed) return
    }
    const confirmedFree = chosen != null && chosen.cost !== 'unknown'
    if (!confirmedFree) {
      const proceed = window.confirm(
        `"${model}" on "${provider}" is not confirmed free.\n\n` +
          'This provider publishes no pricing here, so it may bill per token on ' +
          'every run.\n\nMake it active for all roles anyway?',
      )
      if (!proceed) return
    }

    setBusy(true)
    setNote('')
    try {
      for (const role of ALL_ROLES) {
        await api('/api/settings/roles', {
          method: 'PUT',
          body: JSON.stringify({ name: role, provider: provider.trim(), model: model.trim() }),
        })
      }
      setNote(`active for all ${ALL_ROLES.length} roles — next call, no restart`)
      onSaved()
    } catch (e) {
      setNote(String(e))
    } finally {
      setBusy(false)
    }
  }

  return (
    <section>
      <h3 className="text-xs uppercase tracking-wide text-slate-500 mb-2">
        Active model — applies to every role at once
      </h3>
      <div className="rounded border border-slate-800 bg-slate-900/40 p-3 space-y-2">
        <div className="grid grid-cols-3 gap-2">
          <select
            value={provider}
            onChange={(e) => {
              setProvider(e.target.value)
              setModel('')
              if (e.target.value) void models.load(e.target.value)
            }}
            className="rounded bg-slate-950 border border-slate-700 px-2 py-1 text-xs text-slate-200"
          >
            <option value="">choose a provider…</option>
            {Object.keys(providers).map((n) => (
              <option key={n} value={n}>{n}</option>
            ))}
            {configured
              .filter((n) => !(n in providers))
              .map((n) => (
                <option key={n} value={n}>{n} (from config)</option>
              ))}
            {PROVIDER_PRESETS.filter((p) => !(p.name in providers) && !configured.includes(p.name)).map(
              (p) => (
                <option key={p.name} value={p.name}>{p.name} (preset)</option>
              ),
            )}
          </select>

          {freeText ? (
            <input
              placeholder="model name"
              value={model}
              onChange={(e) => setModel(e.target.value)}
              className="rounded bg-slate-950 border border-slate-700 px-2 py-1 text-xs text-slate-200"
            />
          ) : (
            <select
              value={model}
              onChange={(e) => setModel(e.target.value)}
              disabled={options.length === 0}
              className="rounded bg-slate-950 border border-slate-700 px-2 py-1 text-xs text-slate-200 disabled:text-slate-600"
            >
              <option value="">
                {models.loading === provider ? 'loading models…' : 'choose a model…'}
              </option>
              {options.map((m) => (
                <option key={m.id} value={m.id}>
                  {m.id}{m.cost === 'unknown' ? '  (cost unknown)' : `  (${m.cost})`}
                </option>
              ))}
            </select>
          )}

          <button
            disabled={busy || !provider.trim() || !model.trim()}
            onClick={() => void apply()}
            className="rounded bg-emerald-700 hover:bg-emerald-600 disabled:bg-slate-800 px-3 py-1 text-xs"
          >
            Make active
          </button>
        </div>

        <div className="flex items-center gap-2 flex-wrap">
          {chosen && <CostBadge cost={chosen.cost} />}
          {known && <StatusLine r={known} />}
          {note && <span className="text-[11px] text-lime-300">{note}</span>}
        </div>

        <p className="text-[11px] text-slate-600">
          Cost is a hint, not a price: providers publish none here. “local” runs on this
          machine, “free” means the provider named it so, “cost unknown” means check with them.
        </p>
      </div>
    </section>
  )
}

export default function SettingsModal({ onClose }: { onClose: () => void }) {
  const [providers, setProviders] = useState<Record<string, ProviderView>>({})
  const [configured, setConfigured] = useState<string[]>([])
  const [roles, setRoles] = useState<Record<string, RoleView>>({})
  const models = useProviderModels()

  const refresh = useCallback(() => {
    void api<{ providers: Record<string, ProviderView>; configured?: Record<string, { kind: string }> }>(
      '/api/settings/providers',
    )
      .then((r) => {
        setProviders(r.providers)
        setConfigured(Object.keys(r.configured ?? {}))
      })
      .catch(() => {})
    void api<{ roles: Record<string, RoleView> }>('/api/settings/roles')
      .then((r) => setRoles(r.roles))
      .catch(() => {})
  }, [])

  useEffect(() => {
    refresh()
  }, [refresh])

  return (
    <div className="fixed inset-0 bg-black/70 flex items-center justify-center z-50" onClick={onClose}>
      <div
        className="w-[80%] max-w-3xl max-h-[85vh] rounded-lg border border-slate-700 bg-slate-950 flex flex-col"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="flex items-center justify-between px-4 h-10 border-b border-slate-800 shrink-0">
          <span className="font-semibold text-sm">Settings — model, providers, roles &amp; connected repositories</span>
          <button onClick={onClose} className="text-slate-500 hover:text-slate-300 text-sm">close</button>
        </div>

        <div className="flex-1 overflow-y-auto p-4 space-y-6">
          <ActiveModelSection providers={providers} configured={configured} models={models} onSaved={refresh} />

          <GitHubSection />

          <section>
            <h3 className="text-xs uppercase tracking-wide text-slate-500 mb-2">
              Providers ({Object.keys(providers).length}) — keys are never shown again after saving
            </h3>
            <div className="space-y-1 mb-2">
              {Object.entries(providers).map(([name, p]) => (
                <ProviderRow key={name} name={name} p={p} />
              ))}
              {Object.keys(providers).length === 0 && (
                <p className="text-xs text-slate-600">
                  None configured at runtime yet — provider keys come from config/settings.yaml or .env.
                </p>
              )}
            </div>
            <AddProviderForm onSaved={refresh} models={models} />
          </section>

          <section>
            <h3 className="text-xs uppercase tracking-wide text-slate-500 mb-2">
              Role overrides ({Object.keys(roles).length}) — outranks both static config and tuned-model promotion
            </h3>
            <div className="space-y-1 mb-2">
              {Object.entries(roles).map(([name, r]) => (
                <RoleRow key={name} name={name} r={r} />
              ))}
              {Object.keys(roles).length === 0 && (
                <p className="text-xs text-slate-600">None yet — every role uses its config/settings.yaml default.</p>
              )}
            </div>
            <AddRoleForm onSaved={refresh} />
          </section>
        </div>
      </div>
    </div>
  )
}
