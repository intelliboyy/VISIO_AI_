import { describe, expect, it } from 'vitest'
import { boxAt, type TrackPoint } from './evidence'

const track: TrackPoint[] = [[0.5, [0, 0, 1, 1]], [1.0, [0.1, 0, 1, 1]], [1.5, [0.2, 0, 1, 1]], [4.0, [0.5, 0, 1, 1]]]

describe('boxAt', () => {
  it('returns the nearest sample', () => {
    expect(boxAt(track, 1.1)).toEqual([0.1, 0, 1, 1])
    expect(boxAt(track, 1.3)).toEqual([0.2, 0, 1, 1])
    expect(boxAt(track, 0.0)).toEqual([0, 0, 1, 1])
  })
  it('hides the box in gaps and outside the track', () => {
    expect(boxAt(track, 2.8)).toBeNull()            // 1.3 s from any sample
    expect(boxAt(track, 9)).toBeNull()
    expect(boxAt([], 1)).toBeNull()
    expect(boxAt(undefined, 1)).toBeNull()
  })
})
