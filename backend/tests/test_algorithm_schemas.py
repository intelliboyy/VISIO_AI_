"""Every algorithm's config_schema drives its settings form (spec §G). Checks the UI annotations against the defaults so
the form can never show a field without a value or offer a value the backend rejects."""
from __future__ import annotations

from typing import Any, Iterator

import pytest

from app.analytics.algorithms import REGISTRY, PlannedAlgorithm

ALGOS = sorted(a for a, algo in REGISTRY.items() if not isinstance(algo, PlannedAlgorithm) and a != "noop")


def annotated(schema: dict[str, Any], prefix: str = "") -> Iterator[tuple[str, dict[str, Any]]]:
    for key, sub in (schema.get("properties") or {}).items():
        path = f"{prefix}{key}"
        if "title" in sub:
            yield path, sub
        if sub.get("type") == "object" and sub.get("x-widget") is None:
            yield from annotated(sub, path + ".")


def get_path(cfg: dict[str, Any], path: str) -> Any:
    for part in path.split("."):
        cfg = cfg[part]
    return cfg


@pytest.mark.parametrize("algorithm_id", ALGOS)
def test_annotations_match_defaults(algorithm_id: str) -> None:
    algo = REGISTRY[algorithm_id]
    defaults = algo.defaults()
    assert algo.validate_config(defaults) == [], algo.validate_config(defaults)
    fields = list(annotated(algo.config_schema()))
    assert fields, "no settings exposed"
    assert any(f.get("x-essential") for _, f in fields), "no essential setting"
    for path, f in fields:
        value = get_path(defaults, path)                                     # KeyError ⇒ form field without a default
        assert f["title"].strip()
        if "enum" in f:
            assert value in f["enum"], f"{path}: default {value!r} not in enum"
            assert set(f.get("x-labels", {})) <= set(f["enum"]), f"{path}: labels for unknown values"
        if f.get("type") in ("number", "integer"):
            assert isinstance(value, (int, float)) and not isinstance(value, bool), path
            assert f.get("minimum", -1e18) <= value <= f.get("maximum", 1e18), f"{path}: default {value} out of range"
        if f.get("type") == "boolean":
            assert isinstance(value, bool), path
        for preset in f.get("x-presets", []):
            assert preset["label"] and isinstance(preset["value"], list) and preset["value"]
            candidate = {**defaults}
            node = candidate
            parts = path.split(".")
            for part in parts[:-1]:
                node[part] = dict(node[part])
                node = node[part]
            node[parts[-1]] = preset["value"]
            assert algo.validate_config(candidate) == [], f"{path}: preset {preset['label']} is rejected"


def test_people_away_defaults_allow_a_quick_learning_period() -> None:
    d = REGISTRY["vacant_seats"].defaults()
    assert d["seat_learn_s"] == 15.0 and d["establish_min"] == 2.0 and d["return_grace_s"] == 10.0
    assert d["away_after_min"] == 1.0 and d["min_people_away"] == 1
