// The camera list is refreshed every 5 s. Reusing the previous object for a camera that did not change (and the
// previous array when none did) lets memoised tiles and derived lists skip rendering entirely.
import type { Camera } from '@/lib/mock/cameras'

/** `last_seen` moves on every poll while a camera is online; it only counts as a change after this long. */
export const LAST_SEEN_STEP_MS = 30_000

function same(a: Camera, b: Camera): boolean {
  if (a === b) return true
  const seenA = a.last_seen ? Date.parse(a.last_seen) : null
  const seenB = b.last_seen ? Date.parse(b.last_seen) : null
  if ((seenA === null) !== (seenB === null)) return false
  if (seenA !== null && seenB !== null && Math.abs(seenB - seenA) >= LAST_SEEN_STEP_MS) return false
  return JSON.stringify({ ...a, last_seen: null }) === JSON.stringify({ ...b, last_seen: null })
}

export function reuseUnchanged(previous: Camera[], next: Camera[]): Camera[] {
  const byId = new Map(previous.map((camera) => [camera.id, camera]))
  const merged = next.map((camera) => {
    const old = byId.get(camera.id)
    return old && same(old, camera) ? old : camera
  })
  return merged.length === previous.length && merged.every((camera, index) => camera === previous[index]) ? previous : merged
}
