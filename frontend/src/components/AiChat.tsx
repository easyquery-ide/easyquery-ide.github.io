import { useEffect, useRef, useState, type FormEvent } from 'react'
import { message, request } from '../lib/api'
import SharedAiSettings from './SharedAiSettings'

type Provider = 'openai' | 'anthropic' | 'gemini'
type ChatMessage = { role: 'user' | 'assistant'; content: string; truncated?: boolean }
type Config = { providers: Provider[]; available_providers: Provider[]; enabled: boolean; can_manage: boolean; shared_available?: boolean }
type Answer = { text: string; truncated: boolean }

function recentMessages(messages: ChatMessage[], next: string, limit = 9): { role: 'user' | 'assistant'; content: string }[] {
  const recent: { role: 'user' | 'assistant'; content: string }[] = [{ role: 'user', content: next }]
  let size = next.length
  for (let index = messages.length - 2; index >= 0 && recent.length < limit; index -= 2) {
    const user = messages[index]
    const assistant = messages[index + 1]
    if (user.content.length > 4000 || assistant.content.length > 4000 || size + user.content.length + assistant.content.length > 20_000) break
    recent.unshift({ role: 'user', content: user.content }, { role: 'assistant', content: assistant.content })
    size += user.content.length + assistant.content.length
  }
  return recent
}

