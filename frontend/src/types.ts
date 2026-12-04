// Shapes of the messages the back end sends over /ws (see backend/app/dashboard.py).

export type UserKind = 'registered' | 'anonymous' | 'temporary' | 'bot' | 'unknown'

export interface Edit {
  key: string
  id: number | null
  type: string // edit | new | log | categorize
  wiki: string
  title: string | null
  title_url: string | null
  user: string | null
  user_kind: UserKind
  bot: boolean
  namespace: number | null
  comment: string
  timestamp: number // seconds
  minor: boolean
  length_old: number | null
  length_new: number | null
  delta: number | null // size change in bytes; null when unknown
  rev_old: number | null
  rev_new: number | null
  server_url: string | null
  is_article: boolean
}

export interface Flag {
  key: string
  wiki: string
  title: string | null
  url: string | null
  diff_url: string | null
  user: string | null
  user_kind: UserKind
  timestamp: number
  score: number
  reason: string
  signals: string[]
  source: 'ai' | 'rules'
}

export interface Filter {
  wiki: string // '' = all wikis
  include_bots: boolean
  articles_only: boolean
}

export const DEFAULT_FILTER: Filter = { wiki: '', include_bots: false, articles_only: true }

export interface TopPage {
  wiki: string
  title: string
  count: number
  url: string | null
  rising: boolean
}

export interface SeriesPoint {
  t: number // start of the minute, seconds
  count: number
  human: number
}

export interface Stats {
  now: number
  filter: Filter
  epm: number
  epm_human: number
  series: SeriesPoint[]
  top_pages: TopPage[]
  wikis: { wiki: string; count: number }[]
}

export interface Status {
  source: 'live' | 'replay' | string
  connected: boolean
  last_event_age_s: number | null
  llm: string // provider name, or "rules"
}

export interface Summary {
  type: 'summary'
  text: string
  topics: string[]
  source: 'ai' | 'rules'
  scope: string
  generated_at: number // seconds
}

export type ServerMessage =
  | { type: 'snapshot'; stats: Stats; edits: Edit[]; flags: Flag[]; summary: Summary | null; status: Status }
  | { type: 'tick'; stats: Stats; edits: Edit[]; flags: Flag[]; status: Status }
  | Summary
  | { type: 'error'; message: string }
