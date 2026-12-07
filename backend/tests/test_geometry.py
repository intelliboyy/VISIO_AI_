"""Geometry: hand-computed cases + property tests against independent estimates."""
import random

import pytest

from app.analytics.geometry import (bbox_overlap_ratio, clip_polygon_to_rect, in_zone, point_in_polygon, polygon_area,
                                    polygon_issues, presence_point, self_intersects)

SQUARE = [(0.2, 0.2), (0.8, 0.2), (0.8, 0.8), (0.2, 0.8)]
# concave "U": the notch (0.4..0.6, 0.2..0.6) is outside
U_SHAPE = [(0.2, 0.2), (0.4, 0.2), (0.4, 0.6), (0.6, 0.6), (0.6, 0.2), (0.8, 0.2), (0.8, 0.8), (0.2, 0.8)]


@pytest.mark.parametrize("p,expected", [
    ((0.5, 0.5), True), ((0.1, 0.5), False), ((0.9, 0.9), False),
    ((0.2, 0.5), False), ((0.5, 0.2), False), ((0.8, 0.8), False),   # on edge / vertex → outside
    ((0.2000001, 0.5), True), ((0.1999999, 0.5), False),
])
def test_point_in_square(p, expected) -> None:
    assert point_in_polygon(p, SQUARE) is expected


@pytest.mark.parametrize("p,expected", [((0.3, 0.5), True), ((0.5, 0.4), False), ((0.5, 0.7), True), ((0.7, 0.3), True), ((0.5, 0.6), False)])
def test_point_in_concave(p, expected) -> None:
    assert point_in_polygon(p, U_SHAPE) is expected


def test_orientation_independent() -> None:
    rng = random.Random(1)
    for _ in range(500):
        p = (rng.random(), rng.random())
        assert point_in_polygon(p, U_SHAPE) == point_in_polygon(p, list(reversed(U_SHAPE)))


def test_area_and_validation() -> None:
    assert polygon_area(SQUARE) == pytest.approx(0.36)
    assert polygon_area(U_SHAPE) == pytest.approx(0.36 - 0.2 * 0.4)
    assert polygon_issues([[0.2, 0.2], [0.8, 0.2], [0.8, 0.8]]) == []
    assert polygon_issues([[0.2, 0.2], [0.8, 0.2]])[0][1].startswith("a polygon requires")
    assert "normalised" in polygon_issues([[0.2, 0.2], [1.2, 0.2], [0.8, 0.8]])[0][1]
    bowtie = [[0.2, 0.2], [0.8, 0.8], [0.8, 0.2], [0.2, 0.8]]
    assert self_intersects(bowtie) and "cross" in polygon_issues(bowtie)[0][1]
    assert not self_intersects(U_SHAPE)
    assert "no area" in polygon_issues([[0.1, 0.1], [0.2, 0.2], [0.3, 0.3000000001]])[0][1]   # degenerate (collinear)
    assert polygon_issues([[0.1, 0.1], [0.2, "x"], [0.3, 0.3]])[0][0] == "polygon[1]"


def test_presence_point() -> None:
    assert presence_point([0.4, 0.2, 0.6, 0.9], "bottom_center") == (0.5, 0.9)
    assert presence_point([0.4, 0.2, 0.6, 0.9], "bbox_center") == pytest.approx((0.5, 0.55))


def test_overlap_hand_computed() -> None:
    assert bbox_overlap_ratio([0.1, 0.1, 0.3, 0.3], SQUARE) == pytest.approx(0.25)     # quarter inside
    assert bbox_overlap_ratio([0.3, 0.3, 0.4, 0.4], SQUARE) == pytest.approx(1.0)
    assert bbox_overlap_ratio([0.0, 0.0, 0.1, 0.1], SQUARE) == 0.0
    assert bbox_overlap_ratio([0.3, 0.3, 0.7, 0.7], U_SHAPE) == pytest.approx(1 - (0.2 * 0.3) / 0.16)  # notch removed


def monte_carlo_overlap(bbox, poly, n, rng) -> float:
    x1, y1, x2, y2 = bbox
    hits = sum(point_in_polygon((rng.uniform(x1, x2), rng.uniform(y1, y2)), poly) for _ in range(n))
    return hits / n


def random_star_polygon(rng, k):
    """Random simple (star-shaped, possibly concave) polygon."""
    import math
    cx, cy = rng.uniform(0.3, 0.7), rng.uniform(0.3, 0.7)
    angles = sorted(rng.uniform(0, 2 * math.pi) for _ in range(k))
    return [(min(1, max(0, cx + rng.uniform(0.05, 0.3) * math.cos(a))), min(1, max(0, cy + rng.uniform(0.05, 0.3) * math.sin(a)))) for a in angles]


@pytest.mark.parametrize("seed", range(40))
def test_overlap_matches_monte_carlo(seed) -> None:
    rng = random.Random(seed)
    poly = random_star_polygon(rng, rng.randint(3, 9))
    while self_intersects(poly):          # zones are validated non-self-intersecting; only test valid input
        poly = random_star_polygon(rng, rng.randint(3, 9))
    x1, y1 = rng.uniform(0, 0.7), rng.uniform(0, 0.7)
    bbox = [x1, y1, x1 + rng.uniform(0.05, 0.3), y1 + rng.uniform(0.05, 0.3)]
    exact = bbox_overlap_ratio(bbox, poly)
    estimate = monte_carlo_overlap(bbox, poly, 20000, rng)
    assert exact == pytest.approx(estimate, abs=0.015), (poly, bbox)


def test_clip_is_inside_rect() -> None:
    clipped = clip_polygon_to_rect(U_SHAPE, [0.3, 0.3, 0.7, 0.7])
    assert all(0.3 - 1e-12 <= x <= 0.7 + 1e-12 and 0.3 - 1e-12 <= y <= 0.7 + 1e-12 for x, y in clipped)


def test_in_zone_rules_and_exclusions() -> None:
    hole = [(0.4, 0.4), (0.6, 0.4), (0.6, 0.6), (0.4, 0.6)]
    person = [0.45, 0.2, 0.55, 0.5]                         # foot point (0.5, 0.5) inside the hole
    assert not in_zone(person, SQUARE, [hole], "bottom_center")
    assert in_zone(person, SQUARE, [], "bottom_center")
    assert in_zone(person, SQUARE, [hole], "bbox_center")            # centre (0.5, 0.35) is in the zone, not in the hole
    # overlap rule: box 0.45..0.55 × 0.42..0.58 lies entirely inside the hole → 0 % covered
    assert not in_zone([0.45, 0.42, 0.55, 0.58], SQUARE, [hole], "bbox_overlap", 0.3)
    # box half in the zone, half outside → 50 % ≥ 30 % but < 60 %
    assert in_zone([0.7, 0.3, 0.9, 0.5], SQUARE, [], "bbox_overlap", 0.3)
    assert not in_zone([0.7, 0.3, 0.9, 0.5], SQUARE, [], "bbox_overlap", 0.6)
