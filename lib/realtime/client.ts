// RealtimeClient — one multiplexed WebSocket per tab (contract §6, agent tasks "Realtime client hardening").
//
// * subscribe() is ref-counted per channel; subscribe/unsubscribe messages are batched per tick.
// * ≤ 20 `detections` subscriptions enforced client-side (the server enforces it too).
// * Latest detection frame per camera is kept OUTSIDE React (getLatestDetections) for canvas
//   overlays; frames with seq ≤ last seen are discarded.
// * Heartbeat: ping every 10 s; no message for 20 s ⇒ reconnect. Backoff 0.5 → 15 s + jitter,
//   then re-send every active subscription. Hidden tab > 5 s ⇒ drop detections subscriptions.
// * Every incoming message is validated with Zod; malformed ones are dropped (rate-limited warning).
// * Clock offset to the server estimated from pong.server_ts_ms (for latency HUDs).
import * as z from 'zod/mini'

export const MAX_DETECTION_SUBSCRIPTIONS = 20

export type Channel =
  | { channel: 'events' | 'camera_status' | 'system_metrics' }
  | { channel: 'session_status' | 'camera_stats'; session_id?: string }
  | { channel: 'detections'; session_id?: string; camera_id: string }

export type ConnectionState = 'idle' | 'connecting' | 'connected' | 'reconnecting' | 'offline'
export interface ConnectionStatus { state: ConnectionState; attempt: number; lastError?: string }

const bbox = z.tuple([z.number(), z.number(), z.number(), z.number()])
const record = () => z.record(z.string(), z.unknown())
const detectionsSchema = z.looseObject({
  type: z.literal('detections'),
  session_id: z.optional(z.string()),
  camera_id: z.string(),
  seq: z.int(),
  frame_ts_ms: z.optional(z.number()),
  server_ts_ms: z.optional(z.number()),
  frame_size: z.optional(z.object({ w: z.number(), h: z.number() })),
  objects: z._default(z.array(z.looseObject({ track_id: z.optional(z.number()), class: z.optional(z.string()), conf: z.optional(z.number()), bbox: z.optional(bbox) })), []),
  overlay: z._default(record(), {}),
  metrics: z._default(record(), {}),
})
const messageSchema = z.discriminatedUnion('type', [
  detectionsSchema,
  z.looseObject({ type: z.literal('pong'), t: z.optional(z.nullable(z.number())), server_ts_ms: z.number() }),
  z.looseObject({ type: z.literal('error'), code: z.string(), message: z.optional(z.string()), channel: z.optional(record()) }),
  z.looseObject({ type: z.literal('camera_status'), camera_id: z.string(), status: z.enum(['online', 'connecting', 'offline', 'degraded']), reason: z.optional(z.nullable(z.string())) }),
  z.looseObject({ type: z.literal('session_status'), session: z.looseObject({ id: z.string(), status: z.string() }) }),
  z.looseObject({ type: z.literal('camera_stats'), session_id: z.string(), cameras: z.array(z.looseObject({ camera_id: z.string() })) }),
  z.looseObject({ type: z.literal('system_metrics') }),
  z.looseObject({ type: z.literal('event_created'), event: z.looseObject({ id: z.string() }) }),
  z.looseObject({ type: z.literal('event_updated'), event: z.looseObject({ id: z.string() }) }),
])

export type DetectionsMessage = z.infer<typeof detectionsSchema>
export type ServerMessage = z.infer<typeof messageSchema>
type MessageOf<T extends ServerMessage['type']> = Extract<ServerMessage, { type: T }>
type Handler<T extends ServerMessage['type']> = (message: MessageOf<T>) => void

export interface RealtimeOptions {
  url: string | (() => string)
  WebSocketImpl?: typeof WebSocket
  heartbeatMs?: number
  idleTimeoutMs?: number
  hiddenReleaseMs?: number
  maxBackoffMs?: number
  /** A socket that is not open after this long is abandoned (e.g. a proxy holding the upgrade while the backend is down). */
  connectTimeoutMs?: number
  random?: () => number
}

