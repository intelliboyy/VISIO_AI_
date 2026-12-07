'use client'

// Detector card (System page): which device + model the backend chose at startup, the benchmark behind it, and a
// re-run with a different target frame rate.
import { useCan } from '@/lib/services/auth'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useState } from 'react'
import { EP_LABEL, modelLabel, runtimeService, runtimeSummary } from '@/lib/services/runtime'

export function DetectorRuntimeCard() {
  const canRerun = useCan('admin')
  const qc = useQueryClient()
  const { data, error } = useQuery({
    queryKey: ['runtime'],
    queryFn: runtimeService.get,
    refetchInterval: (q) => (q.state.data?.state === 'benchmarking' || q.state.data?.state === 'pending' ? 1000 : 15000),
  })
  const [target, setTarget] = useState<string>('')
  const rerun = useMutation({
    mutationFn: (fps?: number) => runtimeService.benchmark(fps),
    onSuccess: (s) => { qc.setQueryData(['runtime'], s); setTarget('') },
  })
  const summary = runtimeSummary(error ? undefined : data)
  const busy = data?.state === 'benchmarking' || data?.state === 'pending' || rerun.isPending
  const [lo, hi] = data?.target_range ?? [0.5, 240]
  const submit = () => {
    const fps = target.trim() === '' ? undefined : Number(target)
    if (fps !== undefined && !(fps >= lo && fps <= hi)) { rerun.reset(); return }
    rerun.mutate(fps)
  }
  const targetInvalid = target.trim() !== '' && !(Number(target) >= lo && Number(target) <= hi)
  return <section className="ops-panel detector-panel">
    <div className="ops-panel-heading"><div><h2>Detector</h2><p>Chosen automatically at startup: the fastest GPU/NPU that computes correctly, and the largest model that keeps up with the target frame rate</p></div>
      <span className={`ops-badge detector-tone-${summary.tone}`}>{summary.tone === 'busy' ? 'Benchmarking' : summary.tone === 'good' ? 'Meets target' : summary.tone === 'warn' ? 'Check' : 'Problem'}</span></div>
    <div className="detector-summary">
      <div><b>{summary.title}</b><small>{summary.detail}</small>{data?.device && data.state === 'ready' && <small>Device: {data.device}{data.map ? ` · COCO mAP ${data.map}` : ''}{data.source === 'cache' ? ' · from the last benchmark (same hardware)' : ''}</small>}</div>
      {canRerun && <form className="detector-rerun" onSubmit={(e) => { e.preventDefault(); submit() }}>
        <label>Target <input inputMode="decimal" aria-label="Target frames per second, all cameras together" placeholder={String(data?.configured_target_fps ?? 10)} value={target} onChange={(e) => setTarget(e.target.value)} aria-invalid={targetInvalid} /> fps total</label>
        <button type="submit" className="ops-secondary-button" disabled={busy || targetInvalid}>{busy ? 'Benchmarking…' : 'Re-run benchmark'}</button>
      </form>}
    </div>
    {targetInvalid && <p className="detector-error">Target must be between {lo} and {hi} fps.</p>}
    {rerun.error && <p className="detector-error">{(rerun.error as Error).message}</p>}
    {data?.results && data.results.length > 0 && <div className="ops-table-wrap"><table className="ops-table">
      <thead><tr><th>Device</th><th>Model</th><th>COCO mAP</th><th>Median</th><th>p90</th><th>Frames/s</th><th>Target</th></tr></thead>
      <tbody>{data.results.map((r) => {
        const chosen = r.model === data.model && r.device_key === data.device_key
        return <tr key={`${r.device_key}-${r.model}`} aria-selected={chosen}>
          <td>{EP_LABEL[r.ep] ?? r.ep} · {r.device.replace(/^[^·]+·\s*/, '')}</td>
          <td><b>{modelLabel(r.model)}</b>{chosen && <small className="gpu-source"> in use</small>}</td>
          <td>{r.map ?? '—'}</td><td>{r.median_ms} ms</td><td>{r.p90_ms} ms</td><td>{r.fps ?? '—'}</td>
          <td>{r.meets_target ? <span className="ops-result ops-result-success"><i />meets</span> : <span className="ops-result"><i />too slow</span>}</td>
        </tr>
      })}</tbody>
    </table></div>}
    {data?.self_test && data.self_test.length > 0 && <div className="detector-selftest">
      <b>Analytics self-test: {data.self_test.filter((t) => t.ok).length} of {data.self_test.length} algorithms loaded their models</b>
      <ul>{data.self_test.map((t) => <li key={t.algorithm} className={t.ok ? 'is-ok' : 'is-bad'} title={t.error ?? `${t.ms} ms`}>
        <i />{t.name ?? t.algorithm}<small>{t.ok ? (t.models?.length ? t.models.map(modelLabel).join(' + ') : 'ready') : t.error}</small></li>)}</ul>
    </div>}
    {data?.fallbacks && data.fallbacks.length > 0 && <ul className="detector-fallbacks">{data.fallbacks.map((f) => <li key={`${f.device_key}-${f.model}`}><b>{f.device}</b> not used: {f.reason}</li>)}</ul>}
    {data && <p className="detector-foot">onnxruntime {data.onnxruntime} · providers: {data.providers.map((p) => p.replace('ExecutionProvider', '')).join(', ')}</p>}
  </section>
}
