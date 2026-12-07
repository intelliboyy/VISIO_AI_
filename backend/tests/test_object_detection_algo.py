"""object_detection algorithm: config validation + process() output contract (no model needed)."""
from app.analytics.algorithms import REGISTRY


def algo():
    return REGISTRY["object_detection"]


def test_defaults_are_valid_and_available() -> None:
    a = algo()
    assert a.available and a.validate_config(a.defaults()) == []
    assert a.descriptor()["overlay_kinds"] == ["objects"]


def test_rejects_bad_config() -> None:
    a = algo()
    cases = [
        {**a.defaults(), "classes": []},
        {**a.defaults(), "classes": ["forklift"]},             # not a COCO class
        {**a.defaults(), "classes": "person"},
        {**a.defaults(), "min_confidence": 0},
        {**a.defaults(), "min_confidence": True},
        {**a.defaults(), "version": 2},
    ]
    for cfg in cases:
        assert a.validate_config(cfg), cfg


def test_process_is_deterministic_and_counts_classes() -> None:
    a = algo()
    dets = [{"class": "person", "class_id": 0, "conf": 0.9, "bbox": [0.1, 0.1, 0.2, 0.5]},
            {"class": "person", "class_id": 0, "conf": 0.7, "bbox": [0.5, 0.1, 0.6, 0.5]},
            {"class": "car", "class_id": 2, "conf": 0.8, "bbox": [0.3, 0.6, 0.6, 0.9]}]
    s1, s2 = a.create_state("C", a.defaults()), a.create_state("C", a.defaults())
    o1, o2 = a.process(s1, {"seq": 1}, dets), a.process(s2, {"seq": 1}, dets)
    assert o1.tracked_objects == o2.tracked_objects
    assert o1.metrics["by_class"] == {"person": 2, "car": 1} and o1.candidate_events == []
    assert set(o1.tracked_objects[0]) == {"class", "conf", "bbox"}
