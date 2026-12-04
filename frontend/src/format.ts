import type { UserKind } from './types'

/** Links come from the server already checked, but only https links are ever rendered. */
export function safeUrl(url: string | null | undefined): string | undefined {
  return url && url.startsWith('https://') ? url : undefined
}

export function clockTime(seconds: number): string {
  return new Date(seconds * 1000).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit' })
}

export function minuteTime(seconds: number): string {
  return new Date(seconds * 1000).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })
}

export function ago(seconds: number, nowSeconds: number): string {
  const s = Math.max(0, Math.round(nowSeconds - seconds))
  if (s < 5) return 'just now'
  if (s < 60) return `${s}s ago`
  return `${Math.floor(s / 60)} min ago`
}

export function formatCount(n: number): string {
  return n.toLocaleString()
}

export function formatDelta(delta: number | null): string {
  if (delta === null) return ''
  if (delta === 0) return '±0'
  return delta > 0 ? `+${delta.toLocaleString()}` : `−${Math.abs(delta).toLocaleString()}`
}

export const USER_KIND_LABEL: Record<UserKind, string | null> = {
  registered: null,
  anonymous: 'IP',
  temporary: 'temp',
  bot: 'bot',
  unknown: null,
}
