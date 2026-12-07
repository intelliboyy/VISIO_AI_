// Evidence clip helpers (pure, unit-tested): which tracked box to draw at a playback time.
export type TrackPoint = [number, number[]]          // [seconds from clip start, [x1, y1, x2, y2] normalised]

/** Box of the nearest sample within `maxGapS` of time t (samples sorted by time); null in gaps (object not seen). */
export function boxAt(track: TrackPoint[] | undefined, t: number, maxGapS = 0.6): number[] | null {
  if (!track?.length) return null
  let lo = 0
  let hi = track.length - 1
  while (lo < hi) {                                   // first sample with time ≥ t
    const mid = (lo + hi) >> 1
    if (track[mid][0] < t) lo = mid + 1
    else hi = mid
  }
  const candidates = [track[lo], track[lo - 1]].filter(Boolean) as TrackPoint[]
  const best = candidates.reduce((a, b) => (Math.abs(b[0] - t) < Math.abs(a[0] - t) ? b : a))
  return Math.abs(best[0] - t) <= maxGapS ? best[1] : null
}

export const CLIP_STATUS_TEXT: Record<string, string> = {
  pending: 'Preparing the clip… it is ready a few seconds after the recorded window ends.',
  ready: 'Clip ready',
  failed: 'The clip could not be made.',
  unavailable: 'No clip: this camera was not being recorded.',
  expired: 'The clip was deleted by the retention policy.',
}

export const STEP_S = 0.1                             // frame step (analysis streams run at ~10 fps)
