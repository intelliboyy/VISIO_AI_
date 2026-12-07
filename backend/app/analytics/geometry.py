"""Zone geometry in normalised frame coordinates [0..1] (contract: never pixels).

Conventions
* polygon = list of (x, y) vertices, implicitly closed, any orientation, may be concave.
* A point exactly ON an edge or vertex is OUTSIDE (spec A_boundary: walking along the edge → no event).
* Areas are computed in normalised units; ratios (overlap %) are invariant to the frame's aspect ratio.
"""
from __future__ import annotations

from typing import Iterable, Sequence

Point = tuple[float, float]
Polygon = Sequence[Point]
BBox = Sequence[float]  # x1, y1, x2, y2

EPS = 1e-12


def _cross(o: Point, a: Point, b: Point) -> float:
    return (a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0])


def on_segment(p: Point, a: Point, b: Point, eps: float = 1e-9) -> bool:
    if abs(_cross(a, b, p)) > eps * max(1.0, abs(b[0] - a[0]) + abs(b[1] - a[1])):
        return False
    return min(a[0], b[0]) - eps <= p[0] <= max(a[0], b[0]) + eps and min(a[1], b[1]) - eps <= p[1] <= max(a[1], b[1]) + eps


def point_in_polygon(p: Point, poly: Polygon) -> bool:
    """Strict interior test (even-odd ray casting); boundary points return False."""
    n = len(poly)
    if n < 3:
        return False
    x, y = p
    xs = [v[0] for v in poly]
    ys = [v[1] for v in poly]
    if x <= min(xs) or x >= max(xs) or y <= min(ys) or y >= max(ys):
        return False          # outside (or on) the bounding box ⇒ outside or on the boundary: exact, cheap exit
    for i in range(n):
        if on_segment(p, poly[i], poly[(i + 1) % n]):
            return False
    x, y = p
    inside = False
    j = n - 1
    for i in range(n):
        xi, yi = poly[i]
        xj, yj = poly[j]
        if (yi > y) != (yj > y):
            x_cross = xi + (y - yi) * (xj - xi) / (yj - yi)
            if x < x_cross:
                inside = not inside
        j = i
    return inside


def segments_intersect(a: Point, b: Point, c: Point, d: Point) -> bool:
    """Same predicate as the frontend `hasSelfIntersection` (proper crossing or touching)."""
    d1, d2, d3, d4 = _cross(a, b, c), _cross(a, b, d), _cross(c, d, a), _cross(c, d, b)
    if d1 * d2 < 0 and d3 * d4 < 0:
        return True
    return ((abs(d1) < 1e-9 and on_segment(c, a, b)) or (abs(d2) < 1e-9 and on_segment(d, a, b))
            or (abs(d3) < 1e-9 and on_segment(a, c, d)) or (abs(d4) < 1e-9 and on_segment(b, c, d)))


def self_intersects(poly: Polygon) -> bool:
    n = len(poly)
    for i in range(n):
        i2 = (i + 1) % n
        for j in range(i + 1, n):
            j2 = (j + 1) % n
            if i == j or i2 == j or j2 == i:
                continue                          # adjacent edges share a vertex by definition
            if segments_intersect(poly[i], poly[i2], poly[j], poly[j2]):
                return True
    return False


def polygon_area(poly: Polygon) -> float:
    """Shoelace (absolute)."""
    n = len(poly)
    s = 0.0
    for i in range(n):
        x1, y1 = poly[i]
        x2, y2 = poly[(i + 1) % n]
        s += x1 * y2 - x2 * y1
    return abs(s) / 2.0


def polygon_issues(poly: object, path: str = "polygon") -> list[tuple[str, str]]:
    """Validation identical in spirit to the frontend Zod polygon schema."""
    if not isinstance(poly, (list, tuple)) or len(poly) < 3:
        return [(path, "a polygon requires at least three vertices")]
    pts: list[Point] = []
    for k, pt in enumerate(poly):
        if (not isinstance(pt, (list, tuple)) or len(pt) != 2
                or not all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in pt)):
            return [(f"{path}[{k}]", "vertex must be [x, y]")]
        if not (0.0 <= pt[0] <= 1.0 and 0.0 <= pt[1] <= 1.0):
            return [(f"{path}[{k}]", "coordinates must be normalised to 0..1")]
        pts.append((float(pt[0]), float(pt[1])))
    if self_intersects(pts):
        return [(path, "polygon edges cannot cross each other")]
    if polygon_area(pts) < 1e-6:
        return [(path, "polygon has no area")]
    return []


def presence_point(bbox: BBox, rule: str) -> Point:
    """bottom_center = foot point (ground contact; best for ground zones), bbox_center otherwise."""
    x1, y1, x2, y2 = bbox
    if rule == "bbox_center":
        return ((x1 + x2) / 2.0, (y1 + y2) / 2.0)
    return ((x1 + x2) / 2.0, y2)


def clip_polygon_to_rect(poly: Polygon, rect: BBox) -> list[Point]:
    """Sutherland–Hodgman: the part of `poly` inside axis-aligned `rect` (clip window is convex)."""
    x1, y1, x2, y2 = rect
    out: list[Point] = list(poly)

    def clip(points: list[Point], inside, intersect) -> list[Point]:
        res: list[Point] = []
        if not points:
            return res
        prev = points[-1]
        for cur in points:
            if inside(cur):
                if not inside(prev):
                    res.append(intersect(prev, cur))
                res.append(cur)
            elif inside(prev):
                res.append(intersect(prev, cur))
            prev = cur
        return res

    def ix(xv):
        return lambda p, q: (xv, p[1] + (q[1] - p[1]) * (xv - p[0]) / (q[0] - p[0]))

    def iy(yv):
        return lambda p, q: (p[0] + (q[0] - p[0]) * (yv - p[1]) / (q[1] - p[1]), yv)

    out = clip(out, lambda p: p[0] >= x1, ix(x1))
    out = clip(out, lambda p: p[0] <= x2, ix(x2))
    out = clip(out, lambda p: p[1] >= y1, iy(y1))
    out = clip(out, lambda p: p[1] <= y2, iy(y2))
    return out


def bbox_overlap_ratio(bbox: BBox, poly: Polygon) -> float:
    """Fraction of the bbox area covered by the polygon (0..1)."""
    x1, y1, x2, y2 = bbox
    area = (x2 - x1) * (y2 - y1)
    if area <= EPS:
        return 0.0
    clipped = clip_polygon_to_rect(poly, bbox)
    return min(1.0, polygon_area(clipped) / area) if len(clipped) >= 3 else 0.0


def in_zone(bbox: BBox, polygon: Polygon, exclusions: Iterable[Polygon] = (), rule: str = "bottom_center",
            min_overlap: float = 0.3) -> bool:
    """Zone membership of an object under the configured presence rule, honouring exclusion cut-outs.

    bbox_overlap assumes exclusions lie inside the zone (they are drawn as cut-outs of it):
    covered = overlap(zone) − Σ overlap(exclusion).
    """
    exclusions = list(exclusions)
    if rule == "bbox_overlap":
        covered = bbox_overlap_ratio(bbox, polygon) - sum(bbox_overlap_ratio(bbox, ex) for ex in exclusions)
        return covered >= min_overlap - 1e-9
    p = presence_point(bbox, rule)
    return point_in_polygon(p, polygon) and not any(point_in_polygon(p, ex) for ex in exclusions)
