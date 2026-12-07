// Algorithm settings, driven by each algorithm's config_schema (spec §G) — pure functions, unit-tested.
//
// * fieldsFromSchema(): the annotated scalar fields (title / x-essential / x-unit / x-order / x-labels / x-presets /
//   x-widget) in display order. Un-annotated keys are internals and never shown.
// * Per-camera settings: ONE shared config for all selected cameras + per-camera overrides that store only what differs
//   ("same for all cameras until changed"). Overrides are flat {path: value} maps; equal-to-shared values are dropped.
// * Geometry (optional, drawn per camera) is merged last, by algorithm.

export type FieldKind = 'number' | 'integer' | 'boolean' | 'enum' | 'presets' | 'schedule' | 'time'

export interface FieldSpec {
  path: string
  title: string
  help?: string
  kind: FieldKind
  unit?: string
  min?: number
  max?: number
  essential: boolean
  order: number
  options?: { value: unknown; label: string }[]
}

type Json = Record<string, unknown>
type SchemaNode = Json & { properties?: Record<string, SchemaNode> }

export function fieldsFromSchema(schema: SchemaNode | undefined, prefix = ''): FieldSpec[] {
  const out: FieldSpec[] = []
  for (const [key, node] of Object.entries(schema?.properties ?? {})) {
    const path = `${prefix}${key}`
    const widget = node['x-widget'] as string | undefined
    if (typeof node.title === 'string') {
      const labels = (node['x-labels'] ?? {}) as Record<string, string>
      const presets = node['x-presets'] as { label: string; value: unknown }[] | undefined
      let kind: FieldKind
      let options: FieldSpec['options']
      if (widget === 'schedule') kind = 'schedule'
      else if (widget === 'time') kind = 'time'
      else if (Array.isArray(node.enum)) { kind = 'enum'; options = (node.enum as unknown[]).map((v) => ({ value: v, label: labels[String(v)] ?? String(v) })) }
      else if (presets) { kind = 'presets'; options = presets.map((p) => ({ value: p.value, label: p.label })) }
      else if (node.type === 'boolean') kind = 'boolean'
      else if (node.type === 'integer') kind = 'integer'
      else kind = 'number'
      const min = typeof node.minimum === 'number' ? node.minimum : typeof node.exclusiveMinimum === 'number' ? node.exclusiveMinimum : undefined
      out.push({
        path, title: node.title, help: typeof node.description === 'string' ? node.description : undefined, kind,
        unit: node['x-unit'] as string | undefined, min, max: typeof node.maximum === 'number' ? node.maximum : undefined,
        essential: node['x-essential'] === true, order: typeof node['x-order'] === 'number' ? node['x-order'] : 50, options,
      })
    }
    if (node.type === 'object' && !widget && node.properties) out.push(...fieldsFromSchema(node, `${path}.`))
  }
  return out.sort((a, b) => a.order - b.order || a.path.localeCompare(b.path))
}

export function getPath(obj: unknown, path: string): unknown {
  return path.split('.').reduce<unknown>((node, part) => (node && typeof node === 'object' ? (node as Json)[part] : undefined), obj)
}

/** Immutable set: returns a new object with `path` set (intermediate objects copied). */
export function setPath<T extends Json>(obj: T, path: string, value: unknown): T {
  const [head, ...rest] = path.split('.')
  const child = rest.length ? setPath(((obj?.[head] as Json) ?? {}), rest.join('.'), value) : value
  return { ...obj, [head]: child } as T
}

export const valuesEqual = (a: unknown, b: unknown): boolean => JSON.stringify(a) === JSON.stringify(b)

export type Override = Record<string, unknown>     // path → value

export function applyOverride<T extends Json>(shared: T, override: Override | undefined): T {
  return Object.entries(override ?? {}).reduce<T>((cfg, [path, v]) => (path.startsWith('__') ? cfg : setPath(cfg, path, v)), shared)
}

/** A camera changes `path` to `value`: store it only if it differs from the shared setting. */
export function setCameraValue(shared: Json, override: Override | undefined, path: string, value: unknown, sharedValue?: unknown): Override {
  const next = { ...(override ?? {}) }
  const base = path.startsWith('__') ? sharedValue : getPath(shared, path)
  if (valuesEqual(base, value)) delete next[path]
  else next[path] = value
  return next
}

// ------------------------------------------------------------------ working-hours widget
export interface ScheduleForm { always: boolean; weekdaysOnly: boolean; from: string; to: string }
export interface Schedule { always: boolean; windows: { days: number[]; from: string; to: string }[] }
const WEEKDAYS = [1, 2, 3, 4, 5]
const EVERY_DAY = [0, 1, 2, 3, 4, 5, 6]

export function scheduleToForm(s: Schedule | undefined): ScheduleForm {
  const w = s?.windows?.[0]
  return {
    always: s?.always ?? true,
    weekdaysOnly: w ? valuesEqual([...w.days].sort(), WEEKDAYS) : true,
    from: w?.from ?? '09:00', to: w?.to ?? '18:00',
  }
}

