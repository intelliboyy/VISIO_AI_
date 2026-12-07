// WHEP (WebRTC-HTTP Egress Protocol) client for MediaMTX, independent of React.
//
// Status machine: idle → connecting → online ⇄ stalled → reconnecting → … → failed
//  * connect: recvonly video transceiver, offer, wait ICE gathering (≤ 2 s), POST application/sdp,
//    keep the `Location` session URL and DELETE it on teardown (keepalive, so it survives page unload).
//  * health: getStats() every 2 s; no framesDecoded growth for 5 s ⇒ stalled ⇒ reconnect.
//  * reconnect: exponential backoff 0.5 s → 15 s with ±20 % jitter, give up after maxAttempts ⇒ failed.
//  * hidden tab > 5 s ⇒ release the connection; visible again ⇒ reconnect immediately.
// Per-frame data never touches React: callbacks fire only on status changes and every 2 s for metrics.

export type WhepStatus = 'idle' | 'connecting' | 'online' | 'stalled' | 'reconnecting' | 'failed'

export interface WhepMetrics {
  fps: number
  bitrateKbps: number
  packetsLost: number
  jitterMs: number
  framesDecoded: number
  width: number
  height: number
}

export interface WhepOptions {
  iceServers?: RTCIceServer[]
  maxAttempts?: number
  stallTimeoutMs?: number
  statsIntervalMs?: number
  iceGatherTimeoutMs?: number
  connectTimeoutMs?: number
  hiddenReleaseMs?: number
  /** Optional short-lived stream token (sent as Bearer). */
  getToken?: () => Promise<string | null>
}

export interface WhepHandlers {
  onStatus?: (status: WhepStatus, detail: { attempt: number; error?: string }) => void
  onMetrics?: (metrics: WhepMetrics) => void
}

const DEFAULTS = {
  maxAttempts: 12,
  stallTimeoutMs: 5000,
  statsIntervalMs: 2000,
  iceGatherTimeoutMs: 2000,
  connectTimeoutMs: 15000,
  hiddenReleaseMs: 5000,
}

// ---------- global diagnostics (leak checks, perf HUD) ----------
const livePeers = new Set<RTCPeerConnection>()
const clients = new Set<WhepClient>()
let createdTotal = 0

export function videoDiagnostics() {
  return { livePeerConnections: livePeers.size, activeClients: clients.size, createdTotal }
}

if (typeof window !== 'undefined') {
  ;(window as unknown as { __vmsVideo?: () => ReturnType<typeof videoDiagnostics> }).__vmsVideo = videoDiagnostics
  // Leaving the page: release every MediaMTX session (DELETE uses keepalive).
  window.addEventListener('pagehide', () => clients.forEach((client) => client.stop()))
}

function iceServersFromEnv(): RTCIceServer[] {
  const raw = process.env.NEXT_PUBLIC_ICE_SERVERS // e.g. "stun:stun.l.google.com:19302,turn:user:pass@host:3478"
  if (!raw) return [] // LAN: host candidates are enough
  return raw.split(',').map((entry) => entry.trim()).filter(Boolean).map((entry) => {
    const m = entry.match(/^(turns?):([^:@]+):([^@]+)@(.+)$/)
    return m ? { urls: `${m[1]}:${m[4]}`, username: m[2], credential: m[3] } : { urls: entry }
  })
}

export class WhepClient {
  private opts: Required<Omit<WhepOptions, 'getToken' | 'iceServers'>> & Pick<WhepOptions, 'getToken' | 'iceServers'>
  private pc: RTCPeerConnection | null = null
  private sessionUrl: string | null = null
  private abort: AbortController | null = null
  private status: WhepStatus = 'idle'
  private attempt = 0
  private disposed = false
  private retryTimer = 0
  private statsTimer = 0
  private connectTimer = 0
  private disconnectTimer = 0
  private hiddenTimer = 0
  private releasedForHidden = false
  private lastStats: { at: number; frames: number; bytes: number } | null = null
  private lastProgressAt = 0
  private generation = 0

  constructor(private url: string, private video: HTMLVideoElement, private handlers: WhepHandlers = {}, options: WhepOptions = {}) {
    this.opts = { ...DEFAULTS, ...options, iceServers: options.iceServers ?? iceServersFromEnv() }
    clients.add(this)
    createdTotal += 1
  }

  start(): void {
    if (this.disposed) return
    document.addEventListener('visibilitychange', this.onVisibility)
    void this.connect()
  }

