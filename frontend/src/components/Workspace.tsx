import { useCallback, useEffect, useRef, useState, type FormEvent } from 'react'
import SqlEditor, { type EditorStatus, type SqlSchema } from './SqlEditor'
import CatalogExplorer from './CatalogExplorer'
import { message, request } from '../lib/api'
import { suggestName } from '../lib/savedSql'

type Connection = {
  id: string
  name: string
  dialect: 'postgres' | 'bigquery'
  can_manage: boolean
}
type Job = { id: string; status: string; error_code: string | null; elapsed_ms?: number }
type ProviderStatus = { job_id: string; status: 'pending' | 'running' | 'succeeded' | 'failed' | 'cancelled' }
type Estimate = { bytes_processed: number | null; maximum_bytes_billed: number; confirmation_required: boolean; receipt: string | null }
type Approval = { sql: string; connectionId: string; estimate: Estimate; receipt: string }
type SavedItem = { id: string; name: string; version: number }
type SavedQuery = SavedItem & { sql: string; connection_id: string | null; dialect: 'postgres' | 'bigquery' }
type SavedVersion = { version: number; sql: string; saved_at: string }
type Result = {
  schema: { name: string; type: string }[]
  rows: unknown[][]
  offset: number
  row_count: number
  truncated: boolean
  has_more: boolean
}

const activeStatuses = new Set(['queued', 'submitting', 'running', 'cancel_requested'])
const pageSize = 100

function cell(value: unknown): string {
  if (value === null) return 'null'
  return typeof value === 'object' ? JSON.stringify(value) : String(value)
}

