import { useEffect, useState } from 'react'
import { message, request } from '../lib/api'
import type { SqlSchema } from './SqlEditor'

type CatalogNode = {
  kind: 'schema' | 'dataset' | 'table' | 'view' | 'column'
  name: string
  path: string[]
  type: string | null
  nullable: boolean | null
}
type CatalogPage = { nodes: CatalogNode[]; next_page_token: string | null }

export default function CatalogExplorer({ base, connectionId, onSchema }: {
  base: string
  connectionId: string
  onSchema: (schema: SqlSchema | null) => void
}) {
  const [path, setPath] = useState<string[]>([])
  const [tokens, setTokens] = useState<(string | null)[]>([null])
  const [refresh, setRefresh] = useState(0)
  const [loaded, setLoaded] = useState<{ key: string; page: CatalogPage | null; error: string }>({
    key: '', page: null, error: '',
  })
  const token = tokens[tokens.length - 1]
  const key = JSON.stringify([path, token, refresh])
  const current = loaded.key === key ? loaded : null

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
    setPath(next)
    setTokens([null])
  }

  return (
    <section aria-label="Database catalog">
      <p>{path.length ? path.join(' / ') : 'Schemas and datasets'}</p>
      <p>Editor completion uses objects on the current catalog page only.</p>
      <div className="workspace-toolbar">
        {path.length > 0 && <button type="button" onClick={() => navigate(path.slice(0, -1))}>Back</button>}
        <button type="button" onClick={() => { onSchema(null); setRefresh((value) => value + 1) }}>Refresh catalog</button>
      </div>
      {!current && <p>Loading catalog…</p>}
      {current?.error && <p role="alert">{current.error}</p>}
      {current?.page && (
        <>
          {current.page.nodes.length === 0 && <p>No visible objects on this page.</p>}
          <ul>
            {current.page.nodes.map((node) => (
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
    </section>
  )
}