  /** Manual retry (resets the attempt counter). */
  retry(): void {
    if (this.disposed) return
    this.attempt = 0
    window.clearTimeout(this.retryTimer)
    void this.connect()
  }

  stop(): void {
    if (this.disposed) return
    this.disposed = true
    document.removeEventListener('visibilitychange', this.onVisibility)
    window.clearTimeout(this.hiddenTimer)
    this.teardown()
    clients.delete(this)
    this.setStatus('idle')
  }

  // ------------------------------------------------------------------ internals
  private setStatus(status: WhepStatus, error?: string): void {
    if (status === this.status && !error) return
    this.status = status
    this.handlers.onStatus?.(status, { attempt: this.attempt, error })
  }

  private clearTimers(): void {
    window.clearTimeout(this.retryTimer)
    window.clearInterval(this.statsTimer)
    window.clearTimeout(this.connectTimer)
    window.clearTimeout(this.disconnectTimer)
  }

  private teardown(): void {
    this.generation += 1 // invalidates callbacks of the old connection
    this.clearTimers()
    this.abort?.abort()
    this.abort = null
    if (this.pc) {
      const pc = this.pc
      pc.ontrack = null
      pc.onconnectionstatechange = null
      pc.close()
      livePeers.delete(pc)
      this.pc = null
    }
    if (this.sessionUrl) {
      void fetch(this.sessionUrl, { method: 'DELETE', keepalive: true }).catch(() => undefined)
      this.sessionUrl = null
    }
    this.video.srcObject = null
    this.lastStats = null
  }

  private scheduleReconnect(reason: string): void {
    if (this.disposed) return
    this.teardown()
    this.attempt += 1
    if (this.attempt > this.opts.maxAttempts) {
      this.setStatus('failed', reason)
      return
    }
    const base = Math.min(15000, 500 * 2 ** (this.attempt - 1))
    const delay = Math.round(base * (0.8 + Math.random() * 0.4))
    this.setStatus('reconnecting', reason)
    this.retryTimer = window.setTimeout(() => void this.connect(), delay)
  }

  private async connect(): Promise<void> {
    if (this.disposed) return
    this.teardown()
    const generation = this.generation
    const stale = () => this.disposed || generation !== this.generation
    this.setStatus(this.attempt === 0 ? 'connecting' : 'reconnecting')

    const pc = new RTCPeerConnection({ iceServers: this.opts.iceServers, bundlePolicy: 'max-bundle' })
    this.pc = pc
    livePeers.add(pc)
    pc.addTransceiver('video', { direction: 'recvonly' })
    pc.ontrack = (event) => {
      if (stale()) return
      const receiver = event.receiver as RTCRtpReceiver & { jitterBufferTarget?: number | null; playoutDelayHint?: number }
      try { receiver.jitterBufferTarget = 0 } catch { /* unsupported */ }   // Chromium ≥ 114, ms
      try { receiver.playoutDelayHint = 0 } catch { /* unsupported */ }     // legacy Chromium, seconds
      this.video.srcObject = event.streams[0] ?? new MediaStream([event.track])
      this.play()
    }
    pc.onconnectionstatechange = () => {
      if (stale()) return
      const state = pc.connectionState
      if (state === 'failed') this.scheduleReconnect('connection failed')
      else if (state === 'disconnected') {
        // 'disconnected' often recovers by itself (ICE consent); give it 3 s.
        window.clearTimeout(this.disconnectTimer)
        this.disconnectTimer = window.setTimeout(() => { if (!stale() && pc.connectionState === 'disconnected') this.scheduleReconnect('connection lost') }, 3000)
      }
    }
    this.connectTimer = window.setTimeout(() => { if (!stale() && this.status !== 'online') this.scheduleReconnect('connect timeout') }, this.opts.connectTimeoutMs)

    try {
      await pc.setLocalDescription(await pc.createOffer())
      await this.waitIceGathering(pc)
      if (stale()) return
      const headers: Record<string, string> = { 'Content-Type': 'application/sdp' }
      const token = await this.opts.getToken?.()
      if (token) headers.Authorization = `Bearer ${token}`
      this.abort = new AbortController()
      const requestTimeout = window.setTimeout(() => this.abort?.abort(), 10000)
      const response = await fetch(this.url, { method: 'POST', headers, body: pc.localDescription?.sdp ?? '', signal: this.abort.signal })
      window.clearTimeout(requestTimeout)
      if (stale()) {
        // We were torn down while waiting: release the session the server just created.
        const location = response.headers.get('Location')
        if (response.status === 201 && location) void fetch(new URL(location, this.url).toString(), { method: 'DELETE', keepalive: true }).catch(() => undefined)
        return
      }
      if (response.status !== 201) {
        const message = response.status === 404 ? 'stream not available on the media server' : `WHEP ${response.status}`
        this.scheduleReconnect(message)
        return
      }
      const location = response.headers.get('Location')
      this.sessionUrl = location ? new URL(location, this.url).toString() : null
      await pc.setRemoteDescription({ type: 'answer', sdp: await response.text() })
      if (stale()) return
      this.lastProgressAt = performance.now()
      this.statsTimer = window.setInterval(() => void this.pollStats(generation), this.opts.statsIntervalMs)
    } catch (error) {
      if (stale()) return
      this.scheduleReconnect(error instanceof Error ? error.message : 'connect error')
    }
  }

