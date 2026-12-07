// Polygon checks for the zone editors. Points are normalised to the video frame (0–1).
export type NormalizedPoint = { x: number; y: number }

export function hasSelfIntersection(points: NormalizedPoint[]): boolean {
  const cross = (a: NormalizedPoint, b: NormalizedPoint, c: NormalizedPoint) => (b.x - a.x) * (c.y - a.y) - (b.y - a.y) * (c.x - a.x)
  const onSegment = (a: NormalizedPoint, b: NormalizedPoint, point: NormalizedPoint) => Math.min(a.x, b.x) - 1e-9 <= point.x && point.x <= Math.max(a.x, b.x) + 1e-9 && Math.min(a.y, b.y) - 1e-9 <= point.y && point.y <= Math.max(a.y, b.y) + 1e-9
  const segmentsIntersect = (a: NormalizedPoint, b: NormalizedPoint, c: NormalizedPoint, d: NormalizedPoint) => {
    const first = cross(a, b, c)
    const second = cross(a, b, d)
    const third = cross(c, d, a)
    const fourth = cross(c, d, b)
    if (first * second < 0 && third * fourth < 0) return true
    return (Math.abs(first) < 1e-9 && onSegment(a, b, c)) || (Math.abs(second) < 1e-9 && onSegment(a, b, d)) || (Math.abs(third) < 1e-9 && onSegment(c, d, a)) || (Math.abs(fourth) < 1e-9 && onSegment(c, d, b))
  }
  for (let first = 0; first < points.length; first += 1) {
    const firstNext = (first + 1) % points.length
    for (let second = first + 1; second < points.length; second += 1) {
      const secondNext = (second + 1) % points.length
      if (first === second || firstNext === second || secondNext === first) continue
      if (segmentsIntersect(points[first], points[firstNext], points[second], points[secondNext])) return true
    }
  }
  return false
}
