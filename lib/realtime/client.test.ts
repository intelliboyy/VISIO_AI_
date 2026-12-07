import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { MAX_DETECTION_SUBSCRIPTIONS, RealtimeClient, SubscriptionLimitError } from './client'

class FakeWS {
  static instances: FakeWS[] = []
  readyState = 0
  sent: unknown[] = []
  closedWith: number | null = null
  onopen: (() => void) | null = null
  onmessage: ((event: { data: string }) => void) | null = null
  onclose: ((event: { code: number }) => void) | null = null
  onerror: (() => void) | null = null
  constructor(public url: string) { FakeWS.instances.push(this) }
  send(data: string) { this.sent.push(JSON.parse(data)) }
  close(code = 1000) { this.closedWith = code; this.readyState = 3 }
  // test helpers
  open() { this.readyState = 1; this.onopen?.() }
  serverClose(code = 1006) { this.readyState = 3; this.onclose?.({ code }) }
  push(message: unknown) { this.onmessage?.({ data: typeof message === 'string' ? message : JSON.stringify(message) }) }
  ofType(type: string) { return this.sent.filter((m) => (m as { type: string }).type === type) as { type: string; channels?: unknown[]; t?: number }[] }
}

const last = () => FakeWS.instances[FakeWS.instances.length - 1]
const flush = () => Promise.resolve()   // let queued microtasks (batched subscribe) run
const make = () => new RealtimeClient({ url: 'ws://test/ws/v1', WebSocketImpl: FakeWS as unknown as typeof WebSocket, random: () => 0.5 })
const det = (camera_id: string, seq: number) => ({ type: 'detections', camera_id, seq, objects: [], overlay: {}, metrics: {} })

beforeEach(() => { FakeWS.instances = []; vi.useFakeTimers(); vi.spyOn(console, 'warn').mockImplementation(() => undefined) })
afterEach(() => { vi.useRealTimers(); vi.restoreAllMocks() })

