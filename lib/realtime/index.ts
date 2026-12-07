'use client'

import { useEffect, useRef, useSyncExternalStore } from 'react'
import { RealtimeClient, type Channel, type ConnectionStatus, type ServerMessage } from './client'

export * from './client'

let client: RealtimeClient | null = null

/** One WebSocket per tab. Same origin (`/ws/v1`, proxied by Next.js) unless NEXT_PUBLIC_WS_URL is set. */
export function getRealtime(): RealtimeClient {
  if (!client) {
    client = new RealtimeClient({
      url: () => process.env.NEXT_PUBLIC_WS_URL || `${window.location.protocol === 'https:' ? 'wss' : 'ws'}://${window.location.host}/ws/v1`,
    })
    ;(window as unknown as { __vmsRealtime?: RealtimeClient }).__vmsRealtime = client   // diagnostics (read-only use)
  }
  return client
}

const idle: ConnectionStatus = { state: 'idle', attempt: 0 }

export function useRealtimeStatus(): ConnectionStatus {
  return useSyncExternalStore(
    (listener) => getRealtime().subscribeStatus(listener),
    () => getRealtime().getStatus(),
    () => idle,
  )
}

/** Subscribe to a channel and handle one message type while the component is mounted. */
export function useRealtime<T extends ServerMessage['type']>(channel: Channel | null, type: T, handler: (message: Extract<ServerMessage, { type: T }>) => void): void {
  const handlerRef = useRef(handler)
  handlerRef.current = handler
  const key = channel ? JSON.stringify(channel) : ''
  useEffect(() => {
    if (!channel) return
    const rt = getRealtime()
    const off = rt.on(type, (message) => handlerRef.current(message))
    const unsubscribe = rt.subscribe(channel)
    return () => { off(); unsubscribe() }
  }, [key, type]) // eslint-disable-line react-hooks/exhaustive-deps
}
