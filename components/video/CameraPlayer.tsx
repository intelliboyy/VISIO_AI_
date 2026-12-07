'use client'

import { authService } from '@/lib/services/auth'
import { useReleaseImage } from '@/components/ui/use-release-image'
import { SNAPSHOT_REFRESH, usePreferences } from '@/lib/stores/preferences-store'
import { CameraOff, RotateCcw, TriangleAlert } from 'lucide-react'
import { memo, useCallback, useEffect, useRef, useState, type ReactNode } from 'react'
import { attachMockScene } from '@/lib/mock/scene'
import { USE_MOCK, type Camera, type CameraStatus } from '@/lib/mock/cameras'
import { WhepClient, type WhepMetrics, type WhepStatus } from '@/lib/video/whepClient'
import { getContainedFrameRect, type FrameRect } from '@/lib/geometry/frameTransform'
import styles from './CameraPlayer.module.css'

export type PlayerStatus = CameraStatus | 'connecting'
export interface CameraPlayerProps {
  camera: Camera
  quality: 'tile' | 'focus'
  mode: 'live' | 'snapshot'
  onStatus?: (status: PlayerStatus) => void
  /** Live mode only: decoded fps / bitrate / loss, every 2 s. */
  onMetrics?: (metrics: WhepMetrics) => void
  onVideoSize?: (rect: FrameRect) => void
  overlay?: ReactNode
}

function StatusLayer({ status, lastSeen, onRetry }: { status: PlayerStatus; lastSeen: string | null; onRetry: () => void }) {
  if (status === 'online' || status === 'degraded') return status === 'degraded' ? <div className={styles.degraded}><TriangleAlert /> Stream degraded</div> : null
  if (status === 'connecting') return <div className={styles.connecting}><span className={styles.shimmer} /><span>Connecting…</span></div>
  return <div className={styles.offline}><div className={styles.hatch} /><CameraOff /><b>No signal</b><small>{lastSeen ? `Last seen ${new Date(lastSeen).toLocaleTimeString()}` : 'Camera is offline'}</small><button onClick={onRetry}><RotateCcw />Retry</button></div>
}

function SnapshotPlayer({ camera, onVideoSize }: Pick<CameraPlayerProps, 'camera' | 'onVideoSize'>) {
  const [source, setSource] = useState(camera.stream.tile_snapshot_url || camera.stream.snapshot_url)
  const [previous, setPrevious] = useState('')
  const [refreshedAt, setRefreshedAt] = useState(0)
  const frame = camera.resolution ?? { w: 1920, h: 1080 }
  const rootRef = useRef<HTMLDivElement>(null)
  const imageRef = useRef<HTMLImageElement>(null)
  useReleaseImage(imageRef, Boolean(source))
  const every = usePreferences((s) => SNAPSHOT_REFRESH[s.preferences.snapshotRefresh] ?? 3000)
  const reportSize = useCallback(() => {
    const root = rootRef.current
    if (!root || !onVideoSize) return
    const bounds = root.getBoundingClientRect()
    onVideoSize(getContainedFrameRect({ x: 0, y: 0, width: bounds.width, height: bounds.height }, { width: frame.w, height: frame.h }))
  }, [frame.h, frame.w, onVideoSize])

  useEffect(() => {
    const root = rootRef.current
    if (!root) return
    const observer = new ResizeObserver(reportSize)
    observer.observe(root)
    reportSize()
    return () => observer.disconnect()
  }, [reportSize])

  useEffect(() => {
    const url = camera.stream.tile_snapshot_url || camera.stream.snapshot_url
    if (!url) return
    let timeout = 0
    let disposed = false
    let loading: HTMLImageElement | null = null
    const refresh = () => {
      const interval = every * (0.8 + Math.random() * 0.4)
      timeout = window.setTimeout(async () => {
        if (disposed) return
        if (document.visibilityState === 'hidden') { refresh(); return }
        const next = `${url}${url.includes('?') ? '&' : '?'}_=${Date.now()}`
        const image = new Image()                    // same request mode as the visible <img>: downloaded once
        image.src = next
        loading = image
        try {
          await image.decode()
          if (!disposed) {
            setPrevious(source)
            setSource(next)
            setRefreshedAt(Date.now())
            window.setTimeout(() => { if (!disposed) setPrevious('') }, 250)
          }
        } catch { /* Keep the last good frame visible when a snapshot request fails. */ }
        if (!disposed) refresh()
      }, interval)
    }
    refresh()
    return () => { disposed = true; window.clearTimeout(timeout); if (loading && !loading.complete) loading.src = '' }
  }, [camera.stream.snapshot_url, camera.stream.tile_snapshot_url, source, every])

  return <div ref={rootRef} className={styles.surface}>
    {source ? <>
      {previous && <img className={`${styles.snapshot} ${styles.previous}`} src={previous} alt="Previous camera snapshot" />}
      <img ref={imageRef} className={styles.snapshot} src={source} alt={`Snapshot from ${camera.name}`} onLoad={reportSize} />
    </> : <MockScene camera={camera} fps={1} onVideoSize={onVideoSize} />}
    <span className={styles.snapshotBadge}>SNAPSHOT · {refreshedAt ? 'LIVE' : `${every / 1000}s`}</span>
  </div>
}

