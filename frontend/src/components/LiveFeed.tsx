import { useState } from 'react'
import { clockTime, formatDelta, safeUrl, USER_KIND_LABEL } from '../format'
import type { Edit } from '../types'

// WikiPulse live feed. Evolved from the starter, which opened its own WebSocket (never
// closed), kept every edit forever, used `any` and array-index keys, and filtered by an
// exact text match. The socket and filtering now live in useWikiPulse and the server.

interface Props {
  edits: Edit[] // newest first, already filtered by the server
  flaggedKeys: Set<string>
}

export default function LiveFeed({ edits, flaggedKeys }: Props) {
  // While the pointer is over the list, keep showing what was there, so a row can be
  // read or clicked without it scrolling away. New edits still arrive and are counted.
  const [frozen, setFrozen] = useState<Edit[] | null>(null)
  const shown = frozen ?? edits
  const waiting = frozen ? edits.findIndex((e) => e.key === frozen[0]?.key) : 0

  return (
    <section className="panel live-feed" aria-labelledby="feed-title">
      <header className="panel-header">
        <h2 id="feed-title">Live feed</h2>
        <span className="panel-note">
          {frozen ? `Paused · ${waiting > 0 ? waiting : 'no'} new edit${waiting === 1 ? '' : 's'}` : 'Newest first · hover to pause'}
        </span>
      </header>
      {shown.length === 0 ? (
        <p className="empty">Waiting for edits…</p>
      ) : (
        <ul onMouseEnter={() => setFrozen(edits)} onMouseLeave={() => setFrozen(null)}>
          {shown.map((edit) => (
            <FeedRow key={edit.key} edit={edit} flagged={flaggedKeys.has(edit.key)} />
          ))}
        </ul>
      )}
    </section>
  )
}

function FeedRow({ edit, flagged }: { edit: Edit; flagged: boolean }) {
  const url = safeUrl(edit.title_url)
  const title = edit.title ?? '(untitled)'
  const kind = USER_KIND_LABEL[edit.user_kind]
  const delta = formatDelta(edit.delta)
  return (
    <li className={flagged ? 'flagged' : undefined}>
      <time dateTime={new Date(edit.timestamp * 1000).toISOString()}>{clockTime(edit.timestamp)}</time>
      <div className="feed-main">
        {flagged && (
          <span className="flag-mark" title="Flagged as possible vandalism">
            <span aria-hidden="true">⚠</span>
            <span className="visually-hidden">Flagged: </span>
          </span>
        )}
        {url ? (
          <a href={url} target="_blank" rel="noreferrer">
            <strong>{title}</strong>
          </a>
        ) : (
          <strong>{title}</strong>
        )}{' '}
        <span className="wiki">{edit.wiki}</span>
        {edit.type !== 'edit' && <span className="tag">{edit.type}</span>}
        <span className="by">
          {' '}
          by {edit.user ?? '(unknown)'}
          {kind && <span className={`tag kind-${edit.user_kind}`}>{kind}</span>}
        </span>
        {delta && <span className={`delta ${edit.delta! < 0 ? 'minus' : 'plus'}`}>{delta}</span>}
        {edit.comment && <em className="comment">{edit.comment}</em>}
      </div>
    </li>
  )
}