export const channelKey = (ch: Channel): string =>
  [ch.channel, 'session_id' in ch ? ch.session_id ?? '' : '', 'camera_id' in ch ? ch.camera_id : ''].join('|')

export class SubscriptionLimitError extends Error {
  code = 'DISPLAY_LIMIT_EXCEEDED'
}

export class RealtimeClient {
  private ws: WebSocket | null = null
  private opts: Required<Omit<RealtimeOptions, 'WebSocketImpl'>> & { WebSocketImpl?: typeof WebSocket }
  private wanted = new Map<string, { channel: Channel; refs: number }>()
  private pendingSub = new Map<string, Channel>()
  private pendingUnsub = new Map<string, Channel>()
  private flushScheduled = false
  private handlers = new Map<string, Set<(message: ServerMessage) => void>>()
  private statusListeners = new Set<() => void>()
  private openHandlers = new Set<() => void>()
  private latest = new Map<string, DetectionsMessage>()
  private lastSeq = new Map<string, number>()
  private attempt = 0
  private retryTimer: ReturnType<typeof setTimeout> | undefined
  private heartbeatTimer: ReturnType<typeof setInterval> | undefined
  private hiddenTimer: ReturnType<typeof setTimeout> | undefined
  private connectTimer: ReturnType<typeof setTimeout> | undefined
  private lastMessageAt = 0
  private detectionsSuspended = false
  private stopped = true
  private warnings = 0
  status: ConnectionStatus = { state: 'idle', attempt: 0 }
  clockOffsetMs: number | null = null
  messagesReceived = 0
  invalidMessages = 0

  constructor(options: RealtimeOptions) {
    this.opts = { heartbeatMs: 10_000, idleTimeoutMs: 20_000, hiddenReleaseMs: 5_000, maxBackoffMs: 15_000, connectTimeoutMs: 4_000, random: Math.random, ...options }
  }

  // ------------------------------------------------------------------ lifecycle
  connect(): void {
    if (!this.stopped) return
    this.stopped = false
    if (typeof document !== 'undefined') document.addEventListener('visibilitychange', this.onVisibility)
    this.open()
  }

  close(): void {
    this.stopped = true
    if (typeof document !== 'undefined') document.removeEventListener('visibilitychange', this.onVisibility)
    clearTimeout(this.retryTimer)
    clearInterval(this.heartbeatTimer)
    clearTimeout(this.hiddenTimer)
    clearTimeout(this.connectTimer)
    const ws = this.ws
    this.ws = null
    if (ws) { ws.onclose = null; ws.close(1000) }
    this.setStatus({ state: 'idle', attempt: 0 })
  }

  private open(): void {
    if (this.stopped) return
    const Impl = this.opts.WebSocketImpl ?? WebSocket
    const url = typeof this.opts.url === 'function' ? this.opts.url() : this.opts.url
    this.setStatus({ state: this.attempt === 0 ? 'connecting' : 'reconnecting', attempt: this.attempt, lastError: this.status.lastError })
    let ws: WebSocket
    try {
      ws = new Impl(url)
    } catch (error) {
      this.scheduleReconnect(error instanceof Error ? error.message : 'cannot open WebSocket')
      return
    }
    this.ws = ws
    clearTimeout(this.connectTimer)
    this.connectTimer = setTimeout(() => {
      if (ws !== this.ws || ws.readyState === 1) return
      this.ws = null
      ws.onclose = null
      ws.close()
      this.scheduleReconnect('connect timeout')
    }, this.opts.connectTimeoutMs)
    ws.onopen = () => {
      if (ws !== this.ws) return
      clearTimeout(this.connectTimer)
      this.attempt = 0
      this.lastMessageAt = Date.now()
      this.setStatus({ state: 'connected', attempt: 0, lastError: undefined })
      // Re-subscribe everything we want (server does not remember us across connections).
      this.pendingSub.clear()
      this.pendingUnsub.clear()
      const channels = [...this.wanted.values()].map((entry) => entry.channel).filter((ch) => !(this.detectionsSuspended && ch.channel === 'detections'))
      if (channels.length) this.send({ type: 'subscribe', channels })
      this.ping()
      clearInterval(this.heartbeatTimer)
      this.heartbeatTimer = setInterval(() => this.heartbeat(), this.opts.heartbeatMs)
      this.openHandlers.forEach((handler) => { try { handler() } catch (error) { console.error('[realtime] open handler failed', error) } })
    }
    ws.onmessage = (event) => this.onMessage(event.data)
    ws.onclose = (event) => {
      if (ws !== this.ws) return
      this.ws = null
      clearInterval(this.heartbeatTimer)
      clearTimeout(this.connectTimer)
      this.scheduleReconnect(`closed (${event.code})`)
    }
    ws.onerror = () => { /* onclose follows and handles reconnection */ }
  }

