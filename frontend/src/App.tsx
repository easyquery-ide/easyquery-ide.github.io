import { lazy, Suspense, useEffect, useState } from 'react'
import './App.css'

const Workspace = lazy(() => import('./components/Workspace'))
type Session = { email: string | null; name: string | null }
type Organization = { id: string; name: string; role: string }
type View =
  | { kind: 'loading' }
  | { kind: 'signed-out' }
  | { kind: 'ready'; session: Session; organizations: Organization[] }
  | { kind: 'error'; message: string }

function App() {
  const [view, setView] = useState<View>({ kind: 'loading' })
  const [organizationId, setOrganizationId] = useState('')
  const [workspaceDirty, setWorkspaceDirty] = useState(false)
  const [logoutError, setLogoutError] = useState('')
  const workspaceEnabled = import.meta.env.VITE_ENABLE_WORKSPACE === 'true'

  useEffect(() => {
    const controller = new AbortController()
    async function load() {
      try {
        const session = await fetch('/auth/session', { signal: controller.signal, cache: 'no-store' })
        if (session.status === 401) {
          setView({ kind: 'signed-out' })
          return
        }
        if (!session.ok) throw new Error('Unable to verify your session.')
        const identity: Session = await session.json()
        const response = await fetch('/api/organizations', { signal: controller.signal, cache: 'no-store' })
        if (!response.ok) throw new Error('Unable to load your IDE organizations.')
        const organizations: Organization[] = await response.json()
        setOrganizationId(organizations[0]?.id ?? '')
        setView({ kind: 'ready', session: identity, organizations })
      } catch (error) {
        if (!controller.signal.aborted) {
          setView({ kind: 'error', message: error instanceof Error ? error.message : 'Preview unavailable.' })
        }
      }
    }
    void load()
    return () => controller.abort()
  }, [])

  async function logout() {
    if (workspaceDirty && !window.confirm('Discard unsaved SQL changes and sign out?')) return
    setLogoutError('')
    try {
      const response = await fetch('/auth/logout', { method: 'POST' })
      if (!response.ok) throw new Error('Unable to sign out of the IDE.')
      window.location.assign('/signed-out')
    } catch (error) {
      setLogoutError(error instanceof Error ? error.message : 'Sign-out failed.')
    }
  }

  return (
    <main className={workspaceEnabled && view.kind === 'ready' ? 'app-workspace' : undefined}>
      {workspaceEnabled && view.kind === 'ready' ? (
        <header className="app-header">
          <div className="app-brand"><span className="app-brand-mark" aria-hidden="true" />EasyQuery <span>IDE</span></div>
          <div className="app-account">
            <span>Signed in as {view.session.name || view.session.email || 'EasyQuery user'}</span>
            <label>IDE organization
              <select value={organizationId} onChange={(event) => {
                if (workspaceDirty && !window.confirm('Discard unsaved SQL changes and switch organizations?')) return
                setWorkspaceDirty(false)
                setOrganizationId(event.target.value)
              }}>
                {view.organizations.map((org) => <option key={org.id} value={org.id}>{org.name} ({org.role})</option>)}
              </select>
            </label>
            <button type="button" onClick={() => void logout()}>Sign out of the IDE</button>
          </div>
        </header>
      ) : (
        <><p className="eyebrow">EasyQuery</p><h1>{workspaceEnabled ? 'Database IDE' : 'Database IDE preview'}</h1></>
      )}
      {!workspaceEnabled && <p>The SQL workspace is still under development. Connections, query execution, and AI assistance are not available in this preview.</p>}
      {view.kind === 'loading' && <p>Checking your session…</p>}
      {view.kind === 'signed-out' && <p><a href="/auth/odn/start">Sign in with EasyQuery</a></p>}
      {view.kind === 'error' && <p className="note" role="alert">{view.message}</p>}
      {view.kind === 'ready' && (
        <section className={workspaceEnabled ? 'app-content' : undefined}>
          {!workspaceEnabled && <p>Signed in as {view.session.name || view.session.email || 'EasyQuery user'}.</p>}
          {!workspaceEnabled && <h2>IDE organizations</h2>}
          {!workspaceEnabled && view.organizations.length ? (
            <ul>{view.organizations.map((org) => <li key={org.id}>{org.name} ({org.role})</li>)}</ul>
          ) : !view.organizations.length ? <p>No IDE organization membership is provisioned.</p> : null}
          {!workspaceEnabled && <button type="button" onClick={() => void logout()}>Sign out of the IDE</button>}
          {logoutError && <p role="alert">{logoutError}</p>}
          {workspaceEnabled && organizationId && (
            <Suspense fallback={<p>Loading workspace…</p>}>
              <Workspace key={organizationId} tenantId={organizationId} onDirtyChange={setWorkspaceDirty} />
            </Suspense>
          )}
        </section>
      )}
    </main>
  )
}

export default App
