import { useEffect, useState } from 'react'
import { ago, clockTime, formatCount, safeUrl, USER_KIND_LABEL } from '../format'
import type { Filter, Flag, Stats, Status, Summary } from '../types'
import type { Connection } from '../state'
import Sparkline from './Sparkline'

/** The current time in seconds, updated every second (for "12s ago" labels). */
function useNow(): number {
  const [now, setNow] = useState(() => Date.now() / 1000)
  useEffect(() => {
    const timer = setInterval(() => setNow(Date.now() / 1000), 1000)
    return () => clearInterval(timer)
  }, [])
  return now
}

export function filterLabel(f: Filter): string {
  const who = f.include_bots ? 'All edits' : 'Human edits'
  const what = f.articles_only ? 'articles' : 'all pages'
  return `${who} · ${what} · ${f.wiki || 'all wikis'}`
}

// ---- header ------------------------------------------------------------------------

export function Filters({ filter, wikis, onChange }: { filter: Filter; wikis: Stats['wikis']; onChange: (f: Filter) => void }) {
  const options = wikis.some((w) => w.wiki === filter.wiki) || !filter.wiki ? wikis : [{ wiki: filter.wiki, count: 0 }, ...wikis]
  return (
    <div className="filters" role="group" aria-label="Filters">
      <label>
        Wiki{' '}
        <select value={filter.wiki} onChange={(e) => onChange({ ...filter, wiki: e.target.value })}>
          <option value="">All wikis</option>
          {options.map((w) => (
            <option key={w.wiki} value={w.wiki}>
              {w.wiki} ({formatCount(w.count)})
            </option>
          ))}
        </select>
      </label>
      <label>
        <input type="checkbox" checked={filter.include_bots} onChange={(e) => onChange({ ...filter, include_bots: e.target.checked })} />{' '}
        Include bots
      </label>
      <label>
        <input type="checkbox" checked={filter.articles_only} onChange={(e) => onChange({ ...filter, articles_only: e.target.checked })} />{' '}
        Articles only
      </label>
    </div>
  )
}

export function ConnectionStatus({ connection, status }: { connection: Connection; status: Status | null }) {
  const stale = status?.last_event_age_s != null && status.last_event_age_s > 30
  const label =
    connection === 'connecting' ? 'Connecting…' : connection === 'reconnecting' ? 'Reconnecting…' : stale ? `No edits for ${Math.round(status!.last_event_age_s!)}s` : 'Live'
  const tone = connection !== 'live' || stale ? 'warn' : 'ok'
  return (
    <div className="status" aria-live="polite">
      <span className={`dot ${tone}`} aria-hidden="true" />
      <span>{label}</span>
      {status?.source === 'replay' && <span className="tag">Replay mode</span>}
      {status && <span className="tag">{status.llm === 'rules' ? 'AI off · rules only' : `AI: ${status.llm}`}</span>}
    </div>
  )
}

// ---- panels ------------------------------------------------------------------------

export function EditsPerMinute({ stats }: { stats: Stats | null }) {
  return (
    <section className="panel" aria-labelledby="epm-title">
      <header className="panel-header">
        <h2 id="epm-title">Edits per minute</h2>
        {stats && <span className="panel-note">{filterLabel(stats.filter)}</span>}
      </header>
      {!stats ? (
        <p className="empty">Waiting for data…</p>
      ) : (
        <>
          <p className="hero">
            {formatCount(stats.epm)}
            {stats.filter.include_bots && <span className="hero-sub">{formatCount(stats.epm_human)} by humans</span>}
          </p>
          <Sparkline series={stats.series} label="Edits per minute, last 30 minutes" />
        </>
      )}
    </section>
  )
}

