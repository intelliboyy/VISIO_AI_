import { describe, expect, it } from 'vitest'
import { inDescription, inNormal } from './countingLine'

describe('counting line direction (matches the backend sign convention)', () => {
  it('middle line p1 (0,.5) → p2 (1,.5): left_to_right means moving down', () => {
    expect(inDescription({ x: 0, y: 0.5 }, { x: 1, y: 0.5 }, 'left_to_right')).toBe('moving down')
    expect(inDescription({ x: 0, y: 0.5 }, { x: 1, y: 0.5 }, 'right_to_left')).toBe('moving up')
  })
  it('vertical line drawn top → bottom: left_to_right means moving left (vtest walkway line)', () => {
    expect(inDescription({ x: 0.45, y: 0.27 }, { x: 0.45, y: 0.8 }, 'left_to_right')).toBe('moving left')
  })
  it('normal agrees with the backend cross-product sign', () => {
    const p1 = { x: 0.2, y: 0.3 }, p2 = { x: 0.7, y: 0.6 }
    const n = inNormal(p1, p2, 'left_to_right')
    const q = { x: 0.45 + n.x * 0.1, y: 0.45 + n.y * 0.1 }        // a point on the IN side of the segment midpoint
    const cross = (p2.x - p1.x) * (q.y - p1.y) - (p2.y - p1.y) * (q.x - p1.x)
    expect(cross).toBeGreaterThan(0)
  })
})
