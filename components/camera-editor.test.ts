import { describe, expect, it } from 'vitest'
import { ago, rtspSourceInput, suggestCameraId } from './camera-editor'

describe('rtspSourceInput', () => {
  const masked = 'rtsp://admin:****@192.168.1.20:554'
  const fields = { sourceUri: `${masked}/Streaming/Channels/201`, substream: `${masked}/Streaming/Channels/202`, username: '', password: '', secure: false, acceptSelfSigned: false }
  it('keeps the recent id when a recalled link is edited, so the server can restore the stored password', () => {
    expect(rtspSourceInput({ ...fields, recentId: 'abc' })).toEqual({
      source_type: 'rtsp', recent_id: 'abc', source_uri: `${masked}/Streaming/Channels/201`, sub_uri: `${masked}/Streaming/Channels/202`,
    })
  })
  it('sends a typed login and no recent id for a fresh link', () => {
    expect(rtspSourceInput({ ...fields, sourceUri: ' 10.0.0.5/live ', substream: '', username: 'u', password: 'p' })).toEqual({
      source_type: 'rtsp', source_uri: '10.0.0.5/live', sub_uri: null, username: 'u', password: 'p',
    })
  })
  it('asks about self-signed certificates only for rtsps links', () => {
    expect(rtspSourceInput({ ...fields, sourceUri: 'rtsps://cam/x', acceptSelfSigned: true }).accept_self_signed).toBe(true)
    expect(rtspSourceInput({ ...fields, acceptSelfSigned: true }).accept_self_signed).toBeUndefined()
  })
})

describe('ago', () => {
  const now = Date.parse('2026-11-22T12:00:00Z')
  it('formats minutes, hours and days', () => {
    expect(ago('2026-11-22T11:59:40Z', now)).toBe('just now')
    expect(ago('2026-11-22T11:30:00Z', now)).toBe('30 min ago')
    expect(ago('2026-11-22T07:00:00Z', now)).toBe('5 h ago')
    expect(ago('2026-11-20T12:00:00Z', now)).toBe('2 days ago')
  })
  it('never shows a negative time for a clock slightly ahead', () => {
    expect(ago('2026-11-22T12:05:00Z', now)).toBe('just now')
  })
})

describe('suggestCameraId', () => {
  it('takes the first free CAM-nnn', () => {
    expect(suggestCameraId([{ id: 'CAM-001' }, { id: 'cam-002' }] as never)).toBe('CAM-003')
  })
})
