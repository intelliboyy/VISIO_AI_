'use client'

// Settings form generated from the chosen algorithm's config_schema (lib/analytics/settingsForm.ts): essential fields
// first, the rest under "Advanced". When editing ONE camera, fields that differ from the shared settings are marked and
// can be reset individually.
import { useState } from 'react'
import { ChevronDown, RotateCcw } from 'lucide-react'
import { formToSchedule, getPath, scheduleToForm, valuesEqual, type FieldSpec, type Schedule } from '@/lib/analytics/settingsForm'

interface Props {
  fields: FieldSpec[]
  value: Record<string, unknown>
  /** Shared settings when editing one camera: changed fields are marked and resettable. */
  baseline?: Record<string, unknown>
  onChange: (path: string, value: unknown) => void
  errors: Record<string, string>
  advancedExtra?: React.ReactNode
}

function NumberInput({ f, value, onChange }: { f: FieldSpec; value: unknown; onChange: (v: unknown) => void }) {
  const [text, setText] = useState<string | null>(null)              // keep partial input ("0.") while typing
  const step = f.kind === 'integer' ? 1 : f.max !== undefined && f.max <= 1 ? 0.05 : 'any'
  return <span className="qs-input">
    <input type="number" step={step} min={f.min} max={f.max} value={text ?? String(value ?? '')}
      onChange={(e) => {
        setText(e.target.value)
        const n = Number(e.target.value)
        if (e.target.value !== '' && Number.isFinite(n)) onChange(f.kind === 'integer' ? Math.round(n) : n)
      }}
      onBlur={() => setText(null)} aria-label={f.title} />
    {f.unit && <em>{f.unit}</em>}
  </span>
}

function ScheduleInput({ value, onChange }: { value: unknown; onChange: (v: unknown) => void }) {
  const form = scheduleToForm(value as Schedule | undefined)
  const set = (patch: Partial<typeof form>) => onChange(formToSchedule({ ...form, ...patch }))
  return <span className="qs-schedule">
    <span className="qs-seg">
      <button type="button" className={form.always ? 'is-active' : ''} onClick={() => set({ always: true })}>Always</button>
      <button type="button" className={!form.always ? 'is-active' : ''} onClick={() => set({ always: false })}>Working hours</button>
    </span>
    {!form.always && <span className="qs-schedule-row">
      <select value={form.weekdaysOnly ? 'wd' : 'all'} onChange={(e) => set({ weekdaysOnly: e.target.value === 'wd' })} aria-label="Days">
        <option value="wd">Mon–Fri</option><option value="all">Every day</option>
      </select>
      <input type="time" value={form.from} onChange={(e) => set({ from: e.target.value })} aria-label="From" />
      <span>–</span>
      <input type="time" value={form.to} onChange={(e) => set({ to: e.target.value })} aria-label="To" />
    </span>}
  </span>
}

function Field({ f, value, changed, onChange, onReset, error }: {
  f: FieldSpec; value: unknown; changed: boolean; onChange: (v: unknown) => void; onReset?: () => void; error?: string
}) {
  let control: React.ReactNode
  if (f.kind === 'boolean') {
    return <div className={`qs-field-wrap${changed ? ' is-changed' : ''}`}>
      <label className="qs-toggle" title={f.help}><input type="checkbox" checked={value === true} onChange={(e) => onChange(e.target.checked)} />{f.title}
        {onReset && changed && <button type="button" className="qs-reset" onClick={onReset} title="Use the shared setting"><RotateCcw /></button>}</label>
      {error && <small className="qs-error">{error}</small>}
    </div>
  }
  if (f.kind === 'enum' || f.kind === 'presets') {
    const opts = f.options ?? []
    const active = opts.findIndex((o) => valuesEqual(o.value, value))
    control = opts.length <= 3
      ? <span className="qs-seg">{opts.map((o, i) => <button type="button" key={o.label} className={i === active ? 'is-active' : ''} onClick={() => onChange(o.value)}>{o.label}</button>)}</span>
      : <select value={active} onChange={(e) => onChange(opts[Number(e.target.value)].value)} aria-label={f.title}>
          {active < 0 && <option value={-1}>Custom</option>}
          {opts.map((o, i) => <option key={o.label} value={i}>{o.label}</option>)}
        </select>
  } else if (f.kind === 'schedule') {
    control = <ScheduleInput value={value} onChange={onChange} />
  } else if (f.kind === 'time') {
    control = <span className="qs-input"><input type="time" value={typeof value === 'string' ? value : ''} onChange={(e) => onChange(e.target.value || null)} aria-label={f.title} /></span>
  } else {
    control = <NumberInput f={f} value={value} onChange={onChange} />
  }
  return <div className={`qs-field-wrap${changed ? ' is-changed' : ''}`}>
    <label className={`qs-field${f.kind === 'schedule' ? ' qs-field-block' : ''}`} title={f.help}>
      <span>{f.title}{onReset && changed && <button type="button" className="qs-reset" onClick={onReset} title="Use the shared setting"><RotateCcw /></button>}</span>
      {control}
    </label>
    {f.help && f.essential && <small className="qs-help">{f.help}</small>}
    {error && <small className="qs-error">{error}</small>}
  </div>
}

export function SettingsForm({ fields, value, baseline, onChange, errors, advancedExtra }: Props) {
  const [advanced, setAdvanced] = useState(false)
  const render = (f: FieldSpec) => {
    const v = getPath(value, f.path)
    const changed = baseline !== undefined && !valuesEqual(v, getPath(baseline, f.path))
    return <Field key={f.path} f={f} value={v} changed={changed} error={errors[f.path]} onChange={(nv) => onChange(f.path, nv)}
      onReset={baseline ? () => onChange(f.path, getPath(baseline, f.path)) : undefined} />
  }
  const essential = fields.filter((f) => f.essential)
  const rest = fields.filter((f) => !f.essential)
  const hiddenErrors = rest.some((f) => errors[f.path])
  return <div className="qs-settings">
    {essential.map(render)}
    <button type="button" className="qs-advanced-toggle" onClick={() => setAdvanced((v) => !v)} aria-expanded={advanced || hiddenErrors}>
      <ChevronDown className={advanced || hiddenErrors ? 'is-open' : ''} />Advanced ({rest.length + (advancedExtra ? 1 : 0)})
    </button>
    {(advanced || hiddenErrors) && <div className="qs-advanced">{rest.map(render)}{advancedExtra}</div>}
  </div>
}
