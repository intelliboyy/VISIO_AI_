// Detector runtime — `GET /api/v1/system/runtime`, `POST /api/v1/system/runtime/benchmark`.
// The backend picks the device (GPU/NPU/CPU via onnxruntime execution providers) and the largest YOLOX model that
// meets the target frame rate at startup; this is what the System page shows and re-runs.
import { API_BASE } from '@/lib/services/system'
import { apiFetch } from '@/lib/services/auth'

export interface BenchmarkRow {
  device: string; device_key: string; ep: string; model: string; map: number | null
  median_ms: number; p90_ms: number; fps: number | null; runs: number; meets_target: boolean
}

export interface RuntimeStatus {
  state: 'pending' | 'benchmarking' | 'ready' | 'error'
  progress: string
  error: string | null
  source?: 'benchmark' | 'cache' | 'disabled'
  model?: string
  map?: number | null
  device?: string
  device_key?: string
  ep?: string
  latency_ms?: number
  target_fps?: number
  budget_ms?: number
  meets_target?: boolean
  results?: BenchmarkRow[]
  fallbacks?: { device: string; device_key: string; model: string; reason: string }[]
  benchmarked_at?: string
  /** Startup self-test: every analytics algorithm loaded its models and ran once on the chosen device. */
  self_test?: { algorithm: string; name?: string; ok: boolean; models?: string[]; device?: string; ms: number; error?: string }[]
  configured_target_fps: number
  default_target_fps: number
  target_range: [number, number]
  onnxruntime: string
  providers: string[]
}

export const EP_LABEL: Record<string, string> = { tensorrt: 'TensorRT', cuda: 'CUDA', dml: 'DirectML', openvino: 'OpenVINO', coreml: 'Core ML', cpu: 'CPU' }
export const modelLabel = (model?: string) => (model ? model.replace(/^yolox_/, 'YOLOX-') : '—')

/** One-line summary for the card header / status bar. */
export function runtimeSummary(s: RuntimeStatus | undefined): { title: string; detail: string; tone: 'good' | 'warn' | 'busy' | 'bad' } {
  if (!s) return { title: 'Detector', detail: 'Backend offline', tone: 'bad' }
  if (s.state === 'benchmarking' || s.state === 'pending') return { title: 'Checking this hardware…', detail: s.progress || 'Benchmarking', tone: 'busy' }
  if (s.state === 'error') return { title: `${modelLabel(s.model ?? 'yolox_nano')} on CPU`, detail: `Benchmark failed: ${s.error ?? 'unknown error'}`, tone: 'bad' }
  const title = `${modelLabel(s.model)} on ${EP_LABEL[s.ep ?? ''] ?? s.ep ?? 'CPU'}`
  if (s.source === 'disabled') return { title, detail: 'Automatic selection is off (VMS_AUTOSELECT=off)', tone: 'warn' }
  const speed = s.latency_ms != null ? `${s.latency_ms.toFixed(0)} ms per frame` : ''
  if (s.meets_target === false) return { title, detail: `${speed} — below the ${s.target_fps} fps target; smallest model used`, tone: 'warn' }
  return { title, detail: `${speed} · meets ${s.target_fps} fps target`, tone: 'good' }
}

async function readError(r: Response, fallback: string): Promise<never> {
  const body = (await r.json().catch(() => null)) as { error?: { message?: string; details?: { fields?: Record<string, string> } } } | null
  const field = body?.error?.details?.fields && Object.values(body.error.details.fields)[0]
  throw new Error(field ? `Target ${field}` : body?.error?.message ?? `${fallback} (${r.status})`)
}

export const runtimeService = {
  async get(): Promise<RuntimeStatus> {
    const r = await apiFetch(`${API_BASE}/system/runtime`, { cache: 'no-store' })
    if (!r.ok) return readError(r, 'Runtime request failed')
    return r.json() as Promise<RuntimeStatus>
  },
  async benchmark(target_fps?: number): Promise<RuntimeStatus> {
    const r = await apiFetch(`${API_BASE}/system/runtime/benchmark`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(target_fps == null ? {} : { target_fps }) })
    if (!r.ok) return readError(r, 'Benchmark request failed')
    return r.json() as Promise<RuntimeStatus>
  },
}