function MockScene({ camera, fps, onVideoSize }: { camera: Camera; fps: number; onVideoSize?: (rect: FrameRect) => void }) {
  const canvasRef = useRef<HTMLCanvasElement>(null)
  const rootRef = useRef<HTMLDivElement>(null)
  const frame = camera.resolution ?? { w: 1920, h: 1080 }
  const reportSize = useCallback(() => {
    const root = rootRef.current
    if (!root || !onVideoSize) return
    const bounds = root.getBoundingClientRect()
    onVideoSize(getContainedFrameRect({ x: 0, y: 0, width: bounds.width, height: bounds.height }, { width: frame.w, height: frame.h }))
  }, [frame.h, frame.w, onVideoSize])
  useEffect(() => {
    const canvas = canvasRef.current
    const root = rootRef.current
    if (!canvas || !root) return
    const detach = attachMockScene(canvas, camera, fps)
    const observer = new ResizeObserver(reportSize)
    observer.observe(root)
    reportSize()
    return () => { observer.disconnect(); detach() }
  }, [camera, fps, reportSize])
  return <div ref={rootRef} className={styles.surface}><canvas ref={canvasRef} className={styles.canvas} aria-label={`Live video from ${camera.name}`} /></div>
}

function WHEPPlayer({ url, onStatus, onMetrics, onVideoSize, onRetryReady }: { url: string | null; onStatus: (status: WhepStatus, detail: { attempt: number; error?: string }) => void; onMetrics?: (metrics: WhepMetrics) => void; onVideoSize?: (rect: FrameRect) => void; onRetryReady: (retry: () => void) => void }) {
  const videoRef = useRef<HTMLVideoElement>(null)
  const sizeRef = useRef(onVideoSize)
  sizeRef.current = onVideoSize

  // Report the letterboxed frame rectangle (real video size) for overlays/editors.
  useEffect(() => {
    const video = videoRef.current
    if (!video) return
    const report = () => {
      if (!sizeRef.current || !video.videoWidth) return
      const bounds = video.getBoundingClientRect()
      sizeRef.current(getContainedFrameRect({ x: 0, y: 0, width: bounds.width, height: bounds.height }, { width: video.videoWidth, height: video.videoHeight }))
    }
    const observer = new ResizeObserver(report)
    observer.observe(video)
    video.addEventListener('resize', report) // fires when the decoded resolution changes
    return () => { observer.disconnect(); video.removeEventListener('resize', report) }
  }, [])
  // Handlers live in refs so a parent re-render (e.g. the 5 s camera-list refresh) never reconnects the stream.
  const statusRef = useRef(onStatus)
  const metricsRef = useRef(onMetrics)
  statusRef.current = onStatus
  metricsRef.current = onMetrics

  useEffect(() => {
    const video = videoRef.current
    if (!video) return
    if (!url) { statusRef.current('failed', { attempt: 0, error: 'no stream URL' }); return }
    const client = new WhepClient(url, video, {
      onStatus: (status, detail) => statusRef.current(status, detail),
      onMetrics: (metrics) => metricsRef.current?.(metrics),
    }, { getToken: () => authService.streamToken() })    // MediaMTX lets other computers watch only with this
    onRetryReady(() => client.retry())
    client.start()
    return () => { client.stop(); onRetryReady(() => undefined) }
  }, [url, onRetryReady])

  return <div className={styles.surface}><video ref={videoRef} className={styles.video} autoPlay muted playsInline disablePictureInPicture /></div>
}

