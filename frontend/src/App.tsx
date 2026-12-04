import { useMemo } from 'react'
import LiveFeed from './components/LiveFeed'
import { ConnectionStatus, EditsPerMinute, Filters, FlaggedEdits, PulseSummary, TopPages } from './components/Panels'
import { useWikiPulse } from './hooks/useWikiPulse'

export default function App() {
  const { state, setFilter } = useWikiPulse()
  const flaggedKeys = useMemo(() => new Set(state.flags.map((f) => f.key)), [state.flags])

  return (
    <div className="app">
      <header className="app-header">
        <h1>
          <span aria-hidden="true">〰</span> WikiPulse
        </h1>
        <Filters filter={state.filter} wikis={state.stats?.wikis ?? []} onChange={setFilter} />
        <ConnectionStatus connection={state.connection} status={state.status} />
      </header>
      {state.error && (
        <p className="error-banner" role="alert">
          {state.error}
        </p>
      )}
      <main className="grid">
        <EditsPerMinute stats={state.stats} />
        <PulseSummary summary={state.summary} />
        <TopPages stats={state.stats} />
        <FlaggedEdits flags={state.flags} />
        <LiveFeed edits={state.edits} flaggedKeys={flaggedKeys} />
      </main>
    </div>
  )
}
