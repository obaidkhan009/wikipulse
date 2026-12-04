import { describe, expect, it } from 'vitest'
import { MAX_EDITS, initialState, mergeNewestFirst, reducer, type DashboardState } from './state'
import type { Edit, Flag, ServerMessage, Stats, Status, Summary } from './types'

export function makeEdit(key: string, extra: Partial<Edit> = {}): Edit {
  return {
    key, id: 1, type: 'edit', wiki: 'enwiki', title: `Page ${key}`,
    title_url: `https://en.wikipedia.org/wiki/${key}`, user: 'Someone', user_kind: 'registered',
    bot: false, namespace: 0, comment: '', timestamp: 1_800_000_000, minor: false,
    length_old: 100, length_new: 120, delta: 20, rev_old: 1, rev_new: 2,
    server_url: 'https://en.wikipedia.org', is_article: true, ...extra,
  }
}

export function makeFlag(key: string, extra: Partial<Flag> = {}): Flag {
  return {
    key, wiki: 'enwiki', title: `Page ${key}`, url: null, diff_url: null, user: '203.0.113.5',
    user_kind: 'anonymous', timestamp: 1_800_000_000, score: 0.8, reason: 'Page blanked',
    signals: ['Page blanked'], source: 'rules', ...extra,
  }
}

const stats = { epm: 5 } as Stats
const status = { source: 'live', connected: true, last_event_age_s: 0, llm: 'rules' } as Status

function send(state: DashboardState, message: ServerMessage) {
  return reducer(state, { type: 'message', message })
}

describe('mergeNewestFirst', () => {
  it('puts new items first, drops repeats and caps the list', () => {
    const merged = mergeNewestFirst([makeEdit('c'), makeEdit('b')], [makeEdit('b'), makeEdit('a')], 2)
    expect(merged.map((e) => e.key)).toEqual(['c', 'b'])
  })
})

describe('reducer', () => {
  it('a snapshot replaces edits and flags and marks the connection live', () => {
    const before = { ...initialState, edits: [makeEdit('old')], flags: [makeFlag('old')] }
    const after = send(before, { type: 'snapshot', stats, status, edits: [makeEdit('new')], flags: [], summary: null })
    expect(after.connection).toBe('live')
    expect(after.edits.map((e) => e.key)).toEqual(['new'])
    expect(after.flags).toEqual([])
    expect(after.stats).toBe(stats)
  })

  it('a tick adds new edits on top without duplicates', () => {
    const before = { ...initialState, edits: [makeEdit('a')] }
    const after = send(before, { type: 'tick', stats, status, edits: [makeEdit('b'), makeEdit('a')], flags: [] })
    expect(after.edits.map((e) => e.key)).toEqual(['b', 'a'])
  })

  it('keeps at most MAX_EDITS edits, newest first', () => {
    let state = initialState
    for (let i = 0; i < MAX_EDITS + 50; i++) {
      state = send(state, { type: 'tick', stats, status, edits: [makeEdit(String(i))], flags: [] })
    }
    expect(state.edits).toHaveLength(MAX_EDITS)
    expect(state.edits[0].key).toBe(String(MAX_EDITS + 49))
  })

  it('flags from ticks are merged', () => {
    const before = { ...initialState, flags: [makeFlag('a')] }
    const after = send(before, { type: 'tick', stats, status, edits: [], flags: [makeFlag('b')] })
    expect(after.flags.map((f) => f.key)).toEqual(['b', 'a'])
  })

  it('keeps the previous summary when a snapshot has none yet', () => {
    const summary: Summary = { type: 'summary', text: 'Mars is busy.', topics: [], source: 'ai', scope: 's', generated_at: 1 }
    const withSummary = send(initialState, summary)
    const after = send(withSummary, { type: 'snapshot', stats, status, edits: [], flags: [], summary: null })
    expect(after.summary?.text).toBe('Mars is busy.')
  })

  it('records server errors and ignores unknown message types', () => {
    const errored = send(initialState, { type: 'error', message: 'Too many subscribe messages' })
    expect(errored.error).toBe('Too many subscribe messages')
    const unknown = send(errored, { type: 'mystery' } as unknown as ServerMessage)
    expect(unknown).toBe(errored)
  })

  it('tracks connection and filter changes', () => {
    const reconnecting = reducer(initialState, { type: 'connection', value: 'reconnecting' })
    expect(reconnecting.connection).toBe('reconnecting')
    const filtered = reducer(initialState, { type: 'filter', filter: { wiki: 'dewiki', include_bots: true, articles_only: false } })
    expect(filtered.filter.wiki).toBe('dewiki')
  })
})