export default function Workspace({ tenantId, onDirtyChange }: { tenantId: string; onDirtyChange: (dirty: boolean) => void }) {
  const base = `/api/organizations/${encodeURIComponent(tenantId)}`
  const [connections, setConnections] = useState<Connection[]>([])
  const [connectionId, setConnectionId] = useState('')
  const [loadingConnections, setLoadingConnections] = useState(true)
  const [catalogOpen, setCatalogOpen] = useState(false)
  const [testingConnection, setTestingConnection] = useState(false)
  const [connectionTestMessage, setConnectionTestMessage] = useState('')
  const [managingConnection, setManagingConnection] = useState(false)
  const [showSecretForm, setShowSecretForm] = useState(false)
  const [catalogRevision, setCatalogRevision] = useState(0)
  const [catalogSchema, setCatalogSchema] = useState<{ key: string; schema: SqlSchema | null } | null>(null)
  const [formDialect, setFormDialect] = useState<'postgres' | 'bigquery' | null>(null)
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState('')
  const [sql, setSql] = useState('')
  const [savedItems, setSavedItems] = useState<SavedItem[]>([])
  const [loadingSaved, setLoadingSaved] = useState(true)
  const [savedSearch, setSavedSearch] = useState('')
  const [searchingSql, setSearchingSql] = useState(false)
  const [savedName, setSavedName] = useState('')
  const [openFile, setOpenFile] = useState<SavedQuery | null>(null)
  const [connectionChanged, setConnectionChanged] = useState(false)
  const [savingSql, setSavingSql] = useState(false)
  const [openingSql, setOpeningSql] = useState(false)
  const [loadingVersions, setLoadingVersions] = useState(false)
  const [versions, setVersions] = useState<SavedVersion[] | null>(null)
  const [editorStatus, setEditorStatus] = useState<EditorStatus | null>(null)
  const [job, setJob] = useState<Job | null>(null)
  const [jobDialect, setJobDialect] = useState<'postgres' | 'bigquery' | null>(null)
  const [providerStatus, setProviderStatus] = useState<ProviderStatus | null>(null)
  const [checkingProvider, setCheckingProvider] = useState(false)
  const [ranSql, setRanSql] = useState('')
  const [submitting, setSubmitting] = useState(false)
  const [estimating, setEstimating] = useState(false)
  const [approval, setApproval] = useState<Approval | null>(null)
  const [cancelling, setCancelling] = useState(false)
  const [pollError, setPollError] = useState('')
  const [offset, setOffset] = useState(0)
  const [resultAttempt, setResultAttempt] = useState(0)
  const [loadedResult, setLoadedResult] = useState<{ key: string; data: Result | null } | null>(null)
  const pendingSubmission = useRef<{ connectionId: string; sql: string; key: string } | null>(null)
  const latestEditor = useRef({ sql: '', from: 0, to: 0 })
  const connection = connections.find((item) => item.id === connectionId)
  const catalogKey = `${connectionId}:${catalogRevision}`
  const updateCatalogSchema = useCallback((schema: SqlSchema | null) => {
    setCatalogSchema({ key: catalogKey, schema })
  }, [catalogKey])
  const active = job !== null && activeStatuses.has(job.status)
  const selectedSql = editorStatus ? sql.slice(editorStatus.from, editorStatus.to) : ''
  const runText = selectedSql || sql
  const dirty = openFile
    ? sql !== openFile.sql || savedName !== openFile.name || connectionChanged
    : !!sql || !!savedName
  const jobId = job?.id
  const resultKey = job?.status === 'succeeded' ? `${job.id}:${offset}:${resultAttempt}` : null
  const result = resultKey && loadedResult?.key === resultKey ? loadedResult.data : null
  const resultLoading = resultKey !== null && loadedResult?.key !== resultKey
  const resultFailed = resultKey !== null && loadedResult?.key === resultKey && loadedResult.data === null

  function updateSql(value: string) {
    latestEditor.current.sql = value
    setSql(value)
  }

  function updateEditorStatus(status: EditorStatus) {
    latestEditor.current.from = status.from
    latestEditor.current.to = status.to
    setEditorStatus(status)
  }

  useEffect(() => {
    const controller = new AbortController()
    request<Connection[]>(`${base}/connections`, { signal: controller.signal })
      .then((items) => {
        setConnections(items)
        setConnectionId(items[0]?.id ?? '')
      })
      .catch((err: unknown) => { if (!controller.signal.aborted) setError(message(err)) })
      .finally(() => { if (!controller.signal.aborted) setLoadingConnections(false) })
    return () => controller.abort()
  }, [base])

  useEffect(() => {
    const controller = new AbortController()
    request<SavedItem[]>(`${base}/saved-queries`, { signal: controller.signal })
      .then(setSavedItems)
      .catch((err: unknown) => { if (!controller.signal.aborted) setError(message(err)) })
      .finally(() => { if (!controller.signal.aborted) setLoadingSaved(false) })
    return () => controller.abort()
  }, [base])

  useEffect(() => {
    onDirtyChange(dirty)
    if (!dirty) return
    const warn = (event: BeforeUnloadEvent) => { event.preventDefault() }
    window.addEventListener('beforeunload', warn)
    return () => window.removeEventListener('beforeunload', warn)
  }, [dirty, onDirtyChange])

  useEffect(() => {
    if (!job || !activeStatuses.has(job.status)) return
    const controller = new AbortController()
    let timer: number
    const poll = () => {
      request<Job>(`${base}/queries/${encodeURIComponent(job.id)}`, { signal: controller.signal })
        .then((updated) => { setPollError(''); setJob(updated) })
        .catch((err: unknown) => {
          if (!controller.signal.aborted) {
            setPollError(`Unable to refresh query status: ${message(err)} Retrying…`)
            timer = window.setTimeout(poll, 3000)
          }
        })
    }
    timer = window.setTimeout(poll, 1000)
    return () => { controller.abort(); window.clearTimeout(timer) }
  }, [base, job])

  useEffect(() => {
    if (!jobId || !resultKey) return
    const controller = new AbortController()
    request<Result>(`${base}/queries/${encodeURIComponent(jobId)}/rows?offset=${offset}&limit=${pageSize}`, { signal: controller.signal })
      .then((data) => setLoadedResult({ key: resultKey, data }))
      .catch((err: unknown) => {
        if (!controller.signal.aborted) {
          setError(message(err))
          setLoadedResult({ key: resultKey, data: null })
        }
      })
    return () => controller.abort()
  }, [base, jobId, resultKey, offset])

  async function createConnection(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const form = event.currentTarget
    const data = new FormData(form)
    setSaving(true)
    setError('')
    try {
      let payload: Record<string, unknown>
      if (formDialect === 'postgres') {
        const allowed = String(data.get('allowed_objects') ?? '').split(',').map((item) => item.trim()).filter(Boolean)
        payload = {
          name: data.get('name'), dialect: 'postgres', host: data.get('host'),
          port: Number(data.get('port')), username: data.get('username'),
          database_name: data.get('database_name'), secret: data.get('password'),
          allowed_objects: allowed,
        }
      } else if (formDialect === 'bigquery') {
        const file = data.get('service_account')
        if (!(file instanceof File) || !file.size || file.size > 16384) {
          throw new Error('Choose a service-account JSON file no larger than 16 KiB.')
        }
        payload = {
          name: data.get('name'), dialect: 'bigquery', project_id: data.get('project_id'),
          billing_project: data.get('billing_project'), location: data.get('location'),
          datasets: String(data.get('datasets') ?? '').split(',').map((item) => item.trim()).filter(Boolean),
          secret: await file.text(),
        }
      } else {
        throw new Error('Select a connection type.')
      }
      const created = await request<Connection>(`${base}/connections`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload),
      })
      setConnections((items) => [...items, created])
      setCatalogSchema(null)
      setConnectionId(created.id)
      setConnectionTestMessage('')
      if (openFile) setConnectionChanged(true)
      setFormDialect(null)
    } catch (err) {
      setError(message(err))
    } finally {
      const password = form.elements.namedItem('password')
      if (password instanceof HTMLInputElement) password.value = ''
      const serviceAccount = form.elements.namedItem('service_account')
      if (serviceAccount instanceof HTMLInputElement) serviceAccount.value = ''
      setSaving(false)
    }
  }

  async function testConnection() {
    if (!connection || testingConnection) return
    setTestingConnection(true)
    setConnectionTestMessage('')
    try {
      await request(`${base}/connections/${encodeURIComponent(connection.id)}/catalog?page_size=1`)
      setConnectionTestMessage('Connected; metadata access verified.')
    } catch (err) {
      setConnectionTestMessage(`Connection test failed: ${message(err)}`)
    } finally {
      setTestingConnection(false)
    }
  }

  async function replaceSecret(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (!connection || managingConnection) return
    const form = event.currentTarget
    const data = new FormData(form)
    setManagingConnection(true)
    setError('')
    setConnectionTestMessage('')
    try {
      let secret: string
      if (connection.dialect === 'postgres') {
        secret = String(data.get('password') ?? '')
      } else {
        const file = data.get('service_account')
        if (!(file instanceof File) || !file.size || file.size > 16384) {
          throw new Error('Choose a service-account JSON file no larger than 16 KiB.')
        }
        secret = await file.text()
      }
      if (!secret) throw new Error('A replacement credential is required.')
      await request(`${base}/connections/${encodeURIComponent(connection.id)}/secret`, {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ secret }),
      })
      setCatalogRevision((value) => value + 1)
      setShowSecretForm(false)
      setConnectionTestMessage('Connection credential replaced. Test the connection to verify access.')
    } catch (err) {
      setError(message(err))
    } finally {
      const password = form.elements.namedItem('password')
      if (password instanceof HTMLInputElement) password.value = ''
      const serviceAccount = form.elements.namedItem('service_account')
      if (serviceAccount instanceof HTMLInputElement) serviceAccount.value = ''
      setManagingConnection(false)
    }
  }

  async function deleteConnection() {
    if (!connection || managingConnection || !window.confirm(`Delete "${connection.name}"? Connections with query history cannot be deleted.`)) return
    setManagingConnection(true)
    setError('')
    setConnectionTestMessage('')
    try {
      await request(`${base}/connections/${encodeURIComponent(connection.id)}`, { method: 'DELETE' })
      setConnections((items) => items.filter((item) => item.id !== connection.id))
      setCatalogSchema(null)
      setConnectionId('')
      setShowSecretForm(false)
      if (openFile?.connection_id === connection.id) setConnectionChanged(true)
    } catch (err) {
      setError(message(err))
    } finally {
      setManagingConnection(false)
    }
  }

  async function openSaved(id: string) {
    if (dirty && !window.confirm('Discard unsaved SQL changes?')) return
    setError('')
    setVersions(null)
    if (!id) {
      setOpenFile(null)
      updateSql('')
      setSavedName('')
      setConnectionChanged(false)
      return
    }
    setOpeningSql(true)
    try {
      const saved = await request<SavedQuery>(`${base}/saved-queries/${encodeURIComponent(id)}`)
      setOpenFile(saved)
      updateSql(saved.sql)
      setSavedName(saved.name)
      setConnectionChanged(false)
      setConnectionTestMessage('')
      setShowSecretForm(false)
      setCatalogSchema(null)
      if (saved.connection_id && connections.some((item) => item.id === saved.connection_id)) {
        setConnectionId(saved.connection_id)
      } else {
        setConnectionId('')
        if (saved.connection_id) setError('The saved connection is unavailable. Select an available connection before running.')
      }
    } catch (err) {
      setError(message(err))
    } finally {
      setOpeningSql(false)
    }
  }

  async function searchSaved(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    setSearchingSql(true)
    setError('')
    try {
      const params = new URLSearchParams({ q: savedSearch, limit: '500' })
      const items = await request<SavedItem[]>(`${base}/saved-queries?${params}`)
      setSavedItems(items)
    } catch (err) {
      setError(message(err))
    } finally {
      setSearchingSql(false)
    }
  }

  async function saveSql(asNew = false) {
    if (managingConnection || saving || savingSql || openingSql || loadingSaved || loadingVersions || searchingSql || !sql || !savedName.trim()) return
    setSavingSql(true)
    setError('')
    const payload: Record<string, unknown> = {
      name: savedName, sql, dialect: connection?.dialect ?? openFile?.dialect ?? 'postgres',
    }
    if (!openFile || asNew || connectionChanged) payload.connection_id = connectionId || null
    if (openFile && !asNew) payload.version = openFile.version
    try {
      const target = openFile && !asNew ? `/${encodeURIComponent(openFile.id)}` : ''
      const saved = await request<SavedQuery>(`${base}/saved-queries${target}`, {
        method: target ? 'PUT' : 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload),
      })
      setOpenFile(saved)
      setSavedName(saved.name)
      setConnectionChanged(false)
      setVersions(null)
      setSavedItems((items) => [saved, ...items.filter((item) => item.id !== saved.id)])
    } catch (err) {
      setError(message(err))
    } finally {
      setSavingSql(false)
    }
  }

  async function deleteSaved() {
    if (!openFile || !window.confirm(`Delete "${openFile.name}" and its saved versions?`)) return
    setSavingSql(true)
    setError('')
    try {
      await request<void>(`${base}/saved-queries/${encodeURIComponent(openFile.id)}`, { method: 'DELETE' })
      setSavedItems((items) => items.filter((item) => item.id !== openFile.id))
      setOpenFile(null)
      setSavedName('')
      setConnectionChanged(false)
      setVersions(null)
    } catch (err) {
      setError(message(err))
    } finally {
      setSavingSql(false)
    }
  }

  async function loadVersions() {
    if (!openFile || loadingVersions) return
    setLoadingVersions(true)
    setError('')
    try {
      setVersions(await request<SavedVersion[]>(`${base}/saved-queries/${encodeURIComponent(openFile.id)}/versions`))
    } catch (err) {
      setError(message(err))
    } finally {
      setLoadingVersions(false)
    }
  }

  async function submitSql(connectionId: string, text: string, receipt?: string, confirmed = false) {
    setSubmitting(true)
    setError('')
    setOffset(0)
    if (pendingSubmission.current?.connectionId !== connectionId || pendingSubmission.current.sql !== text) {
      pendingSubmission.current = { connectionId, sql: text, key: crypto.randomUUID() }
    }
    try {
      const submitted = await request<Job>(`${base}/queries`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          connection_id: connectionId, sql: text, idempotency_key: pendingSubmission.current.key,
          ...(receipt ? { estimate_receipt: receipt, confirmed } : {}),
        }),
      })
      pendingSubmission.current = null
      setRanSql(text)
      setJobDialect(connections.find((item) => item.id === connectionId)?.dialect ?? null)
      setProviderStatus(null)
      setJob(submitted)
    } catch (err) {
      setError(`${message(err)} If submission was interrupted, retry the same SQL to avoid duplicate jobs.`)
    } finally {
      setSubmitting(false)
    }
  }

  async function run(text: string) {
    if (!connection || !text.trim() || active || submitting || saving || estimating || checkingProvider || managingConnection || approval) return
    if (connection.dialect === 'postgres') {
      await submitSql(connection.id, text)
      return
    }
    setEstimating(true)
    setError('')
    try {
      const estimate = await request<Estimate>(`${base}/connections/${encodeURIComponent(connection.id)}/estimate`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ sql: text }),
      })
      const current = latestEditor.current
      if ((current.sql.slice(current.from, current.to) || current.sql) !== text) {
        throw new Error('SQL selection changed. Estimate the query again before running.')
      }
      if (estimate.bytes_processed === null) {
        throw new Error('BigQuery could not estimate the scan. The query was not submitted.')
      }
      if (!estimate.receipt) {
        throw new Error(`Estimated scan exceeds the ${estimate.maximum_bytes_billed.toLocaleString()} byte billing cap. The query was not submitted.`)
      }
      if (estimate.confirmation_required || job?.error_code === 'estimate_changed') {
        setApproval({ sql: text, connectionId: connection.id, estimate, receipt: estimate.receipt })
      } else {
        await submitSql(connection.id, text, estimate.receipt)
      }
    } catch (err) {
      setError(message(err))
    } finally {
      setEstimating(false)
    }
  }

  async function confirmApproval() {
    if (!approval || submitting) return
    if (approval.sql !== runText || approval.connectionId !== connectionId) {
      setApproval(null)
      setError('SQL or connection changed. Estimate the query again before running.')
      return
    }
    const accepted = approval
    setApproval(null)
    await submitSql(accepted.connectionId, accepted.sql, accepted.receipt, true)
  }

  async function cancel() {
    if (!job || !active || cancelling) return
    setCancelling(true)
    setError('')
    try {
      const updated = await request<Job>(`${base}/queries/${encodeURIComponent(job.id)}/cancel`, { method: 'POST' })
      setJob(updated)
    } catch (err) {
      setError(message(err))
    } finally {
      setCancelling(false)
    }
  }

  async function checkProvider() {
    if (!job || checkingProvider) return
    setCheckingProvider(true)
    setError('')
    try {
      setProviderStatus(await request<ProviderStatus>(
        `${base}/queries/${encodeURIComponent(job.id)}/provider-status`,
      ))
    } catch (err) {
      setError(message(err))
    } finally {
      setCheckingProvider(false)
    }
  }

  return (
    <section className="workspace" aria-label="SQL workspace" onKeyDown={(event) => {
      if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === 's') {
        event.preventDefault()
        void saveSql()
      }
    }}>
      <aside className="workspace-sidebar">
        <h2>Connections</h2>
        {loadingConnections ? <p>Loading connections…</p> : (
          <label>
            Active connection
            <select value={connectionId} onChange={(event) => {
              setCatalogSchema(null)
              setConnectionId(event.target.value)
              setConnectionTestMessage('')
              setShowSecretForm(false)
              if (openFile) setConnectionChanged(event.target.value !== (openFile.connection_id ?? ''))
            }} disabled={active || submitting || estimating || saving || savingSql || openingSql || testingConnection || managingConnection || !!approval}>
              <option value="">{connections.length ? 'Select a connection' : 'No connections'}</option>
              {connections.map((item) => <option key={item.id} value={item.id}>{item.name} ({item.dialect})</option>)}
            </select>
          </label>
        )}
        {connection && (
          <>
            <button type="button" disabled={testingConnection || managingConnection || saving || savingSql || openingSql || !!formDialect || showSecretForm} onClick={() => void testConnection()}>
              {testingConnection ? 'Testing connection…' : 'Test connection'}
            </button>
            {connectionTestMessage && <p role="status">{connectionTestMessage}</p>}
          </>
        )}
        <button type="button" disabled={saving || savingSql || openingSql || testingConnection || managingConnection || showSecretForm || active || submitting || estimating || !!approval} onClick={() => setFormDialect(formDialect === 'postgres' ? null : 'postgres')}>Add PostgreSQL connection</button>
        <button type="button" disabled={saving || savingSql || openingSql || testingConnection || managingConnection || showSecretForm || active || submitting || estimating || !!approval} onClick={() => setFormDialect(formDialect === 'bigquery' ? null : 'bigquery')}>Add BigQuery connection</button>
        {formDialect && (
          <form key={formDialect} onSubmit={(event) => void createConnection(event)} className="connection-form">
            <fieldset disabled={saving || savingSql || openingSql || active || submitting || estimating || !!approval}>
              <label>Name <input name="name" required maxLength={120} /></label>
              {formDialect === 'postgres' ? (
                <>
                  <label>Host <input name="host" required /></label>
                  <label>Port <input name="port" type="number" min="1" max="65535" defaultValue="5432" required /></label>
                  <label>Database <input name="database_name" required /></label>
                  <label>Username <input name="username" required autoComplete="username" /></label>
                  <label>Password <input name="password" type="password" required autoComplete="new-password" /></label>
                  <label>Allowed objects <input name="allowed_objects" placeholder="public.table, public.*" required /></label>
                  <p>Comma-separated schema.table patterns. The server must approve the destination; TLS verification is required.</p>
                </>
              ) : (
                <>
                  <label>Data project <input name="project_id" required maxLength={128} /></label>
                  <label>Billing project <input name="billing_project" required maxLength={128} /></label>
                  <label>Location <input name="location" required maxLength={128} /></label>
                  <label>Allowed datasets <input name="datasets" required placeholder="dataset1, dataset2" /></label>
                  <label>Service-account JSON <input name="service_account" type="file" accept=".json,application/json" required /></label>
                  <p>Credentials are encrypted by the server. Queries are estimated before execution.</p>
                </>
              )}
              <button type="submit" disabled={saving}>{saving ? 'Saving…' : 'Save connection'}</button>
            </fieldset>
          </form>
        )}
        {connection?.can_manage && (
          <>
            <button type="button" disabled={managingConnection || testingConnection || saving || savingSql || openingSql || active || submitting || estimating || !!approval || !!formDialect}
              onClick={() => setShowSecretForm((value) => !value)}>Replace credential</button>
            <button type="button" disabled={managingConnection || testingConnection || saving || savingSql || openingSql || active || submitting || estimating || !!approval || !!formDialect}
              onClick={() => void deleteConnection()}>Delete connection</button>
            {showSecretForm && (
              <form key={connection.id} onSubmit={(event) => void replaceSecret(event)} className="connection-form">
                <fieldset disabled={managingConnection || active || submitting || estimating || !!approval}>
                  {connection.dialect === 'postgres'
                    ? <label>New password <input name="password" type="password" required autoComplete="new-password" /></label>
                    : <label>New service-account JSON <input name="service_account" type="file" accept=".json,application/json" required /></label>}
                  <button type="submit">{managingConnection ? 'Replacing…' : 'Save credential'}</button>
                </fieldset>
              </form>
            )}
          </>
        )}
        {connection && (
          <details onToggle={(event) => {
            setCatalogOpen(event.currentTarget.open)
            if (!event.currentTarget.open) setCatalogSchema(null)
          }}>
            <summary>Browse database catalog</summary>
            {catalogOpen && <CatalogExplorer key={catalogKey} base={base} connectionId={connection.id} onSchema={updateCatalogSchema} />}
          </details>
        )}
        <h2>Saved SQL</h2>
        <form onSubmit={(event) => void searchSaved(event)}>
          <label>Search saved queries <input value={savedSearch} maxLength={200} onChange={(event) => setSavedSearch(event.target.value)} /></label>
          <button type="submit" disabled={loadingSaved || searchingSql || savingSql || openingSql}>Search</button>
        </form>
        <label>
          Open saved query
          <select value={openFile?.id ?? ''} disabled={loadingConnections || loadingSaved || saving || openingSql || savingSql || searchingSql || loadingVersions || testingConnection || managingConnection || active || submitting || estimating || !!approval}
            onChange={(event) => void openSaved(event.target.value)}>
            <option value="">New query</option>
            {openFile && !savedItems.some((item) => item.id === openFile.id) && <option value={openFile.id}>{openFile.name}</option>}
            {savedItems.map((item) => <option key={item.id} value={item.id}>{item.name}</option>)}
          </select>
        </label>
        <label>Query name <input value={savedName} maxLength={120} disabled={savingSql || openingSql}
          onChange={(event) => setSavedName(event.target.value)} /></label>
        <div className="workspace-toolbar">
          <button type="button" disabled={!sql || savingSql || openingSql} onClick={() => setSavedName(suggestName(sql))}>Suggest name</button>
          <button type="button" disabled={!sql || !savedName.trim() || managingConnection || saving || savingSql || openingSql || loadingSaved || loadingVersions || searchingSql} onClick={() => void saveSql()}>Save</button>
          {openFile && <button type="button" disabled={managingConnection || saving || savingSql || openingSql || loadingSaved || loadingVersions || searchingSql || !sql || !savedName.trim()} onClick={() => void saveSql(true)}>Save as new</button>}
        </div>
        {openFile && (
          <>
            <p>{dirty ? 'Unsaved changes' : 'Saved'} · version {openFile.version}</p>
            <div className="workspace-toolbar">
              <button type="button" disabled={savingSql || openingSql || loadingVersions} onClick={() => void loadVersions()}>Version history</button>
              <button type="button" disabled={managingConnection || savingSql || openingSql || loadingVersions || searchingSql} onClick={() => void deleteSaved()}>Delete saved query</button>
            </div>
            {versions && <ul>{versions.map((item) => (
              <li key={item.version}><button type="button" disabled={estimating || !!approval} onClick={() => updateSql(item.sql)}>Open version {item.version}</button></li>
            ))}</ul>}
          </>
        )}
      </aside>
      <div className="workspace-main">
        <div className="workbench-heading">
          <h1>SQL workbench</h1>
          <span>{openFile ? `${openFile.name}.sql${dirty ? ' · Unsaved changes' : ''}` : 'Untitled query'}</span>
        </div>
        <div className="editor-toolbar" role="toolbar" aria-label="SQL editor">
          <span className="editor-connection">
            {connection ? (connection.dialect === 'postgres' ? 'PostgreSQL' : 'BigQuery') : 'No connection'}
            {connection && <span>{connection.name}</span>}
          </span>
          <button className="run-button" type="button" disabled={!connection || !runText.trim() || active || submitting || estimating || checkingProvider || managingConnection || saving || !!approval} onClick={() => void run(runText)}>
            {estimating ? 'Estimating…' : submitting ? 'Submitting…' : selectedSql ? 'Run selection' : 'Run SQL'}
            <kbd aria-hidden="true">⌘↵</kbd>
          </button>
          {active && <button type="button" disabled={cancelling || job?.status === 'cancel_requested'} onClick={() => void cancel()}>Cancel query</button>}
        </div>
        {approval && (
          <section aria-label="Confirm BigQuery scan">
            <p>Estimated scan: {approval.estimate.bytes_processed?.toLocaleString()} bytes. Estimates may understate the actual scan. Maximum billed: {approval.estimate.maximum_bytes_billed.toLocaleString()} bytes. Provider pricing applies.</p>
            <pre>{approval.sql}</pre>
            <button type="button" disabled={submitting} onClick={() => void confirmApproval()}>Confirm and run</button>
            <button type="button" disabled={submitting} onClick={() => setApproval(null)}>Cancel confirmation</button>
          </section>
        )}
        {openingSql ? <p>Loading saved SQL…</p> : (
          <SqlEditor value={sql} onChange={updateSql} dialect={connection?.dialect ?? openFile?.dialect ?? 'postgres'} schema={catalogOpen && catalogSchema?.key === catalogKey ? catalogSchema.schema ?? undefined : undefined} onStatus={updateEditorStatus} readOnly={estimating}
            onRun={(selection) => void run(selection || sql)} describedBy="editor-help" />
        )}
        <div className="editor-status">
          <span>{editorStatus ? `Ln ${editorStatus.line}, Col ${editorStatus.col} · ${editorStatus.lines} ${editorStatus.lines === 1 ? 'line' : 'lines'} · ${editorStatus.chars} chars` : 'SQL editor'}</span>
          <span>Read-only · Ctrl/⌘+Enter to run</span>
        </div>
        <p id="editor-help">Select text to run only the selection. Ctrl/⌘+Enter runs the selection or the full editor. Only read-only SQL is permitted.</p>
        {error && <p role="alert" className="workspace-error">{error}</p>}
        {pollError && <p role="alert" className="workspace-error">{pollError}</p>}
        <section className="workspace-results" aria-label="Query results">
          <div className="workspace-toolbar">
            <h2>Query results</h2>
            {job?.status === 'succeeded' && <a href={`${base}/queries/${encodeURIComponent(job.id)}/export`}>Download CSV</a>}
          </div>
          {!job && <p>Run a query to see its results.</p>}
          {job && <p role="status">Status: {job.status}{job.error_code ? ` (${job.error_code})` : ''}</p>}
          {job && typeof job.elapsed_ms === 'number' && (
            <p>Elapsed since submission: {(job.elapsed_ms / 1000).toFixed(1)} s (includes queue time{job.status === 'unknown' ? '; measured until the outcome became unknown' : ''}).</p>
          )}
          {job?.status === 'unknown' && <p>The execution outcome is unknown. Check the source before deciding whether to run it again.</p>}
          {job?.status === 'unknown' && jobDialect === 'bigquery' && (
            <>
              <button type="button" disabled={checkingProvider} onClick={() => void checkProvider()}>
                {checkingProvider ? 'Checking BigQuery…' : 'Check BigQuery job'}
              </button>
              {providerStatus && <p>BigQuery job {providerStatus.job_id}: {providerStatus.status}. This does not restore captured results or rerun SQL.</p>}
            </>
          )}
          {job?.error_code === 'estimate_changed' && <p>The BigQuery estimate changed. Run again to review and confirm the new estimate.</p>}
          {ranSql && <details><summary>SQL submitted</summary><pre>{ranSql}</pre></details>}
          {resultLoading && <p>Loading results…</p>}
          {resultFailed && <button type="button" onClick={() => { setError(''); setResultAttempt((value) => value + 1) }}>Retry loading results</button>}
          {result && (
            <>
              <p>{result.row_count} captured rows{result.truncated ? ' · partial result (limit reached)' : ''}</p>
              {result.rows.length === 0 ? <p>The query returned no rows.</p> : (
                <div className="result-table">
                  <table>
                    <thead><tr>{result.schema.map((column, index) => <th key={index} scope="col" title={column.type}>{column.name}<small>{column.type}</small></th>)}</tr></thead>
                    <tbody>{result.rows.map((row, rowIndex) => <tr key={offset + rowIndex}>{row.map((value, index) => <td key={index}>{cell(value)}</td>)}</tr>)}</tbody>
                  </table>
                </div>
              )}
              <div className="workspace-toolbar">
                <button type="button" disabled={offset === 0} onClick={() => setOffset(Math.max(0, offset - pageSize))}>Previous</button>
                <span>Rows {result.row_count === 0 ? 0 : offset + 1}–{offset + result.rows.length}</span>
                <button type="button" disabled={!result.has_more} onClick={() => setOffset(offset + pageSize)}>Next</button>
              </div>
            </>
          )}
        </section>
      </div>
    </section>
  )
}
