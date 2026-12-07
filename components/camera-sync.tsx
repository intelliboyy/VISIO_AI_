'use client'

import { useEffect } from 'react'
import { USE_MOCK } from '@/lib/mock/cameras'
import { useCameraStore } from '@/lib/stores/camera-store'
import { useGroupStore } from '@/lib/stores/group-store'

const REFRESH_MS = 5000 // matches the backend status monitor interval

/** Keeps the camera store in sync with the backend registry (statuses, new/removed cameras). */
export default function CameraSync() {
  const refresh = useCameraStore((state) => state.refresh)
  const cameras = useCameraStore((state) => state.cameras)
  const addCameraGroups = useGroupStore((state) => state.addCameraGroups)
  useEffect(() => { if (!USE_MOCK) addCameraGroups(cameras) }, [cameras, addCameraGroups])
  useEffect(() => {
    if (USE_MOCK) return
    let timer = 0
    const tick = async () => {
      if (document.visibilityState === 'visible') await refresh()
      timer = window.setTimeout(tick, REFRESH_MS)
    }
    void tick()
    const onVisible = () => { if (document.visibilityState === 'visible') void refresh() }
    document.addEventListener('visibilitychange', onVisible)
    return () => { window.clearTimeout(timer); document.removeEventListener('visibilitychange', onVisible) }
  }, [refresh])
  return null
}
