import { useCallback, useEffect, useReducer, useRef } from 'react'
import { initialState, reducer } from '../state'
import type { Filter, ServerMessage } from '../types'

/** Same host as the page (the Vite proxy or nginx forwards /ws), unless VITE_WS_URL is set. */
export function wsUrl(): string {
  const configured = import.meta.env.VITE_WS_URL as string | undefined
  if (configured) return configured
  const protocol = window.location.protocol === 'https:' ? 'wss:' : 'ws:'
  return `${protocol}//${window.location.host}/ws`
}

const MIN_RETRY_MS = 1000
const MAX_RETRY_MS = 30000

/**
 * Owns the WebSocket. Compared with the starter LiveFeed:
 * - the socket is closed when the component unmounts (React StrictMode mounts twice in
 *   development, which used to leave two sockets open and every edit shown twice);
 * - it reconnects with backoff (1s, 2s, 4s ... 30s) and re-sends the current filter;
 * - state lives in a reducer with capped lists, instead of an array that only grew.
 */
export function useWikiPulse() {
  const [state, dispatch] = useReducer(reducer, initialState)
  const socketRef = useRef<WebSocket | null>(null)
  const filterRef = useRef<Filter>(initialState.filter)

  useEffect(() => {
    let retryMs = MIN_RETRY_MS
    let retryTimer: ReturnType<typeof setTimeout> | undefined
    let stopped = false

    const connect = () => {
      const ws = new WebSocket(wsUrl())
      socketRef.current = ws
      ws.onopen = () => {
        retryMs = MIN_RETRY_MS
        ws.send(JSON.stringify({ type: 'subscribe', ...filterRef.current }))
      }
      ws.onmessage = (event: MessageEvent<string>) => {
        let message: ServerMessage
        try {
          message = JSON.parse(event.data) as ServerMessage
        } catch {
          return // ignore anything that isn't JSON
        }
        dispatch({ type: 'message', message })
      }
      ws.onclose = () => {
        if (stopped) return
        dispatch({ type: 'connection', value: 'reconnecting' })
        retryTimer = setTimeout(connect, retryMs)
        retryMs = Math.min(retryMs * 2, MAX_RETRY_MS)
      }
    }

    connect()
    return () => {
      stopped = true
      clearTimeout(retryTimer)
      socketRef.current?.close()
      socketRef.current = null
    }
  }, [])

  const setFilter = useCallback((filter: Filter) => {
    filterRef.current = filter
    dispatch({ type: 'filter', filter })
    const ws = socketRef.current
    if (ws?.readyState === WebSocket.OPEN) {
      ws.send(JSON.stringify({ type: 'subscribe', ...filter }))
    }
  }, [])

  return { state, setFilter }
}