export function TopPages({ stats }: { stats: Stats | null }) {
  const pages = stats?.top_pages ?? []
  return (
    <section className="panel" aria-labelledby="top-title">
      <header className="panel-header">
        <h2 id="top-title">Top 10 pages · last 5 minutes</h2>
        {stats && <span className="panel-note">{filterLabel(stats.filter)}</span>}
      </header>
      {pages.length === 0 ? (
        <p className="empty">No edits in the last 5 minutes for this filter.</p>
      ) : (
        <ol className="top-pages">
          {pages.map((p, i) => {
            const url = safeUrl(p.url)
            // The rank is printed, not left to the browser's list counter: the list is
            // re-sorted every second and the counter was seen showing 6, 10, 11... instead.
            return (
              <li key={`${p.wiki}:${p.title}`}>
                <span className="rank">{i + 1}.</span>
                <span className="title">
                  {url ? (
                    <a href={url} target="_blank" rel="noreferrer">
                      {p.title}
                    </a>
                  ) : (
                    p.title
                  )}{' '}
                  <span className="wiki">{p.wiki}</span>
                  {p.rising && (
                    <span className="tag rising" title="Edited at least twice as fast as in the 25 minutes before">
                      <span aria-hidden="true">↑</span> rising
                    </span>
                  )}
                </span>
                <span className="count">{formatCount(p.count)}</span>
              </li>
            )
          })}
        </ol>
      )}
    </section>
  )
}

export function PulseSummary({ summary }: { summary: Summary | null }) {
  const now = useNow()
  const [busy, setBusy] = useState(false)
  const [note, setNote] = useState<string | null>(null)

  const refresh = async () => {
    setBusy(true)
    setNote(null)
    try {
      const response = await fetch('/api/summary/refresh', { method: 'POST' })
      if (response.status === 429) {
        const body = (await response.json()) as { message?: string }
        setNote(body.message ?? 'Refreshed recently; try again soon.')
      } else if (!response.ok) {
        setNote('Could not refresh right now.')
      } // a successful refresh also arrives over the WebSocket, so nothing else to do
    } catch {
      setNote('Could not reach the server.')
    } finally {
      setBusy(false)
    }
  }

  return (
    <section className="panel pulse" aria-labelledby="pulse-title">
      <header className="panel-header">
        <h2 id="pulse-title">Pulse</h2>
        {summary && (
          <span className="panel-note">
            <span className={`tag source-${summary.source}`}>{summary.source === 'ai' ? 'AI' : 'Rules'}</span> {ago(summary.generated_at, now)}
          </span>
        )}
        <button type="button" onClick={refresh} disabled={busy}>
          {busy ? 'Refreshing…' : 'Refresh'}
        </button>
      </header>
      {summary ? (
        <>
          <p className="summary-text">{summary.text}</p>
          {summary.topics.length > 0 && (
            <ul className="topics" aria-label="Topics">
              {summary.topics.map((t) => (
                <li key={t}>{t}</li>
              ))}
            </ul>
          )}
          <p className="scope">Based on {summary.scope}.</p>
        </>
      ) : (
        <p className="empty">The first summary appears after a few seconds of data.</p>
      )}
      {note && (
        <p className="note" role="status">
          {note}
        </p>
      )}
    </section>
  )
}

export function FlaggedEdits({ flags }: { flags: Flag[] }) {
  return (
    <section className="panel flags" aria-labelledby="flags-title">
      <header className="panel-header">
        <h2 id="flags-title">Possible vandalism ({flags.length})</h2>
        <span className="panel-note">Newest first</span>
      </header>
      {flags.length === 0 ? (
        <p className="empty">No edits flagged yet.</p>
      ) : (
        <ul>
          {flags.map((f) => {
            const url = safeUrl(f.url)
            const diff = safeUrl(f.diff_url)
            const kind = USER_KIND_LABEL[f.user_kind]
            return (
              <li key={f.key}>
                <div className="flag-title">
                  <span className="flag-mark" aria-hidden="true">
                    ⚠
                  </span>
                  {url ? (
                    <a href={url} target="_blank" rel="noreferrer">
                      <strong>{f.title ?? '(untitled)'}</strong>
                    </a>
                  ) : (
                    <strong>{f.title ?? '(untitled)'}</strong>
                  )}{' '}
                  <span className="wiki">{f.wiki}</span>
                  <span className={`tag source-${f.source}`} title={f.source === 'ai' ? 'Judged by the AI model' : 'Decided by the rules'}>
                    {f.source === 'ai' ? 'AI' : 'Rules'}
                  </span>
                </div>
                <p className="reason">{f.reason}</p>
                <p className="flag-meta">
                  {clockTime(f.timestamp)} · {f.user ?? '(unknown)'}
                  {kind && <span className={`tag kind-${f.user_kind}`}>{kind}</span>}
                  {diff && (
                    <>
                      {' · '}
                      <a href={diff} target="_blank" rel="noreferrer">
                        View diff
                      </a>
                    </>
                  )}
                </p>
              </li>
            )
          })}
        </ul>
      )}
    </section>
  )
}
