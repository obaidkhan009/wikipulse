// Dashboard state, kept in one reducer so every update rule is a plain, testable function.

import { DEFAULT_FILTER, type Edit, type Filter, type Flag, type ServerMessage, type Stats, type Status, type Summary } from './types'

export const MAX_EDITS = 200 // the starter kept every edit forever, so memory grew without limit
export const MAX_FLAGS = 50

export type Connection = 'connecting' | 'live' | 'reconnecting'

export interface DashboardState {
  connection: Connection
  filter: Filter
  stats: Stats | null
  edits: Edit[] // newest first
  flags: Flag[] // newest first
  summary: Summary | null
  status: Status | null
  error: string | null
}

export type Action =
  | { type: 'connection'; value: Connection }
  | { type: 'filter'; filter: Filter }
  | { type: 'message'; message: ServerMessage }

export const initialState: DashboardState = {
  connection: 'connecting',
  filter: DEFAULT_FILTER,
  stats: null,
  edits: [],
  flags: [],
  summary: null,
  status: null,
  error: null,
}

/** Newest first, no repeated keys, at most `limit` items. */
export function mergeNewestFirst<T extends { key: string }>(incoming: T[], existing: T[], limit: number): T[] {
  const seen = new Set<string>()
  const out: T[] = []
  for (const item of [...incoming, ...existing]) {
    if (seen.has(item.key)) continue
    seen.add(item.key)
    out.push(item)
    if (out.length === limit) break
  }
  return out
}

export function reducer(state: DashboardState, action: Action): DashboardState {
  switch (action.type) {
    case 'connection':
      return { ...state, connection: action.value }
    case 'filter':
      return { ...state, filter: action.filter }
    case 'message': {
      const m = action.message
      switch (m.type) {
        case 'snapshot': // sent on connect and after a filter change: replaces what we had
          return {
            ...state,
            connection: 'live',
            error: null,
            stats: m.stats,
            status: m.status,
            edits: mergeNewestFirst(m.edits, [], MAX_EDITS),
            flags: mergeNewestFirst(m.flags, [], MAX_FLAGS),
            summary: m.summary ?? state.summary,
          }
        case 'tick':
          return {
            ...state,
            connection: 'live',
            stats: m.stats,
            status: m.status,
            edits: mergeNewestFirst(m.edits, state.edits, MAX_EDITS),
            flags: mergeNewestFirst(m.flags, state.flags, MAX_FLAGS),
          }
        case 'summary':
          return { ...state, summary: m }
        case 'error':
          return { ...state, error: m.message }
        default:
          return state // unknown message types are ignored, not crashed on
      }
    }
  }
}
