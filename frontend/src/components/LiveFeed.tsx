import { useEffect, useState } from 'react'

// WikiPulse starter: shows edits pushed by the back end (stream_client.py) over a WebSocket.
export default function LiveFeed() {
  const [edits, setEdits] = useState<any[]>([])
  const [wiki, setWiki] = useState('')

  useEffect(() => {
    const ws = new WebSocket('ws://localhost:8000/ws')
    ws.onmessage = (message) => {
      const edit = JSON.parse(message.data)
      setEdits((previous) => [edit, ...previous])
    }
  }, [])

  const shown = wiki ? edits.filter((edit) => edit.wiki === wiki) : edits

  return (
    <div className="live-feed">
      <h2>Live feed</h2>
      <input
        placeholder="Filter by wiki, e.g. enwiki"
        value={wiki}
        onChange={(event) => setWiki(event.target.value.trim())}
      />
      <ul>
        {shown.map((edit, index) => (
          <li key={index}>
            <strong>{edit.title}</strong> <span>{edit.wiki}</span> by {edit.user}
            {edit.comment && <em> ({edit.comment})</em>}
          </li>
        ))}
      </ul>
    </div>
  )
}