describe('RealtimeClient', () => {
  it('batches subscriptions into one message and ref-counts them', async () => {
    const rt = make()
    rt.connect(); last().open()
    const a = rt.subscribe({ channel: 'events' })
    const b = rt.subscribe({ channel: 'camera_status' })
    const a2 = rt.subscribe({ channel: 'events' })                    // same channel: ref-count only
    await flush()
    const subs = last().ofType('subscribe')
    expect(subs).toHaveLength(1)
    expect(subs[0].channels).toEqual([{ channel: 'events' }, { channel: 'camera_status' }])
    a(); await flush()
    expect(last().ofType('unsubscribe')).toHaveLength(0)              // still referenced by a2
    a2(); b(); await flush()
    expect(last().ofType('unsubscribe')[0].channels).toEqual([{ channel: 'events' }, { channel: 'camera_status' }])
  })

  it('subscribe+unsubscribe in the same tick sends nothing', async () => {
    const rt = make(); rt.connect(); last().open()
    rt.subscribe({ channel: 'events' })()
    await flush()
    expect(last().ofType('subscribe')).toHaveLength(0)
    expect(last().ofType('unsubscribe')).toHaveLength(0)
  })

  it('enforces the 20 detections limit client-side', () => {
    const rt = make()
    for (let i = 0; i < MAX_DETECTION_SUBSCRIPTIONS; i++) rt.subscribe({ channel: 'detections', camera_id: `CAM-${i}` })
    expect(() => rt.subscribe({ channel: 'detections', camera_id: 'CAM-20' })).toThrow(SubscriptionLimitError)
    expect(() => rt.subscribe({ channel: 'detections', camera_id: 'CAM-3' })).not.toThrow()   // existing: just a ref
    expect(rt.detectionCount()).toBe(20)
  })

  it('keeps the latest detections per camera and drops out-of-order frames', () => {
    const rt = make(); rt.connect(); last().open()
    rt.subscribe({ channel: 'detections', camera_id: 'CAM-1' })
    const seen: number[] = []
    rt.on('detections', (m) => seen.push(m.seq))
    last().push(det('CAM-1', 5)); last().push(det('CAM-1', 3)); last().push(det('CAM-1', 5)); last().push(det('CAM-1', 6))
    last().push(det('CAM-9', 1))                                       // not subscribed
    expect(seen).toEqual([5, 6])
    expect(rt.getLatestDetections('CAM-1')?.seq).toBe(6)
    expect(rt.getLatestDetections('CAM-9')).toBeUndefined()
  })

  it('drops malformed messages without breaking the stream', () => {
    const rt = make(); rt.connect(); last().open()
    const statuses: string[] = []
    rt.on('camera_status', (m) => statuses.push(m.status))
    last().push('{not json')
    last().push({ type: 'camera_status', camera_id: 'CAM-1', status: 'exploded' })   // invalid enum
    last().push({ type: 'detections', camera_id: 'CAM-1' })                            // missing seq
    last().push({ type: 'camera_status', camera_id: 'CAM-1', status: 'offline' })
    expect(statuses).toEqual(['offline'])
    expect(rt.invalidMessages).toBe(3)
  })

  it('reconnects with exponential backoff and re-subscribes everything', async () => {
    const rt = make()
    const states: string[] = []
    rt.subscribeStatus(() => states.push(`${rt.status.state}:${rt.status.attempt}`))
    rt.connect(); last().open()
    rt.subscribe({ channel: 'events' })
    rt.subscribe({ channel: 'detections', session_id: 's1', camera_id: 'CAM-1' })
    await flush()
    last().serverClose()
    expect(FakeWS.instances).toHaveLength(1)
    vi.advanceTimersByTime(499); expect(FakeWS.instances).toHaveLength(1)
    vi.advanceTimersByTime(1); expect(FakeWS.instances).toHaveLength(2)     // 500 ms (jitter factor 1.0)
    last().serverClose()
    vi.advanceTimersByTime(999); expect(FakeWS.instances).toHaveLength(2)
    vi.advanceTimersByTime(1); expect(FakeWS.instances).toHaveLength(3)     // 1000 ms
    last().open()
    const resub = last().ofType('subscribe')
    expect(resub).toHaveLength(1)
    expect(resub[0].channels).toEqual([{ channel: 'events' }, { channel: 'detections', session_id: 's1', camera_id: 'CAM-1' }])
    expect(states).toEqual(['connecting:0', 'connected:0', 'reconnecting:1', 'reconnecting:2', 'connected:0'])
  })

  it('backoff is capped at 15 s and status becomes offline after repeated failures', () => {
    const rt = make(); rt.connect()
    for (let i = 0; i < 10; i++) { last().serverClose(); vi.advanceTimersByTime(15_000) }
    expect(rt.status.state).toBe('reconnecting')                           // a new attempt is in flight
    last().serverClose()
    expect(rt.status.state).toBe('offline')
    const before = FakeWS.instances.length
    vi.advanceTimersByTime(14_999); expect(FakeWS.instances.length).toBe(before)
    vi.advanceTimersByTime(1); expect(FakeWS.instances.length).toBe(before + 1)
  })

  it('heartbeat: pings every 10 s and reconnects after 20 s of silence', () => {
    const rt = make(); rt.connect(); last().open()
    const ws = last()
    expect(ws.ofType('ping')).toHaveLength(1)                              // immediate ping on open
    vi.advanceTimersByTime(10_000); expect(ws.ofType('ping')).toHaveLength(2)
    ws.push({ type: 'pong', t: Date.now(), server_ts_ms: Date.now() })
    vi.advanceTimersByTime(10_000); expect(ws.ofType('ping')).toHaveLength(3)
    vi.advanceTimersByTime(20_000)                                          // nothing received for > 20 s
    expect(ws.closedWith).toBe(4000)
    vi.advanceTimersByTime(600)
    expect(FakeWS.instances.length).toBe(2)
  })

  it('estimates the server clock offset from pong', () => {
    const rt = make(); rt.connect(); last().open()
    const t = Date.now()
    vi.advanceTimersByTime(40)                                              // 40 ms round trip
    last().push({ type: 'pong', t, server_ts_ms: t + 20 + 1500 })          // server clock 1.5 s ahead
    expect(rt.clockOffsetMs).toBe(1500)
  })

  it('hidden tab: drops detections after 5 s and restores them when visible', async () => {
    let visibility = 'visible'
    const fakeDocument = new EventTarget()
    Object.defineProperty(fakeDocument, 'visibilityState', { get: () => visibility })   // live getter (Object.assign would copy the value)
    vi.stubGlobal('document', fakeDocument)
    const rt = make(); rt.connect(); last().open()
    rt.subscribe({ channel: 'detections', camera_id: 'CAM-1' }); rt.subscribe({ channel: 'events' })
    await flush()
    visibility = 'hidden'; document.dispatchEvent(new Event('visibilitychange'))
    vi.advanceTimersByTime(4_999); expect(last().ofType('unsubscribe')).toHaveLength(0)
    vi.advanceTimersByTime(1)
    expect(last().ofType('unsubscribe')[0].channels).toEqual([{ channel: 'detections', camera_id: 'CAM-1' }])   // events kept
    visibility = 'visible'; document.dispatchEvent(new Event('visibilitychange'))
    expect(last().ofType('subscribe').at(-1)?.channels).toEqual([{ channel: 'detections', camera_id: 'CAM-1' }])
    vi.unstubAllGlobals()
  })

  it('abandons a socket that never opens (proxy holding the upgrade) and retries', () => {
    const rt = make(); rt.connect()
    const hung = last()                                                    // never opens, never closes
    vi.advanceTimersByTime(3_999); expect(FakeWS.instances).toHaveLength(1)
    vi.advanceTimersByTime(1)
    expect(hung.closedWith).toBe(1000)
    expect(rt.status).toMatchObject({ state: 'reconnecting', attempt: 1, lastError: 'connect timeout' })
    vi.advanceTimersByTime(500); expect(FakeWS.instances).toHaveLength(2)
    last().open(); expect(rt.status.state).toBe('connected')
    vi.advanceTimersByTime(10_000); expect(FakeWS.instances).toHaveLength(2)   // connect timer cleared once open (heartbeat rule applies later)
  })

  it('close() stops reconnecting', () => {
    const rt = make(); rt.connect(); last().open()
    rt.close()
    vi.advanceTimersByTime(60_000)
    expect(FakeWS.instances).toHaveLength(1)
    expect(rt.status.state).toBe('idle')
  })

  it('runs open handlers after every (re)connect for gap filling', () => {
    const rt = make(); const opened = vi.fn()
    rt.onOpen(opened); rt.connect(); last().open(); last().serverClose(); vi.advanceTimersByTime(600); last().open()
    expect(opened).toHaveBeenCalledTimes(2)
  })
})