export default function AiChat({ base, sql, onApply, applyDisabled }: {
  base: string
  sql: string
  onApply: (sql: string) => void
  applyDisabled: boolean
}) {
  const [open, setOpen] = useState(false)
  const [config, setConfig] = useState<Config | null>(null)
  const [configError, setConfigError] = useState('')
  const [configAttempt, setConfigAttempt] = useState(0)
  const [provider, setProvider] = useState<Provider | ''>('')
  const [model, setModel] = useState('')
  const [key, setKey] = useState('')
  const [consent, setConsent] = useState(false)
  const [includeSql, setIncludeSql] = useState(false)
  const [prompt, setPrompt] = useState('')
  const [messages, setMessages] = useState<ChatMessage[]>([])
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const pending = useRef<AbortController | null>(null)
  const selected = provider && config?.providers.includes(provider) ? provider : config?.providers[0] ?? ''

  useEffect(() => {
    if (!open) return
    const controller = new AbortController()
    request<Config>(`${base}/ai/config`, { signal: controller.signal })
      .then((data) => { if (!controller.signal.aborted) { setConfig(data); setConfigError('') } })
      .catch((err: unknown) => { if (!controller.signal.aborted) setConfigError(message(err)) })
    return () => controller.abort()
  }, [base, open, configAttempt])
  useEffect(() => () => pending.current?.abort(), [])

  async function send(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (busy || !selected || !key || !model.trim() || !prompt.trim() || !consent || (includeSql && sql.length > 20_000)) return
    const text = prompt.trim()
    const controller = new AbortController()
    pending.current = controller
    setBusy(true)
    setError('')
    try {
      const answer = await request<Answer>(`${base}/ai/chat`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          provider: selected, model: model.trim(), api_key: key, consent: true,
          messages: recentMessages(messages, text), ...(includeSql ? { editor_sql: sql } : {}),
        }),
        signal: controller.signal,
      })
      if (!controller.signal.aborted) {
        setMessages((items) => [...items, { role: 'user', content: text }, { role: 'assistant', content: answer.text, truncated: answer.truncated }])
        setPrompt('')
      }
    } catch (err) {
      if (!controller.signal.aborted) setError(message(err))
    } finally {
      if (!controller.signal.aborted) setBusy(false)
      if (pending.current === controller) pending.current = null
    }
  }

  async function setOrganizationAi(enabled: boolean) {
    if (busy) return
    if (enabled && !window.confirm('Allow organization members to send prompts and selected SQL to enabled external AI providers?')) return
    const controller = new AbortController()
    pending.current = controller
    setBusy(true)
    setError('')
    try {
      const updated = await request<Config>(`${base}/ai/config`, {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ enabled }),
        signal: controller.signal,
      })
      if (!controller.signal.aborted) {
        setConfig(updated)
        if (!enabled) { setKey(''); setConsent(false); setMessages([]) }
      }
    } catch (err) {
      if (!controller.signal.aborted) setError(message(err))
    } finally {
      if (!controller.signal.aborted) setBusy(false)
      if (pending.current === controller) pending.current = null
    }
  }

  return (
    <details className="ai-chat" onToggle={(event) => {
      const isOpen = event.currentTarget.open
      setOpen(isOpen)
      if (!isOpen) { pending.current?.abort(); pending.current = null; setBusy(false); setKey(''); setConsent(false); setConfig(null); setConfigError('') }
    }}>
      <summary>AI chat</summary>
      {open && <>
        {!config && !configError && <p>Loading AI settings…</p>}
        {configError && <><p role="alert">{configError}</p><button type="button" onClick={() => { setConfigError(''); setConfigAttempt((value) => value + 1) }}>Retry AI settings</button></>}
        {config && !config.available_providers.length && !config.shared_available && <p>AI is disabled by the operator.</p>}
        {config && (config.available_providers.length > 0 || config.shared_available) && !config.enabled && <p>AI is disabled for this organization.</p>}
        {config?.can_manage && (config.available_providers.length > 0 || config.shared_available || config.enabled) && (
          <button type="button" disabled={busy} onClick={() => void setOrganizationAi(!config.enabled)}>
            {config.enabled ? 'Disable AI for organization' : 'Enable AI for organization'}
          </button>
        )}
        {config?.shared_available && <SharedAiSettings base={base} />}
        {config?.shared_available && config.enabled && <SharedChat base={base} sql={sql} onApply={onApply} applyDisabled={applyDisabled} />}
        {config && !config.shared_available && config.providers.length > 0 && <>
          <p>Messages, recent chat history and any selected editor SQL are sent to the chosen external provider. Result rows and catalog metadata are not sent automatically. Do not enter credentials in messages or SQL.</p>
          <p>Your provider API key stays in this browser session and is sent to the IDE server for each request; it is not saved. Follow-ups include up to eight recent messages; longer or older messages may be omitted.</p>
          <form onSubmit={(event) => void send(event)}>
            <div className="workspace-toolbar">
              <label>AI provider <select value={selected} disabled={busy} onChange={(event) => {
                if (messages.length && !window.confirm('Changing provider clears this conversation and API key. Continue?')) return
                const next = event.target.value
                if (next === 'openai' || next === 'anthropic' || next === 'gemini') setProvider(next)
                setKey(''); setConsent(false); setMessages([]); setError('')
              }}>
                {config.providers.map((item) => <option key={item} value={item}>{item}</option>)}
              </select></label>
              <label>Model <input value={model} maxLength={120} disabled={busy} onChange={(event) => setModel(event.target.value)} /></label>
              <label>Provider API key <input type="password" autoComplete="off" value={key} maxLength={2000} disabled={busy} onChange={(event) => setKey(event.target.value)} /></label>
              <button type="button" disabled={busy || !key} onClick={() => { setKey(''); setConsent(false) }}>Clear key</button>
            </div>
            <label><input type="checkbox" checked={includeSql} disabled={busy} onChange={(event) => setIncludeSql(event.target.checked)} /> Include current editor SQL</label>
            {includeSql && sql.length > 20_000 && <p role="alert">Editor SQL exceeds the 20,000-character AI limit.</p>}
            <label><input type="checkbox" checked={consent} disabled={busy} onChange={(event) => setConsent(event.target.checked)} /> I consent to sending this context to the selected provider.</label>
            <label>Message <textarea value={prompt} maxLength={4000} disabled={busy} onChange={(event) => setPrompt(event.target.value)} /></label>
            <button type="submit" disabled={busy || !selected || !model.trim() || !key || !prompt.trim() || !consent || (includeSql && sql.length > 20_000)}>{busy ? 'Waiting for AI…' : 'Send to AI'}</button>
          </form>
          <div role="log" aria-label="AI conversation">{messages.map((item, index) => {
            const proposed = item.role === 'assistant' ? /```(?:sql)?\s*\n([\s\S]*?)```/i.exec(item.content)?.[1]?.trim() : undefined
            return <div key={index}>
              <strong>{item.role === 'user' ? 'You' : 'AI'}</strong>
              {item.truncated && <p>Response incomplete: the provider reached its output limit.</p>}
              <pre>{item.content}</pre>
              {proposed && <button type="button" disabled={applyDisabled} onClick={() => {
                if (!sql || window.confirm('Replace the current editor SQL with this AI proposal?')) onApply(proposed)
              }}>Use proposed SQL</button>}
            </div>
          })}</div>
          {messages.length > 0 && <button type="button" disabled={busy} onClick={() => setMessages([])}>Clear conversation</button>}
        </>}
        {error && <p role="alert">{error}</p>}
      </>}
    </details>
  )
}