export function formToSchedule(f: ScheduleForm): Schedule {
  return f.always ? { always: true, windows: [] } : { always: false, windows: [{ days: f.weekdaysOnly ? WEEKDAYS : EVERY_DAY, from: f.from, to: f.to }] }
}

// ------------------------------------------------------------------ geometry drawn per camera (optional)
export interface DrawnGeometry { points: { x: number; y: number }[]; inDirection?: 'left_to_right' | 'right_to_left' }

export interface GeometrySpec {
  shape: 'polygon' | 'line'
  emptyLabel: string            // chip text when nothing is drawn (the algorithm still works)
  setLabel: string
  title: string
  hint: string
  apply: (cfg: Json, g: DrawnGeometry) => Json
}

const poly = (g: DrawnGeometry) => g.points.map((p) => [p.x, p.y])

export const GEOMETRY: Record<string, GeometrySpec> = {
  restricted_zone_intrusion: {
    shape: 'polygon', emptyLabel: 'Whole frame', setLabel: 'Area drawn', title: 'Restricted area',
    hint: 'Click to add corners, double-click to finish. Leave it empty to watch the whole frame.',
    apply: (cfg, g) => ({ ...cfg, zones: [{ zone_id: 'ZONE-1', name: 'Restricted area', polygon: poly(g) }] }),
  },
  line_counting: {
    shape: 'line', emptyLabel: 'Middle line', setLabel: 'Line drawn', title: 'Counting line',
    hint: 'Click two points across the path people or vehicles take. Leave it empty to use a line across the middle.',
    apply: (cfg, g) => ({ ...cfg, lines: [{ line_id: 'L1', name: 'Counting line', p1: [g.points[0].x, g.points[0].y], p2: [g.points[1].x, g.points[1].y], in_direction: g.inDirection ?? 'left_to_right' }] }),
  },
  vacant_seats: {
    shape: 'polygon', emptyLabel: 'Whole frame', setLabel: 'Office area drawn', title: 'Office area',
    hint: 'Optional: draw the desk area to watch. Seats inside it are learned automatically from where people sit.',
    apply: (cfg, g) => ({ ...cfg, area: poly(g) }),
  },
  forklift_proximity: {
    shape: 'polygon', emptyLabel: 'No walkway', setLabel: 'Walkway drawn', title: 'Pedestrian walkway',
    hint: 'Optional: a person inside this walkway raises the alert severity one step.',
    apply: (cfg, g) => ({ ...cfg, risk_zones: [{ zone_id: 'WALK-1', type: 'pedestrian_walkway', polygon: poly(g) }] }),
  },
  animals: {
    shape: 'polygon', emptyLabel: 'Whole frame', setLabel: 'Area drawn', title: 'Watched area',
    hint: 'Optional: only animals inside this area are reported.',
    apply: (cfg, g) => ({ ...cfg, zones: [poly(g)] }),
  },
  phone_usage: {
    shape: 'polygon', emptyLabel: 'Whole frame', setLabel: 'No-phone area drawn', title: 'No-phone area',
    hint: 'Optional: only people standing in this area are checked for phone use.',
    apply: (cfg, g) => ({ ...cfg, roi: [{ zone_id: 'NOPHONE-1', polygon: poly(g) }] }),
  },
  inactivity: {
    shape: 'polygon', emptyLabel: 'Whole frame', setLabel: 'Post area drawn', title: 'Post area',
    hint: 'Optional: the guard post / workstation. Also alerts when nobody is at the post for the threshold time.',
    apply: (cfg, g) => ({ ...cfg, post_areas: [{ zone_id: 'POST-1', name: 'Post', polygon: poly(g), expect_presence: true }] }),
  },
  ppe_safety: {
    shape: 'polygon', emptyLabel: 'Whole frame', setLabel: 'PPE area drawn', title: 'PPE area',
    hint: 'Optional: only people standing in this area need the protective equipment. Leave it empty to check the whole frame.',
    apply: (cfg, g) => ({ ...cfg, zones: [{ zone_id: 'PPE-1', name: 'PPE area', polygon: poly(g), required_items: cfg.required_items }] }),
  },
  fire_smoke: {
    shape: 'polygon', emptyLabel: 'No exclusion', setLabel: 'Exclusion drawn', title: 'Ignore area',
    hint: 'Optional: draw over welding spots, chimneys or glare sources to ignore them.',
    apply: (cfg, g) => ({ ...cfg, exclusion_masks: [poly(g)] }),
  },
}

/** The full config for one camera: shared settings ← camera overrides ← drawn geometry. */
export function cameraConfig(algorithmId: string, shared: Json, override: Override | undefined, geometry: DrawnGeometry | undefined): Json {
  const cfg = applyOverride(shared, override)
  const spec = GEOMETRY[algorithmId]
  const enough = geometry && (spec?.shape === 'line' ? geometry.points.length === 2 : geometry.points.length >= 3)
  return spec && enough ? spec.apply(cfg, geometry!) : cfg
}

/** Validation errors from /analytics/validate (path "config.a.b") → field path "a.b". */
export const fieldPath = (errorPath: string): string => errorPath.replace(/^config\./, '')
