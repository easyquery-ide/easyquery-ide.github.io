import { useCallback, useEffect, useState, type FormEvent } from 'react'
import { message, request } from '../lib/api'

type Provider = 'gemini' | 'openai' | 'anthropic' | 'openai_compatible' | 'github_copilot'
type Settings = { provider: Provider; model: string; api_base: string | null; key_hint: string }
type Device = { device_code: string; user_code: string; expires_in: number; interval: number }
type TestResult = { ok: boolean; error: string | null; models: string[] }

export default function SharedAiSettings({ base }: { base: string }) {
  const [current, setCurrent] = useState<Settings | null>(null)
  const [provider, setProvider] = useState<Provider>('gemini')
  const [model, setModel] = useState('')
  const [apiBase, setApiBase] = useState('')
  const [apiKey, setApiKey] = useState('')
  const [device, setDevice] = useState<Device | null>(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [note, setNote] = useState('')
  const [githubEnabled, setGithubEnabled] = useState(false)

  const call = useCallback(async <T,>(path: string, body: object = {}, signal?: AbortSignal): Promise<T> => {
    return request<T>(`${base}/ai/shared/${path}`, {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body), signal,
    })
  }, [base])

  useEffect(() => {
    const controller = new AbortController()
    Promise.all([
      call<Settings | null>('settings', {}, controller.signal),
      call<{ enabled: boolean }>('github', {}, controller.signal),
    ]).then(([settings, github]) => {
      if (controller.signal.aborted) return
      setCurrent(settings)
      setGithubEnabled(github.enabled)
      if (settings) { setProvider(settings.provider); setModel(settings.model); setApiBase(settings.api_base ?? '') }
    }).catch((err: unknown) => { if (!controller.signal.aborted) setError(message(err)) })
    return () => controller.abort()
  }, [call])

  const payload = {
    provider, model: model.trim() || null,
    api_base: provider === 'openai_compatible' ? apiBase.trim() : null,
    api_key: apiKey || null,
  }

  async function perform(action: () => Promise<void>) {
    if (busy) return
    setBusy(true); setError(''); setNote('')
    try { await action() } catch (err) { setError(message(err)) } finally { setBusy(false) }
  }

  async function save(event: FormEvent) {
    event.preventDefault()
    await perform(async () => {
      const settings = await call<Settings>('settings/save', { settings: payload })
      setCurrent(settings); setApiKey(''); setNote('Saved for both EasyQuery and the IDE.')
    })
  }

  return <section aria-label="Shared AI settings">
    <h3>Shared AI model settings</h3>
    <p>Changes apply to your account in both EasyQuery and the IDE. Keys are encrypted and stored by EasyQuery.</p>
    {current && <p>Current: {current.provider} · {current.model} · {current.key_hint}</p>}
    <form onSubmit={(event) => void save(event)}>
      <label>Shared AI provider <select value={provider} disabled={busy} onChange={(event) => {
        const value = event.target.value
        if (value === 'gemini' || value === 'openai' || value === 'anthropic' || value === 'openai_compatible' || value === 'github_copilot') setProvider(value)
        setApiKey(''); setDevice(null)
      }}>
        <option value="gemini">Gemini</option><option value="openai">OpenAI</option><option value="anthropic">Anthropic</option>
        <option value="openai_compatible">OpenAI-compatible</option><option value="github_copilot">GitHub Copilot</option>
      </select></label>
      <label>Shared AI model <input value={model} maxLength={200} disabled={busy} onChange={(event) => setModel(event.target.value)} /></label>
      {provider === 'openai_compatible' && <label>Provider endpoint <input value={apiBase} maxLength={500} disabled={busy} onChange={(event) => setApiBase(event.target.value)} /></label>}
      {provider !== 'github_copilot' && <label>Shared provider API key <input type="password" autoComplete="off" value={apiKey} maxLength={1000} disabled={busy} onChange={(event) => setApiKey(event.target.value)} /></label>}
      <button type="submit" disabled={busy || !model.trim()}>Save shared AI settings</button>
      <button type="button" disabled={busy} onClick={() => void perform(async () => {
        const result = await call<TestResult>('settings/test', { settings: payload })
        setNote(result.ok ? `Provider available${result.models.length ? ` · ${result.models.length} models` : ''}` : result.error || 'Provider test failed')
      })}>Test shared provider</button>
      {current && <button type="button" disabled={busy} onClick={() => {
        if (window.confirm('Remove this shared AI configuration from both apps?')) void perform(async () => {
          await call('settings/delete'); setCurrent(null); setApiKey(''); setNote('Shared AI settings removed.')
        })
      }}>Remove shared AI settings</button>}
    </form>
    {provider === 'github_copilot' && (githubEnabled
      ? <div>
        <button type="button" disabled={busy} onClick={() => void perform(async () => {
          setDevice(await call<Device>('github/start'))
        })}>Sign in with GitHub</button>
        {device && <>
          <p>Open <a href="https://github.com/login/device" target="_blank" rel="noreferrer">GitHub device sign-in</a> and enter {device.user_code}.</p>
          <button type="button" disabled={busy} onClick={() => void perform(async () => {
            const result = await call<{ status: string }>('github/poll', { device_code: device.device_code })
            if (result.status === 'connected') {
              const settings = await call<Settings | null>('settings')
              setCurrent(settings); setDevice(null)
              if (settings) { setProvider(settings.provider); setModel(settings.model) }
              setNote('GitHub Copilot is connected for both apps.')
            } else if (result.status === 'pending' || result.status === 'slow_down') {
              setNote('Authorization is pending. Wait before checking again.')
            } else { setDevice(null); setError(`GitHub sign-in ${result.status}.`) }
          })}>Check GitHub authorization</button>
        </>}
      </div>
      : <p>GitHub Copilot sign-in is not enabled by the operator.</p>)}
    {note && <p role="status">{note}</p>}
    {error && <p role="alert">{error}</p>}
  </section>
}
