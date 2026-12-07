// Event summaries for the PPE & shop-floor safety plugin (`ppe_safety`): ppe_missing, phone_in_hand, talking, sleeping.
// Pure (title + detail lines) so the event card, the evidence dialog and tests share one wording. Plugin data is in `payload`.
import { mmss } from './status'

export const PPE_ITEM_NAMES: Record<string, string> = {
  helmet: 'helmet', vest: 'safety vest', gloves: 'gloves', shoes: 'safety shoes', goggles: 'goggles', mask: 'mask',
}
export const PPE_EVENT_TYPES = ['ppe_missing', 'phone_in_hand', 'talking', 'sleeping'] as const

interface PpeEventLike { type: string; track_id?: number | null; dwell_s?: number | null; payload?: object | null }

const itemList = (v: unknown): string[] => (Array.isArray(v) ? v.map((i) => PPE_ITEM_NAMES[String(i)] ?? String(i)) : [])
const person = (e: PpeEventLike) => (e.track_id !== null && e.track_id !== undefined ? ` · person #${e.track_id}` : '')
const status = (p: Record<string, unknown>) => (p.ongoing === false ? `ended${p.duration_s !== undefined ? ` · lasted ${mmss(Number(p.duration_s))}` : ''}` : 'ongoing')

/** Title and detail lines of a PPE-plugin event; null for other event types. */
export function ppeEventSummary(event: PpeEventLike): { title: string; lines: string[] } | null {
  const p = (event.payload ?? {}) as Record<string, unknown>
  const lines: string[] = []
  switch (event.type) {
    case 'ppe_missing': {
      const missing = itemList(p.missing_items)
      const present = itemList(p.present_items)
      const unknown = itemList(p.unknown_items)
      lines.push(`missing in ${p.violation_checks ?? '?'} of ${p.checks ?? '?'} checks`)
      if (present.length) lines.push(`wearing: ${present.join(', ')}`)
      if (unknown.length) lines.push(`not visible: ${unknown.join(', ')}`)
      lines.push(status(p))
      return { title: `No ${missing.join(' / ') || 'protective equipment'}${person(event)}`, lines }
    }
    case 'phone_in_hand': {
      lines.push(`phone seen in ${p.positive_checks ?? '?'} of ${p.checks ?? '?'} checks · confidence ${Number(p.phone_confidence ?? 0).toFixed(2)}`)
      lines.push(status(p))
      return { title: `Phone in hand${person(event)}`, lines }
    }
    case 'talking': {
      lines.push(`with person #${p.with_track_id ?? '?'} · distance ${Number(p.distance ?? 0).toFixed(2)} person heights`)
      lines.push(`standing together${p.duration_s !== undefined ? ` for ${mmss(Number(p.duration_s))}` : ''} · low confidence, for review`)
      if (p.ongoing === false) lines.push('ended')
      return { title: `Standing and talking${person(event)}`, lines }
    }
    case 'sleeping': {
      const lying = p.posture === 'lying'
      lines.push(`${lying ? 'lying down' : 'motionless'}${p.still_s !== undefined ? ` for ${mmss(Number(p.still_s))}` : ''} · for review, not proof of sleeping`)
      lines.push(status(p))
      return { title: `${lying ? 'Lying down' : 'Motionless'} (possible sleeping)${person(event)}`, lines }
    }
    default:
      return null
  }
}
