// Live one-line status per camera, from each algorithm's summary() (session table, status boards).

export const mmss = (s: number) => `${Math.floor(s / 60)}:${String(Math.floor(s % 60)).padStart(2, '0')}`

/** One-line live status of a camera, from the algorithm's summary(). */
export function statusText(algorithmId: string, summary: Record<string, unknown> | null | undefined): string | null {
  if (!summary) return null
  const n = (k: string) => Number(summary[k] ?? 0)
  switch (algorithmId) {
    case 'line_counting': return `IN ${n('in')} · OUT ${n('out')}`
    case 'vacant_seats': {
      if (!n('seats') && !n('learning')) return 'learning seats…'
      const parts = [`${n('occupied')} working`, `${n('away')} away`]
      if (n('away')) parts[1] += ` (longest ${mmss(n('longest_away_s'))})`
      if (n('away_over_limit')) parts.push(`${n('away_over_limit')} over limit`)
      if (n('learning')) parts.push(`learning ${n('learning')}`)
      return parts.join(' · ')
    }
    case 'forklift_proximity': {
      const lv = (summary.levels ?? {}) as Record<string, number>
      return lv.danger ? `${lv.danger} DANGER` : lv.warning ? `${lv.warning} warning` : 'clear'
    }
    case 'fire_smoke': return n('fire') || n('smoke') ? `fire ${n('fire')} · smoke ${n('smoke')}` : 'clear'
    case 'phone_usage': return n('phone_in_use') ? `${n('phone_in_use')} using a phone` : 'no phone use'
    case 'inactivity': {
      const parts = [`${n('people')} watched`]
      if (n('inactive')) parts.push(`${n('inactive')} motionless`)
      if (n('lying')) parts.push(`${n('lying')} lying`)
      if (n('unattended')) parts.push('post unattended')
      return parts.join(' · ')
    }
    case 'ppe_safety': {
      if (!n('people')) return 'no people'
      const by = Object.entries((summary.by_item ?? {}) as Record<string, number>).filter(([, c]) => c > 0).map(([i, c]) => `${i} ${c}`)
      return n('violations') ? `${n('people')} people · ${n('violations')} missing PPE (${by.join(', ')})` : `${n('people')} people · all compliant`
    }
    default: return null
  }
}

