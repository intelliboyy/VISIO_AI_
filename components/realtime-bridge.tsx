'use client'

import { useEffect } from 'react'
import { USE_MOCK } from '@/lib/mock/cameras'
import { getRealtime } from '@/lib/realtime'
import { useCameraStore } from '@/lib/stores/camera-store'

/** Opens the tab's WebSocket and feeds app-wide channels into the stores. */
export default function RealtimeBridge() {
  const applyStatus = useCameraStore((state) => state.applyStatus)
  const refresh = useCameraStore((state) => state.refresh)
  useEffect(() => {
    if (USE_MOCK) return
    const rt = getRealtime()
    const offStatus = rt.on('camera_status', (m) => applyStatus(m.camera_id, m.status, m.reason ?? null))
    const offOpen = rt.onOpen(() => { void refresh() })      // gap fill: statuses may have changed while disconnected
    const unsubscribe = rt.subscribe({ channel: 'camera_status' })
    rt.connect()
    return () => { offStatus(); offOpen(); unsubscribe() }
  }, [applyStatus, refresh])
  return null
}