  private scheduleReconnect(reason: string): void {
    if (this.stopped) return
    this.attempt += 1
    const base = Math.min(this.opts.maxBackoffMs, 500 * 2 ** (this.attempt - 1))
    const delay = Math.round(base * (0.8 + this.opts.random() * 0.4))
    this.setStatus({ state: this.attempt > 6 ? 'offline' : 'reconnecting', attempt: this.attempt, lastError: reason })
    clearTimeout(this.retryTimer)
    this.retryTimer = setTimeout(() => this.open(), delay)
  }

  private heartbeat(): void {
    if (Date.now() - this.lastMessageAt > this.opts.idleTimeoutMs) {
      // Silent connection (half-open TCP, sleeping laptop…): drop it and reconnect.
      const ws = this.ws
      this.ws = null
      clearInterval(this.heartbeatTimer)
      ws?.close(4000, 'heartbeat timeout')
      this.scheduleReconnect('heartbeat timeout')
      return
    }
    this.ping()
  }

  private ping(): void {
    this.send({ type: 'ping', t: Date.now() })
  }

  private send(message: unknown): void {
    if (this.ws && this.ws.readyState === 1) this.ws.send(JSON.stringify(message))
  }

  // ------------------------------------------------------------------ subscriptions
  /** Subscribe; returns an unsubscribe function. Throws SubscriptionLimitError for the 21st detections channel. */
  subscribe(channel: Channel): () => void {
    const key = channelKey(channel)
    const entry = this.wanted.get(key)
    if (entry) {
      entry.refs += 1
    } else {
      if (channel.channel === 'detections' && this.detectionCount() >= MAX_DETECTION_SUBSCRIPTIONS) {
        throw new SubscriptionLimitError(`At most ${MAX_DETECTION_SUBSCRIPTIONS} cameras can stream detections at once`)
      }
      this.wanted.set(key, { channel, refs: 1 })
      this.pendingUnsub.delete(key)
      if (!(channel.channel === 'detections' && this.detectionsSuspended)) this.pendingSub.set(key, channel)
      this.scheduleFlush()
    }
    let done = false
    return () => {
      if (done) return
      done = true
      this.release(key)
    }
  }

  private release(key: string): void {
    const entry = this.wanted.get(key)
    if (!entry) return
    entry.refs -= 1
    if (entry.refs > 0) return
    this.wanted.delete(key)
    if (this.pendingSub.delete(key)) return          // never sent: nothing to undo
    this.pendingUnsub.set(key, entry.channel)
    if (entry.channel.channel === 'detections') {
      this.latest.delete(entry.channel.camera_id)
      this.lastSeq.delete(entry.channel.camera_id)
    }
    this.scheduleFlush()
  }

  detectionCount(): number {
    let n = 0
    this.wanted.forEach((entry) => { if (entry.channel.channel === 'detections') n += 1 })
    return n
  }

  private scheduleFlush(): void {
    if (this.flushScheduled) return
    this.flushScheduled = true
    queueMicrotask(() => {
      this.flushScheduled = false
      if (this.pendingUnsub.size) this.send({ type: 'unsubscribe', channels: [...this.pendingUnsub.values()] })
      if (this.pendingSub.size) this.send({ type: 'subscribe', channels: [...this.pendingSub.values()] })
      // Messages sent while disconnected are dropped; onopen re-subscribes from `wanted`.
      this.pendingSub.clear()
      this.pendingUnsub.clear()
    })
  }

