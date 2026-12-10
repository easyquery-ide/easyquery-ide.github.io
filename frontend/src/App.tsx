import { useEffect, useState } from 'react'
import './App.css'

type Session = { email: string | null; name: string | null }
type Organization = { id: string; name: string; role: string }
type View =
  | { kind: 'loading' }
  | { kind: 'signed-out' }
  | { kind: 'ready'; session: Session; organizations: Organization[] }
  | { kind: 'error'; message: string }

function App() {
  const [view, setView] = useState<View>({ kind: 'loading' })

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
    try {
      const response = await fetch('/auth/logout', { method: 'POST' })
      if (!response.ok) throw new Error('Unable to sign out of the IDE.')
      window.location.assign('/signed-out')
    } catch (error) {
      setView({ kind: 'error', message: error instanceof Error ? error.message : 'Sign-out failed.' })
    }
  }

  return (
    <main>
      <p className="eyebrow">EasyQuery</p>
      <h1>Database IDE preview</h1>
      <p>The SQL workspace is still under development. Connections, query execution, and AI assistance are not available in this preview.</p>
      {view.kind === 'loading' && <p>Checking your session…</p>}
      {view.kind === 'signed-out' && <p><a href="/auth/odn/start">Sign in with EasyQuery</a></p>}
      {view.kind === 'error' && <p className="note" role="alert">{view.message}</p>}
      {view.kind === 'ready' && (
        <section>
          <p>Signed in as {view.session.name || view.session.email || 'EasyQuery user'}.</p>
          <h2>IDE organizations</h2>
          {view.organizations.length
            ? <ul>{view.organizations.map((org) => <li key={org.id}>{org.name} ({org.role})</li>)}</ul>
            : <p>No IDE organization membership is provisioned.</p>}
          <button type="button" onClick={() => void logout()}>Sign out of the IDE</button>
        </section>
      )}
    </main>
  )
}

export default App