  private waitIceGathering(pc: RTCPeerConnection): Promise<void> {
    if (pc.iceGatheringState === 'complete') return Promise.resolve()
    return new Promise((resolve) => {
      const done = () => { window.clearTimeout(timer); pc.removeEventListener('icegatheringstatechange', check); resolve() }
      const check = () => { if (pc.iceGatheringState === 'complete') done() }
      const timer = window.setTimeout(done, this.opts.iceGatherTimeoutMs)
      pc.addEventListener('icegatheringstatechange', check)
    })
  }

  private play(): void {
    this.video.muted = true
    this.video.playsInline = true
    const attempt = this.video.play()
    attempt?.catch((error: DOMException) => {
      if (error.name !== 'NotAllowedError') return
      // Autoplay blocked (rare for muted video): resume on the first user gesture.
      const resume = () => { void this.video.play().catch(() => undefined); window.removeEventListener('pointerdown', resume) }
      window.addEventListener('pointerdown', resume, { once: true })
    })
  }

  private async pollStats(generation: number): Promise<void> {
    const pc = this.pc
    if (!pc || generation !== this.generation || this.disposed) return
    let inbound: (RTCInboundRtpStreamStats & { framesDecoded?: number; frameWidth?: number; frameHeight?: number }) | undefined
    try {
      const report = await pc.getStats()
      report.forEach((stat) => { if (stat.type === 'inbound-rtp' && (stat as RTCInboundRtpStreamStats).kind === 'video') inbound = stat as typeof inbound })
    } catch { return }
    if (generation !== this.generation || !inbound) return
    const now = performance.now()
    const frames = inbound.framesDecoded ?? 0
    const bytes = inbound.bytesReceived ?? 0
    const previous = this.lastStats
    this.lastStats = { at: now, frames, bytes }
    if (!previous || frames > previous.frames) this.lastProgressAt = frames > 0 ? now : this.lastProgressAt
    if (frames > 0 && (!previous || frames > previous.frames)) {
      if (this.status !== 'online') { this.attempt = 0; window.clearTimeout(this.connectTimer); this.setStatus('online') }
    } else if (this.status === 'online' && now - this.lastProgressAt >= this.opts.stallTimeoutMs) {
      this.setStatus('stalled')
      this.scheduleReconnect('no frames decoded for 5 s')
      return
    }
    if (previous && now > previous.at) {
      const seconds = (now - previous.at) / 1000
      this.handlers.onMetrics?.({
        fps: Math.round(((frames - previous.frames) / seconds) * 10) / 10,
        bitrateKbps: Math.round(((bytes - previous.bytes) * 8) / 1000 / seconds),
        packetsLost: inbound.packetsLost ?? 0,
        jitterMs: Math.round((inbound.jitter ?? 0) * 1000),
        framesDecoded: frames,
        width: inbound.frameWidth ?? 0,
        height: inbound.frameHeight ?? 0,
      })
    }
  }

  private onVisibility = () => {
    window.clearTimeout(this.hiddenTimer)
    if (document.visibilityState === 'hidden') {
      this.hiddenTimer = window.setTimeout(() => {
        if (this.disposed) return
        this.releasedForHidden = true
        this.teardown()
        this.setStatus('idle')
      }, this.opts.hiddenReleaseMs)
    } else if (this.releasedForHidden) {
      this.releasedForHidden = false
      this.attempt = 0
      void this.connect()
    }
  }
}