function LiveStatusLayer({ status, attempt, error, cameraStatus, onRetry }: { status: WhepStatus; attempt: number; error?: string; cameraStatus: CameraStatus; onRetry: () => void }) {
  if (status === 'online') return cameraStatus === 'degraded' ? <div className={styles.degraded}><TriangleAlert /> Stream degraded</div> : null
  if (status === 'failed') return <div className={styles.offline}><div className={styles.hatch} /><CameraOff /><b>Stream unavailable</b><small>{error ?? 'Could not connect'}</small><button onClick={onRetry}><RotateCcw />Retry</button></div>
  const label = status === 'stalled' ? 'Stream stalled' : status === 'reconnecting' ? `Reconnecting${attempt ? ` · attempt ${attempt}` : ''}…` : status === 'idle' ? 'Paused (tab hidden)' : 'Connecting…'
  return <div className={styles.connecting}><span className={styles.shimmer} /><span>{label}</span>{status === 'reconnecting' && error ? <small>{error}</small> : null}</div>
}

function CameraPlayerBase({ camera, quality, mode, onStatus, onMetrics, onVideoSize, overlay }: CameraPlayerProps) {
  const [live, setLive] = useState<{ status: WhepStatus; attempt: number; error?: string }>({ status: 'connecting', attempt: 0 })
  const retryRef = useRef<() => void>(() => undefined)
  const setRetry = useCallback((retry: () => void) => { retryRef.current = retry }, [])
  const handleStatus = useCallback((status: WhepStatus, detail: { attempt: number; error?: string }) => {
    setLive({ status, attempt: detail.attempt, error: detail.error })
    onStatus?.(status === 'online' ? (camera.status === 'degraded' ? 'degraded' : 'online') : status === 'failed' ? 'offline' : 'connecting')
  }, [camera.status, onStatus])
  const url = quality === 'tile' ? camera.stream.whep_url_sub : camera.stream.whep_url_main

  if (mode === 'snapshot') return <SnapshotPlayer camera={camera} onVideoSize={onVideoSize} />
  if (USE_MOCK) return <div className={styles.player} data-status={camera.status}>
    <MockScene camera={camera} fps={quality === 'tile' ? 15 : 25} onVideoSize={onVideoSize} />
    <StatusLayer status={camera.status} lastSeen={camera.last_seen} onRetry={() => undefined} />
    {overlay}
  </div>
  return <div className={styles.player} data-status={live.status}>
    <WHEPPlayer url={url} onStatus={handleStatus} onMetrics={onMetrics} onVideoSize={onVideoSize} onRetryReady={setRetry} />
    <LiveStatusLayer status={live.status} attempt={live.attempt} error={live.error} cameraStatus={camera.status} onRetry={() => retryRef.current()} />
    {overlay}
  </div>
}

export const CameraPlayer = memo(CameraPlayerBase)
CameraPlayer.displayName = 'CameraPlayer'
