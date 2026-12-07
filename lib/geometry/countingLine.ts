// Counting-line direction helpers — must match backend/app/analytics/algorithms_counting.py:
// y points DOWN; the RIGHT-hand side of p1→p2 is where cross(p2 − p1, p − p1) > 0, i.e. along the normal (−dy, dx).
// in_direction 'left_to_right' ⇒ moving towards that right-hand side is IN.
export type LineDirection = 'left_to_right' | 'right_to_left'
export interface Pt { x: number; y: number }

/** Unit vector pointing to the IN side (in the same normalised units as the points). */
export function inNormal(p1: Pt, p2: Pt, dir: LineDirection): Pt {
  const dx = p2.x - p1.x
  const dy = p2.y - p1.y
  const len = Math.hypot(dx, dy) || 1
  const s = dir === 'left_to_right' ? 1 : -1
  return { x: (-dy / len) * s, y: (dx / len) * s }
}

/** "moving down" / "moving up" / "moving left" / "moving right" — how an object travels when it is counted IN. */
export function inDescription(p1: Pt, p2: Pt, dir: LineDirection): string {
  const n = inNormal(p1, p2, dir)
  return Math.abs(n.x) > Math.abs(n.y) ? (n.x > 0 ? 'moving right' : 'moving left') : (n.y > 0 ? 'moving down' : 'moving up')
}