  // ------------------------------------------------------------------ incoming
  private onMessage(data: unknown): void {
    this.lastMessageAt = Date.now()
    let parsed: ServerMessage
    try {
      const result = messageSchema.safeParse(JSON.parse(String(data)))
      if (!result.success) { const issue = result.error.issues[0]; throw new Error(issue ? `${issue.path.join('.') || 'message'}: ${issue.message}` : 'invalid message') }
      parsed = result.data
    } catch (error) {
      this.invalidMessages += 1
      if (this.warnings < 5) { this.warnings += 1; console.warn('[realtime] dropped malformed message:', error instanceof Error ? error.message : error) }
      return
    }
    this.messagesReceived += 1
    if (parsed.type === 'pong' && typeof parsed.t === 'number') {
      const now = Date.now()
      this.clockOffsetMs = Math.round(parsed.server_ts_ms - (parsed.t + (now - parsed.t) / 2))
    }
    if (parsed.type === 'detections') {
      const last = this.lastSeq.get(parsed.camera_id) ?? -1
      if (parsed.seq <= last) return                  // out of order / duplicate
      if (!this.wantsDetections(parsed.camera_id)) return     // late frame after unsubscribe
      this.lastSeq.set(parsed.camera_id, parsed.seq)
      this.latest.set(parsed.camera_id, parsed)
    }
    this.emit(parsed)
  }

  private wantsDetections(cameraId: string): boolean {
    for (const entry of this.wanted.values()) if (entry.channel.channel === 'detections' && entry.channel.camera_id === cameraId) return true
    return false
  }

  private emit(message: ServerMessage): void {
    this.handlers.get(message.type)?.forEach((handler) => {
      try { handler(message) } catch (error) { console.error('[realtime] handler failed', error) }
    })
  }

  on<T extends ServerMessage['type']>(type: T, handler: Handler<T>): () => void {
    const set = this.handlers.get(type) ?? new Set()
    set.add(handler as (message: ServerMessage) => void)
    this.handlers.set(type, set)
    return () => set.delete(handler as (message: ServerMessage) => void)
  }

  /** Called after every (re)connect — use it to refetch what may have been missed (e.g. events). */
  onOpen(handler: () => void): () => void {
    this.openHandlers.add(handler)
    return () => this.openHandlers.delete(handler)
  }

  getLatestDetections(cameraId: string): DetectionsMessage | undefined {
    return this.latest.get(cameraId)
  }

  // ------------------------------------------------------------------ status (for useSyncExternalStore)
  subscribeStatus = (listener: () => void): (() => void) => {
    this.statusListeners.add(listener)
    return () => this.statusListeners.delete(listener)
  }

  getStatus = (): ConnectionStatus => this.status

  private setStatus(status: ConnectionStatus): void {
    if (status.state === this.status.state && status.attempt === this.status.attempt && status.lastError === this.status.lastError) return
    this.status = status
    this.statusListeners.forEach((listener) => listener())
  }

  // ------------------------------------------------------------------ hidden tab
  private onVisibility = () => {
    clearTimeout(this.hiddenTimer)
    if (document.visibilityState === 'hidden') {
      this.hiddenTimer = setTimeout(() => this.suspendDetections(true), this.opts.hiddenReleaseMs)
    } else {
      this.suspendDetections(false)
    }
  }

  suspendDetections(suspend: boolean): void {
    if (suspend === this.detectionsSuspended) return
    this.detectionsSuspended = suspend
    const channels = [...this.wanted.values()].map((e) => e.channel).filter((ch) => ch.channel === 'detections')
    if (!channels.length) return
    this.send({ type: suspend ? 'unsubscribe' : 'subscribe', channels })
    if (suspend) { this.latest.clear(); this.lastSeq.clear() }
  }
}
