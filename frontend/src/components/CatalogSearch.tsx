import { useEffect, useRef, useState } from 'react'
import { ApiError, message, request } from '../lib/api'
import type { CatalogNode, CatalogPage } from './CatalogExplorer'

type PageRequest = { path: string[]; token: string | null }
type Build = { queue: PageRequest[]; nodes: CatalogNode[]; seenPages: Set<string>; seenNodes: Set<string> }
type Status = 'idle' | 'building' | 'paused' | 'complete' | 'limited' | 'error'

const maxNodes = 20_000
const delayMs = 1100

function freshBuild(): Build {
  return { queue: [{ path: [], token: null }], nodes: [], seenPages: new Set(), seenNodes: new Set() }
}

export default function CatalogSearch({ base, connectionId, onNavigate }: {
  base: string
  connectionId: string
  onNavigate: (path: string[]) => void
}) {
  const [query, setQuery] = useState('')
  const [status, setStatus] = useState<Status>('idle')
  const [error, setError] = useState('')
  const [nodes, setNodes] = useState<CatalogNode[]>([])
  const build = useRef<Build | null>(null)
  const active = useRef<AbortController | null>(null)
  useEffect(() => () => active.current?.abort(), [])

  async function indexCatalog(rebuild: boolean) {
    if (active.current) return
    if (rebuild || !build.current) {
      build.current = freshBuild()
      setNodes([])
    }
    const index = build.current
    const controller = new AbortController()
    active.current = controller
    setStatus('building')
    setError('')
    try {
      while (index.queue.length && !controller.signal.aborted) {
        const next = index.queue[0]
        const pageKey = JSON.stringify([next.path, next.token])
        if (index.seenPages.has(pageKey)) throw new Error('Catalog pagination repeated a page.')
        const params = new URLSearchParams({ page_size: '100' })
        next.path.forEach((part) => params.append('path', part))
        if (next.token) params.set('page_token', next.token)
        const page = await request<CatalogPage>(
          `${base}/connections/${encodeURIComponent(connectionId)}/catalog?${params}`,
          { signal: controller.signal },
        )
        if (controller.signal.aborted) return
        index.queue.shift()
        index.seenPages.add(pageKey)
        for (const node of page.nodes) {
          const nodeKey = JSON.stringify([node.kind, node.path])
          if (index.seenNodes.has(nodeKey)) continue
          if (index.nodes.length >= maxNodes) {
            setNodes([...index.nodes])
            setStatus('limited')
            return
          }
          index.seenNodes.add(nodeKey)
          index.nodes.push(node)
          if (node.kind !== 'column' && node.path.length < 3) index.queue.push({ path: node.path, token: null })
        }
        if (page.next_page_token) index.queue.push({ path: next.path, token: page.next_page_token })
        setNodes([...index.nodes])
        if (index.queue.length) await new Promise<void>((resolve) => window.setTimeout(resolve, delayMs))
      }
      if (!controller.signal.aborted) setStatus('complete')
    } catch (err) {
      if (!controller.signal.aborted) {
        if (err instanceof ApiError && [401, 403, 404, 409].includes(err.status)) {
          build.current = null
          setNodes([])
        }
        setError(message(err))
        setStatus('error')
      }
    } finally {
      if (active.current === controller) active.current = null
    }
  }

  const terms = query.trim().toLowerCase().split(/\s+/).filter(Boolean)
  const matches = terms.length
    ? nodes.filter((node) => terms.every((term) => `${node.path.join('.')} ${node.type ?? ''}`.toLowerCase().includes(term)))
    : []

  return (
    <section aria-label="Catalog-wide search">
      <h3>Catalog-wide search</h3>
      <p>Builds an in-browser index of authorized metadata. Large catalogs can take time; closing the catalog discards the index.</p>
      <div className="workspace-toolbar">
        {status === 'building'
          ? <button type="button" onClick={() => { active.current?.abort(); active.current = null; setStatus('paused') }}>Pause indexing</button>
          : <button type="button" onClick={() => void indexCatalog(status === 'idle' || status === 'complete' || status === 'limited')}>{status === 'paused' || status === 'error' ? 'Resume indexing' : status === 'complete' || status === 'limited' ? 'Rebuild index' : 'Build search index'}</button>}
        {(status === 'paused' || status === 'error') && <button type="button" onClick={() => void indexCatalog(true)}>Rebuild index</button>}
      </div>
      {status !== 'idle' && <p role="status">{status === 'complete' ? 'Index complete' : status === 'building' ? 'Indexing' : status === 'limited' ? `Index incomplete: ${maxNodes.toLocaleString()} object limit reached` : status === 'paused' ? 'Indexing paused' : 'Indexing interrupted'} · {nodes.length.toLocaleString()} objects</p>}
      {status === 'error' && <p role="alert">{error}</p>}
      {status !== 'idle' && <>
        <label>Search indexed catalog <input value={query} onChange={(event) => setQuery(event.target.value)} /></label>
        {terms.length > 0 && <p>{matches.length.toLocaleString()} matches{status !== 'complete' ? ' in the incomplete index' : ''}{matches.length > 100 ? ' · first 100 shown' : ''}</p>}
        <ul aria-label="Indexed catalog matches">{matches.slice(0, 100).map((node) => (
          <li key={JSON.stringify([node.kind, node.path])}>
            <button type="button" onClick={() => onNavigate(node.kind === 'column' ? node.path.slice(0, -1) : node.path)}>
              {node.path.join('.')} ({node.kind}){node.type ? ` · ${node.type}` : ''}
            </button>
          </li>
        ))}</ul>
      </>}
    </section>
  )
}