function SharedChat({ base, sql, onApply, applyDisabled }: {
  base: string
  sql: string
  onApply: (value: string) => void
  applyDisabled: boolean
}) {
  const [prompt, setPrompt] = useState('')
  const [messages, setMessages] = useState<ChatMessage[]>([])
  const [includeSql, setIncludeSql] = useState(false)
  const [consent, setConsent] = useState(false)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const pending = useRef<AbortController | null>(null)
  useEffect(() => () => pending.current?.abort(), [])

  async function send(event: FormEvent) {
    event.preventDefault()
    if (busy || !prompt.trim() || !consent || (includeSql && sql.length > 20_000)) return
    const text = prompt.trim()
    const controller = new AbortController()
    pending.current = controller
    setBusy(true); setError('')
    try {
      const answer = await request<Answer>(`${base}/ai/shared-chat`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ consent: true, messages: recentMessages(messages, text, 5), ...(includeSql ? { editor_sql: sql } : {}) }),
        signal: controller.signal,
      })
      if (!controller.signal.aborted) {
        setMessages((items) => [...items, { role: 'user', content: text }, { role: 'assistant', content: answer.text }])
        setPrompt('')
      }
    } catch (err) {
      if (!controller.signal.aborted) setError(message(err))
    } finally {
      if (!controller.signal.aborted) setBusy(false)
      if (pending.current === controller) pending.current = null
    }
  }

  return <section aria-label="Shared AI chat">
    <p>Messages, up to four recent messages and selected SQL go through EasyQuery to your configured provider. If no personal key is configured, EasyQuery may use its budgeted platform model. Result rows and catalog metadata are not sent automatically.</p>
    <form onSubmit={(event) => void send(event)}>
      <label><input type="checkbox" checked={includeSql} disabled={busy} onChange={(event) => setIncludeSql(event.target.checked)} /> Include current editor SQL</label>
      {includeSql && sql.length > 20_000 && <p role="alert">Editor SQL exceeds the 20,000-character AI limit.</p>}
      <label><input type="checkbox" checked={consent} disabled={busy} onChange={(event) => setConsent(event.target.checked)} /> I consent to sending this context to the configured provider.</label>
      <label>Message <textarea value={prompt} maxLength={4000} disabled={busy} onChange={(event) => setPrompt(event.target.value)} /></label>
      <button type="submit" disabled={busy || !prompt.trim() || !consent || (includeSql && sql.length > 20_000)}>{busy ? 'Waiting for AI…' : 'Send to AI'}</button>
    </form>
    <div role="log" aria-label="AI conversation">{messages.map((item, index) => {
      const proposed = item.role === 'assistant' ? /```(?:sql)?\s*\n([\s\S]*?)```/i.exec(item.content)?.[1]?.trim() : undefined
      return <div key={index}><strong>{item.role === 'user' ? 'You' : 'AI'}</strong><pre>{item.content}</pre>
        {proposed && <button type="button" disabled={applyDisabled} onClick={() => {
          if (!sql || window.confirm('Replace the current editor SQL with this AI proposal?')) onApply(proposed)
        }}>Use proposed SQL</button>}
      </div>
    })}</div>
    {messages.length > 0 && <button type="button" disabled={busy} onClick={() => setMessages([])}>Clear conversation</button>}
    {error && <p role="alert">{error}</p>}
  </section>
}
