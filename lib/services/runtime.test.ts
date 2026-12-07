import { describe, expect, it } from 'vitest'
import { modelLabel, runtimeSummary, type RuntimeStatus } from './runtime'

const base: RuntimeStatus = { state: 'ready', progress: '', error: null, configured_target_fps: 10, default_target_fps: 10, target_range: [0.5, 240], onnxruntime: '1.22.1', providers: ['CPUExecutionProvider'] }

describe('runtimeSummary', () => {
  it('reports the chosen model, provider and whether the target is met', () => {
    expect(runtimeSummary({ ...base, source: 'benchmark', model: 'yolox_m', ep: 'dml', latency_ms: 21.4, target_fps: 20, meets_target: true }))
      .toEqual({ title: 'YOLOX-m on DirectML', detail: '21 ms per frame · meets 20 fps target', tone: 'good' })
    const slow = runtimeSummary({ ...base, source: 'cache', model: 'yolox_nano', ep: 'cpu', latency_ms: 160, target_fps: 10, meets_target: false })
    expect(slow.tone).toBe('warn')
    expect(slow.detail).toContain('below the 10 fps target')
  })
  it('shows progress while benchmarking, errors, offline and disabled', () => {
    expect(runtimeSummary({ ...base, state: 'benchmarking', progress: 'Testing yolox_s on DirectML · RTX' })).toMatchObject({ tone: 'busy', detail: 'Testing yolox_s on DirectML · RTX' })
    expect(runtimeSummary({ ...base, state: 'error', error: 'no device' })).toMatchObject({ tone: 'bad', title: 'YOLOX-nano on CPU' })
    expect(runtimeSummary(undefined).detail).toBe('Backend offline')
    expect(runtimeSummary({ ...base, source: 'disabled', model: 'yolox_nano', ep: 'cpu' }).tone).toBe('warn')
  })
  it('labels models', () => {
    expect(modelLabel('yolox_tiny')).toBe('YOLOX-tiny')
    expect(modelLabel(undefined)).toBe('—')
  })
})
