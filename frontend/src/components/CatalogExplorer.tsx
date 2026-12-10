import { useEffect, useState } from 'react'
import { message, request } from '../lib/api'
import type { SqlSchema } from './SqlEditor'
import CatalogSearch from './CatalogSearch'
import { profileSql } from '../lib/profileSql'

export type CatalogNode = {
  kind: 'schema' | 'dataset' | 'table' | 'view' | 'column'
  name: string
  path: string[]
  type: string | null
  nullable: boolean | null
}
export type CatalogPage = { nodes: CatalogNode[]; next_page_token: string | null }

export default function CatalogExplorer({ base, connectionId, dialect, project, onSchema, onPrepareProfile, profileDisabled }: {
  base: string
  connectionId: string
  dialect: 'postgres' | 'bigquery'
  project: string | null
  onSchema: (schema: SqlSchema | null) => void
  onPrepareProfile: (sql: string) => void
  profileDisabled: boolean
}) {
  const [path, setPath] = useState<string[]>([])
  const [tokens, setTokens] = useState<(string | null)[]>([null])
  const [refresh, setRefresh] = useState(0)
  const [filter, setFilter] = useState('')
  const [profileError, setProfileError] = useState('')
  const [loaded, setLoaded] = useState<{ key: string; page: CatalogPage | null; error: string }>({
    key: '', page: null, error: '',
  })
  const token = tokens[tokens.length - 1]
  const key = JSON.stringify([path, token, refresh])
  const current = loaded.key === key ? loaded : null
  const pageColumns = current?.page?.nodes.filter((node) => node.kind === 'column') ?? []

  useEffect(() => {
    const controller = new AbortController()
    const params = new URLSearchParams()
    for (const part of path) params.append('path', part)
    if (token) params.set('page_token', token)
    request<CatalogPage>(`${base}/connections/${encodeURIComponent(connectionId)}/catalog?${params}`, { signal: controller.signal })
      .then((page) => {
        if (controller.signal.aborted) return
        setLoaded({ key, page, error: '' })
        const tables = page.nodes.filter((node) => node.kind === 'table' || node.kind === 'view')
          .map((node) => ({ path: node.path, columns: [] }))
        const columns = page.nodes.filter((node) => node.kind === 'column')
          .map((node) => ({ name: node.name, type: node.type ?? '' }))
        onSchema({ tables: path.length === 2 ? [{ path, columns }] : tables })
      })
      .catch((err: unknown) => {
        if (!controller.signal.aborted) {
          onSchema(null)
          setLoaded({ key, page: null, error: message(err) })
        }
      })
    return () => controller.abort()
  }, [base, connectionId, path, token, key, onSchema])

  function navigate(next: string[]) {
    onSchema(null)
    setFilter('')
    setProfileError('')
    setPath(next)
    setTokens([null])
  }

  return (
    <section aria-label="Database catalog">
      <p>{path.length ? path.join(' / ') : 'Schemas and datasets'}</p>
      <p>Editor completion uses objects on the current catalog page only.</p>
      <label>
        Filter current catalog page
        <input value={filter} onChange={(event) => setFilter(event.target.value)} />
      </label>
      <div className="workspace-toolbar">
        {path.length > 0 && <button type="button" onClick={() => navigate(path.slice(0, -1))}>Back</button>}
        <button type="button" onClick={() => { onSchema(null); setRefresh((value) => value + 1) }}>Refresh catalog</button>
      </div>
      {path.length === 2 && pageColumns.length > 0 && <>
        <p>Prepare full-table row and non-null counts for columns on this catalog page. Running it can scan the entire table and incur charges.</p>
        <button type="button" disabled={profileDisabled} onClick={() => {
          try {
            const text = profileSql(dialect, project, path, pageColumns.map((node) => node.name))
            setProfileError('')
            onPrepareProfile(text)
          } catch (err) {
            setProfileError(message(err))
          }
        }}>Prepare profile SQL for current page</button>
        {profileError && <p role="alert">{profileError}</p>}
      </>}
      {!current && <p>Loading catalog…</p>}
      {current?.error && <p role="alert">{current.error}</p>}
      {current?.page && (
        <>
          {current.page.nodes.length === 0 && <p>No visible objects on this page.</p>}
          {current.page.nodes.length > 0 && !current.page.nodes.some((node) => node.name.toLowerCase().includes(filter.trim().toLowerCase())) && <p>No matches on this page.</p>}
          <ul>
            {current.page.nodes.filter((node) => node.name.toLowerCase().includes(filter.trim().toLowerCase())).map((node) => (
              <li key={`${node.kind}:${node.name}`}>
                {node.kind === 'column'
                  ? <span>{node.name} · {node.type}{node.nullable === false ? ' · not null' : ''}</span>
                  : <button type="button" onClick={() => navigate(node.path)}>{node.name} ({node.kind})</button>}
              </li>
            ))}
          </ul>
          <div className="workspace-toolbar">
            {tokens.length > 1 && <button type="button" onClick={() => { onSchema(null); setTokens((items) => items.slice(0, -1)) }}>Previous catalog page</button>}
            {current.page.next_page_token && <button type="button" onClick={() => { onSchema(null); setTokens((items) => [...items, current.page!.next_page_token]) }}>Next catalog page</button>}
          </div>
        </>
      )}
      <CatalogSearch base={base} connectionId={connectionId} onNavigate={navigate} />
    </section>
  )
}
