"""PPE & shop-floor safety: components on hand-made inputs (no PPE model needed), plus the model wrapper with fakes."""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from app.analytics.algorithms import REGISTRY
from app.analytics.algorithms_ppe import ITEMS, PpeSafetyAlgorithm, item_region, item_status
from app.inference import ppe_model
from app.inference.fire_smoke_model import postprocess_v8, preproc_v8

START = 1_000_000.0
PERSON = [0.40, 0.10, 0.50, 0.90]            # 288 px tall in a 640×360 frame; all item regions inside the frame
CAPS = {"helmet": {"positive": True, "negative": True}, "vest": {"positive": True, "negative": False},
        "gloves": {"positive": False, "negative": False}}


def person(box=PERSON, patch=None) -> dict:
    d = {"class": "person", "conf": 0.9, "bbox": list(box)}
    if patch is not None:
        d["feat"] = {"patch": patch}
    return d


def at(region: list[float]) -> list[float]:
    cx, cy = (region[0] + region[2]) / 2, (region[1] + region[3]) / 2
    return [cx - 0.01, cy - 0.01, cx + 0.01, cy + 0.01]


def check(have=("helmet", "vest"), no=(), caps=CAPS, box=PERSON) -> list[dict]:
    """A frame in which the PPE stage checked the person: `have` found as worn, `no` found as explicit NO-… classes."""
    d = [person(box), {"class": "__ppe_checked", "conf": 1.0, "bbox": list(box), "feat": {"items": caps, "model": "unit"}}]
    d += [{"class": f"ppe:{i}", "conf": 0.8, "bbox": at(item_region(box, i))} for i in have]
    d += [{"class": f"ppe:!{i}", "conf": 0.7, "bbox": at(item_region(box, i))} for i in no]
    return d


def run(frames, cfg=None, fps=2.0, size=(640, 360)):
    algo = PpeSafetyAlgorithm()
    full = {**algo.defaults(), **(cfg or {})}
    assert algo.validate_config(full) == [], algo.validate_config(full)
    state = algo.create_state("CAM", full)
    outs = [algo.process(state, {"wall_ts": START + k / fps, "frame_size": list(size)}, f) for k, f in enumerate(frames)]
    return [{**e, **e.get("extra", {})} for o in outs for e in o.candidate_events], state, outs


def kinds(evs) -> list[str]:
    return [e["kind"] for e in evs]


def test_moving_person_confidence_is_consistent_across_detection_and_tracking() -> None:
    algo = PpeSafetyAlgorithm()
    cfg = algo.defaults()
    state = algo.create_state("CAM", cfg)
    assert cfg["min_confidence"] == cfg["ppe_confidence"] == 0.3
    assert state.tracker.high_thr == state.tracker.new_track_thr == cfg["min_confidence"]

    person_det = {"class": "person", "conf": 0.35, "bbox": [0.2, 0.1, 0.35, 0.9]}
    assert state.tracker.update([person_det], START) == []
    tracks = state.tracker.update([person_det], START + 0.2)
    assert len(tracks) == 1
    assert tracks[0]["conf"] == pytest.approx(0.35)


# ------------------------------------------------------------------ names and regions
@pytest.mark.parametrize("name,expected", [
    ("Hardhat", ("helmet", True)), ("NO-Hardhat", ("helmet", False)), ("hard hat", ("helmet", True)), ("Safety_Helmet", ("helmet", True)),
    ("Safety Vest", ("vest", True)), ("NO-Safety Vest", ("vest", False)), ("Hi-Vis", ("vest", True)), ("high_vis", ("vest", True)),
    ("Reflective Vest", ("vest", True)), ("without vest", ("vest", False)), ("Gloves", ("gloves", True)), ("glove", ("gloves", True)),
    ("NO-Gloves", ("gloves", False)), ("Safety Boots", ("shoes", True)), ("shoe", ("shoes", True)), ("no shoes", ("shoes", False)),
    ("Goggles", ("goggles", True)), ("Safety-Glasses", ("goggles", True)), ("eye protection", ("goggles", True)),
    ("Mask", ("mask", True)), ("NO-Mask", ("mask", False)), ("face_mask", ("mask", True)), ("Respirator", ("mask", True)),
])
def test_canonical_names(name, expected) -> None:
    assert ppe_model.canonical(name) == expected


def test_canonical_ignores_unknown_names() -> None:
    for n in ("Person", "Machinery", "Safety Cone", "Vehicle", "", "no", "no person"):
        assert ppe_model.canonical(n) is None


def test_regions_follow_the_spec() -> None:
    b = [0.4, 0.2, 0.5, 0.6]                                          # w 0.1, h 0.4
    assert item_region(b, "helmet") == pytest.approx([0.385, 0.2, 0.515, 0.32])
    assert item_region(b, "vest") == pytest.approx([0.385, 0.26, 0.515, 0.48])
    assert item_region(b, "gloves") == pytest.approx([0.385, 0.2, 0.515, 0.6])
    assert item_region(b, "shoes") == pytest.approx([0.385, 0.52, 0.515, 0.62])
    assert item_region(b, "goggles") == item_region(b, "mask") == item_region(b, "helmet")


def test_item_status_present_missing_unknown() -> None:
    helm_ok = [{"class": "ppe:helmet", "conf": 0.8, "bbox": at(item_region(PERSON, "helmet"))}]
    assert item_status("helmet", PERSON, helm_ok, CAPS, 360, 120)[0] == "ok"
    # a helmet far from the head region (someone else's, or on a shelf) is not this person's
    far = [{"class": "ppe:helmet", "conf": 0.8, "bbox": at([0.6, 0.75, 0.7, 0.85])}]
    assert item_status("helmet", PERSON, far, CAPS, 360, 120)[0] == "missing"
    neg = [{"class": "ppe:!helmet", "conf": 0.6, "bbox": at(item_region(PERSON, "helmet"))}]
    assert item_status("helmet", PERSON, neg, None, 360, 120)[0] == "missing"                       # explicit NO-class needs no caps
    assert item_status("vest", PERSON, [], CAPS, 360, 120)[0] == "missing"                          # model has "vest", none found
    assert item_status("gloves", PERSON, [], CAPS, 360, 120)[0] == "unknown"                        # model cannot see gloves
    assert item_status("helmet", PERSON, [], None, 360, 120)[0] == "unknown"                        # nothing known about the model
    small = [0.40, 0.10, 0.42, 0.20]                                                                # 36 px tall
    assert item_status("vest", small, [], CAPS, 360, 120)[0] == "unknown"
    cut = [0.40, 0.30, 0.50, 1.0]                                                                   # feet at the frame edge
    assert item_status("shoes", cut, [], {"shoes": {"positive": True, "negative": False}}, 360, 120)[0] == "unknown"
    assert item_status("helmet", cut, [], CAPS, 360, 120)[0] == "missing"                           # its head region is visible
    both = [{"class": "ppe:helmet", "conf": 0.9, "bbox": at(item_region(PERSON, "helmet"))},
            {"class": "ppe:!helmet", "conf": 0.5, "bbox": at(item_region(PERSON, "helmet"))}]
    assert item_status("helmet", PERSON, both, CAPS, 360, 120)[0] == "ok"                           # the stronger evidence wins


# ------------------------------------------------------------------ compliance, persistence
def test_missing_item_alerts_once_with_the_contract_fields() -> None:
    evs, _, _ = run([check(have=("vest",)) for _ in range(12)])
    assert kinds(evs) == ["created"]
    e = evs[0]
    assert e["type"] == "ppe_missing" and e["severity"] == "high" and e["class"] == "person"
    assert e["rule"] == "ppe" and e["missing_items"] == ["helmet"] and e["present_items"] == ["vest"]
    assert e["unknown_items"] == [] and e["required_items"] == ["helmet", "vest"] and e["model"] == "unit"
    assert e["checks"] >= 3 and e["violation_checks"] >= 3 and e["item_conf"] == {"vest": 0.8}
    assert e["boxes"][0]["label"] == "NO helmet" and e["label"].endswith("without helmet")


def test_unknown_never_alerts_and_missing_needs_a_capable_model() -> None:
    caps_helmet_only = {"helmet": {"positive": True, "negative": False}}
    evs, st, outs = run([check(have=("helmet",), caps=caps_helmet_only) for _ in range(20)])          # vest: model cannot see → unknown
    assert evs == []
    assert outs[-1].tracked_objects[0]["state"]["ppe"] == {"helmet": "ok", "vest": "unknown"}
    evs, _, _ = run([check(have=(), caps={}) for _ in range(20)])                                    # nothing known → unknown
    assert evs == []


def test_persistence_needs_three_checks_and_sixty_percent() -> None:
    assert run([check(have=("vest",)) for _ in range(2)])[0] == []                                   # 2 checks: too few
    ok, bad = check(), check(have=("vest",))
    assert run([ok, ok, bad] * 6)[0] == []                                                           # a third missing: flicker
    assert kinds(run([bad, bad, ok, bad, bad, ok, bad, bad, ok, bad, bad, bad])[0]) == ["created"]   # ≥ 60 % missing
    assert run([check() for _ in range(20)])[0] == []


def test_ended_after_clear_and_cooldown() -> None:
    bad, ok = [check(have=("vest",)) for _ in range(10)], [check() for _ in range(30)]
    evs, _, _ = run(bad + ok)
    assert kinds(evs) == ["created", "ended"] and evs[1]["key"] == evs[0]["key"] and evs[1]["duration_s"] > 0
    evs, _, _ = run(bad + ok + bad + ok)                                                             # back within the 300 s cooldown
    assert kinds(evs) == ["created", "ended"]
    evs, _, _ = run(bad + ok + bad + ok, {"realert_cooldown_s": 5})
    assert kinds(evs) == ["created", "ended", "created", "ended"] and evs[0]["key"] != evs[2]["key"]


def test_person_leaving_ends_the_episode() -> None:
    evs, _, _ = run([check(have=("vest",)) for _ in range(10)] + [[] for _ in range(30)])
    assert kinds(evs) == ["created", "ended"]


def test_newly_missing_item_updates_the_open_event() -> None:
    frames = [check(have=("vest",)) for _ in range(8)] + [check(have=()) for _ in range(16)]
    evs, _, _ = run(frames)
    assert kinds(evs) == ["created", "updated"]
    assert evs[0]["missing_items"] == ["helmet"] and evs[1]["missing_items"] == ["helmet", "vest"]
    assert evs[1]["key"] == evs[0]["key"] and "type" not in evs[1]


def test_zone_and_schedule_required_items() -> None:
    zones = [{"zone_id": "A", "name": "Welding", "polygon": [[0.3, 0.5], [0.6, 0.5], [0.6, 1], [0.3, 1]], "required_items": ["helmet"]},
             {"zone_id": "B", "name": "Yard", "polygon": [[0.6, 0.5], [1, 0.5], [1, 1], [0.6, 1]]}]
    # in zone A only the helmet is required: a missing vest is fine
    evs, _, _ = run([check(have=("helmet",)) for _ in range(12)], {"zones": zones})
    assert evs == []
    evs, _, _ = run([check(have=("vest",)) for _ in range(12)], {"zones": zones})
    assert kinds(evs) == ["created"] and evs[0]["required_items"] == ["helmet"] and evs[0]["zone_id"] == "A"
    # zone B has no own list: the global (helmet + vest) applies
    box_b = [0.70, 0.10, 0.80, 0.90]
    evs, _, _ = run([check(have=("helmet",), box=box_b) for _ in range(12)], {"zones": zones})
    assert kinds(evs) == ["created"] and evs[0]["missing_items"] == ["vest"] and evs[0]["zone_id"] == "B"
    # outside every zone: not checked
    box_out = [0.05, 0.10, 0.15, 0.90]
    assert run([check(have=(), box=box_out) for _ in range(12)], {"zones": zones})[0] == []
    # zone shift: a window that never opens silences the zone, the global schedule stays "always" for the others
    off = {"always": False, "windows": [{"days": [0], "from": "00:00", "to": "00:01"}]}
    muted = [{**zones[0], "schedule": off}, zones[1]]
    assert run([check(have=()) for _ in range(12)], {"zones": muted})[0] == []
    assert run([check(have=()) for _ in range(12)], {"schedule": off})[0] == []


def test_overlay_state_and_summary() -> None:
    _, st, outs = run([check(have=("vest",)) for _ in range(12)])
    o = outs[-1].tracked_objects[0]["state"]
    assert o["violation"] is True and o["ppe"] == {"helmet": "missing", "vest": "ok"}
    assert PpeSafetyAlgorithm().summary(st) == {"people": 1, "compliant": 0, "violations": 1, "by_item": {"helmet": 1}}
    _, st, outs = run([check() for _ in range(12)])
    assert outs[-1].tracked_objects[0]["state"] == {"violation": False, "ppe": {"helmet": "ok", "vest": "ok"},
                                                    "phone": False, "sleeping": False, "talking": False}
    assert PpeSafetyAlgorithm().summary(st)["compliant"] == 1


# ------------------------------------------------------------------ phone, talking, sleeping
def test_phone_in_hand() -> None:
    cfg = {"rules": {"ppe": False, "phone_in_hand": True}, "min_persistence_s": 2.0}
    phone = {"class": "cell phone", "conf": 0.6, "bbox": [0.44, 0.28, 0.46, 0.32]}
    seen = [[person(), {"class": "__checked", "conf": 1.0, "bbox": list(PERSON)}, phone] for _ in range(10)]
    evs, _, _ = run(seen + [[person()] for _ in range(30)], cfg)
    assert kinds(evs) == ["created", "ended"]
    assert evs[0]["type"] == "phone_in_hand" and evs[0]["rule"] == "phone" and evs[0]["positive_checks"] >= 2 and evs[0]["severity"] == "medium"
    assert evs[0]["phone_bbox"] == phone["bbox"]
    desk = {**phone, "bbox": [0.70, 0.80, 0.72, 0.84]}                                  # a phone lying elsewhere
    assert run([[person(), {"class": "__checked", "conf": 1.0, "bbox": list(PERSON)}, desk] for _ in range(10)], cfg)[0] == []
    glimpse = [seen[0]] + [[person(), {"class": "__checked", "conf": 1.0, "bbox": list(PERSON)}] for _ in range(9)]
    assert run(glimpse, cfg)[0] == []


def test_talking_needs_close_and_still_for_long() -> None:
    cfg = {"rules": {"ppe": False, "talking": True}, "talk_min_s": 10.0, "clear_s": 3.0}
    a, b = [0.30, 0.10, 0.40, 0.90], [0.37, 0.10, 0.47, 0.90]
    both = [[person(a), person(b)] for _ in range(30)]
    evs, _, _ = run(both + [[person(a)] for _ in range(12)], cfg)
    assert kinds(evs) == ["created", "ended"]
    e = evs[0]
    assert e["type"] == "talking" and e["severity"] == "info" and e["rule"] == "talking" and e["with_track_id"] != e["track_id"]
    assert e["distance"] < 0.8 and e["confidence"] < 0.5
    far = [[person([0.10, 0.10, 0.20, 0.90]), person([0.70, 0.10, 0.80, 0.90])] for _ in range(30)]
    assert run(far, cfg)[0] == []
    walking = [[person([0.30 + 0.01 * k, 0.1, 0.40 + 0.01 * k, 0.9]), person([0.37 + 0.01 * k, 0.1, 0.47 + 0.01 * k, 0.9])] for k in range(30)]
    assert run(walking, cfg)[0] == []                                                    # together but moving
    assert run(both, {**cfg, "rules": {"ppe": False, "talking": False}})[0] == []         # off by default


def test_sleeping_still_and_lying() -> None:
    cfg = {"rules": {"ppe": False, "sleeping": True}, "sleep_after_s": 20.0, "clear_s": 5.0}
    rng = np.random.default_rng(1)
    walk = [[person([0.10 + 0.02 * k, 0.1, 0.20 + 0.02 * k, 0.9], rng.integers(0, 255, (24, 24)).astype(np.uint8))] for k in range(20)]
    still_box = [0.50, 0.1, 0.60, 0.9]
    patch = rng.integers(0, 255, (24, 24)).astype(np.uint8)
    rest = [[person(still_box, patch)] for _ in range(100)]
    evs, _, _ = run(walk + rest + [[] for _ in range(20)], cfg)
    assert kinds(evs) == ["created", "ended"]
    assert evs[0]["type"] == "sleeping" and evs[0]["rule"] == "sleeping" and evs[0]["posture"] == "still" and evs[0]["still_s"] >= 20
    # someone who never moved (a person-shaped post) is not "sleeping"
    assert run([[person(still_box, patch)] for _ in range(120)], cfg)[0] == []
    lying = [[person([0.20, 0.50, 0.60, 0.70])] for _ in range(40)]                       # wider than tall for 20 s
    evs, _, _ = run(lying, cfg)
    assert kinds(evs) == ["created"] and evs[0]["posture"] == "lying"
    assert run(lying, {**cfg, "rules": {"ppe": False, "sleeping": False}})[0] == []


def test_event_keys_are_the_engine_contract() -> None:
    from tests.test_plugins_contract import KNOWN_KEYS
    cfg = {"rules": {"ppe": True, "phone_in_hand": True, "talking": False, "sleeping": False}}
    phone = {"class": "cell phone", "conf": 0.6, "bbox": [0.44, 0.28, 0.46, 0.32]}
    frames = [check(have=("vest",)) + [{"class": "__checked", "conf": 1.0, "bbox": list(PERSON)}, phone] for _ in range(12)] + [check(have=()) for _ in range(12)]
    algo = PpeSafetyAlgorithm()
    state = algo.create_state("CAM", {**algo.defaults(), **cfg})
    seen = set()
    for k, f in enumerate(frames):
        for c in algo.process(state, {"wall_ts": START + k / 2, "frame_size": [640, 360]}, f).candidate_events:
            assert set(c) <= KNOWN_KEYS, set(c) - KNOWN_KEYS
            seen.add(c.get("type") or c["kind"])
    assert {"ppe_missing", "phone_in_hand", "updated"} <= seen


# ------------------------------------------------------------------ plugin descriptor / registry
def test_registered_descriptor_and_availability(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("VMS_MODELS_DIR", str(tmp_path))
    monkeypatch.delenv("VMS_PPE_MODEL", raising=False)
    algo = REGISTRY["ppe_safety"]
    d = algo.descriptor()
    assert d["id"] == "ppe_safety" and d["name"] == "PPE & shop-floor safety" and d["editor"] == "ppe"
    assert d["overlay_kinds"] == ["objects", "alerts"] and algo.required_models == ["yolox", "ppe"]
    assert d["available"] is False and "ppe.onnx" in d["unavailable_reason"] and "ppe.classes.json" in d["unavailable_reason"]
    monkeypatch.setenv("VMS_PPE_MODEL", "synthetic")
    assert algo.available is True and algo.descriptor()["unavailable_reason"] is None


def test_validate_config_rejects_bad_values() -> None:
    algo = PpeSafetyAlgorithm()
    base = algo.defaults()
    bad = [{"required_items": []}, {"required_items": ["helmet", "tie"]}, {"min_persistence_s": 0}, {"rules": {"ppe": "yes"}},
           {"severity": {"ppe_missing": "urgent"}}, {"max_crops_per_frame": 0}, {"talk_distance": 10},
           {"zones": [{"zone_id": "A", "polygon": [[0, 0], [1, 1]]}]},
           {"zones": [{"zone_id": "A", "polygon": [[0, 0], [1, 0], [1, 1]], "required_items": ["cape"]}]},
           {"zones": [{"zone_id": "A", "polygon": [[0, 0], [1, 0], [1, 1]]}, {"zone_id": "A", "polygon": [[0, 0], [1, 0], [1, 1]]}]}]
    for patch in bad:
        assert algo.validate_config({**base, **patch}), patch
    assert algo.validate_config({**base, "zones": [{"zone_id": "A", "polygon": [[0, 0], [1, 0], [1, 1]], "required_items": ["gloves"]}]}) == []


# ------------------------------------------------------------------ model wrapper
def test_postprocess_v8_on_a_synthetic_tensor() -> None:
    names = ("Hardhat", "NO-Hardhat", "Safety Vest")
    out = np.zeros((4 + len(names), 8400), np.float32)
    out[:, 100] = [320, 200, 100, 80, 0.1, 0.9, 0.2]                      # cx, cy, w, h, scores → NO-Hardhat
    out[:, 5000] = [100, 500, 60, 120, 0.05, 0.1, 0.8]                    # Safety Vest
    dets = postprocess_v8(out, 1.0, (0.0, 0.0), (640, 640), 0.35, 0.45, names)
    assert [d["class"] for d in dets] == ["NO-Hardhat", "Safety Vest"]
    assert dets[0]["bbox"] == pytest.approx([270 / 640, 160 / 640, 370 / 640, 240 / 640], abs=1e-3)
    assert [ppe_model.canonical(d["class"]) for d in dets] == [("helmet", False), ("vest", True)]
    tensor, ratio, pad = preproc_v8(np.zeros((360, 640, 3), np.uint8), (640, 640))
    assert tensor.shape == (3, 640, 640) and ratio == 1.0 and pad == (0.0, 140.0)


def test_sidecar_is_required(tmp_path) -> None:
    model = tmp_path / "ppe.onnx"
    model.write_bytes(b"not a model")
    with pytest.raises(FileNotFoundError, match="classes.json"):
        ppe_model.load_class_names(model)
    with pytest.raises(FileNotFoundError, match="classes.json"):
        ppe_model.PpeDetector(model)
    ok, reason = _available(model)
    assert not ok and "classes.json" in reason
    (tmp_path / "ppe.classes.json").write_text(json.dumps({"not": "a list"}))
    with pytest.raises(ValueError):
        ppe_model.load_class_names(model)
    (tmp_path / "ppe.classes.json").write_text(json.dumps(["Hardhat", "NO-Hardhat"]))
    assert ppe_model.load_class_names(model) == ("Hardhat", "NO-Hardhat")
    assert _available(model) == (True, str(model))


def _available(model: Path):
    import os
    old = os.environ.get("VMS_PPE_MODEL")
    os.environ["VMS_PPE_MODEL"] = str(model.parent)
    try:
        return ppe_model.model_available()
    finally:
        if old is None:
            del os.environ["VMS_PPE_MODEL"]
        else:
            os.environ["VMS_PPE_MODEL"] = old


def test_model_lookup_env_dir_and_default(monkeypatch, tmp_path) -> None:
    monkeypatch.delenv("VMS_PPE_MODEL", raising=False)
    monkeypatch.setenv("VMS_MODELS_DIR", str(tmp_path))
    assert ppe_model.model_available()[0] is False
    (tmp_path / "ppe_v8n.onnx").write_bytes(b"x")
    (tmp_path / "ppe_v8n.classes.json").write_text('["Hardhat"]')
    assert ppe_model.model_available() == (True, str(tmp_path / "ppe_v8n.onnx"))
    monkeypatch.setenv("VMS_PPE_MODEL", str(tmp_path / "missing.onnx"))
    ok, reason = ppe_model.model_available()
    assert not ok and "missing.onnx" in reason


class _FakeSession:
    def __init__(self, channels: int, out: np.ndarray | None = None) -> None:
        self.channels, self.out = channels, out

    def get_inputs(self):
        return [SimpleNamespace(name="images", shape=[1, 3, 64, 64])]

    def get_outputs(self):
        return [SimpleNamespace(shape=[1, self.channels, 84])]

    def run(self, _, feeds):
        return [self.out if self.out is not None else np.zeros((1, self.channels, 84), np.float32)]


def _patch_runtime(monkeypatch, session) -> None:
    import app.inference.runtime as rt
    import app.inference.yolox as yx
    monkeypatch.setattr(rt, "make_session", lambda *a, **k: session)
    monkeypatch.setattr(yx, "selection", lambda: ("yolox_nano", SimpleNamespace(short="cpu")))


def test_only_a_yolov8_head_is_accepted(monkeypatch, tmp_path) -> None:
    model = tmp_path / "ppe.onnx"
    model.write_bytes(b"x")
    (tmp_path / "ppe.classes.json").write_text('["Hardhat", "NO-Hardhat"]')
    _patch_runtime(monkeypatch, _FakeSession(channels=85))                # a YOLOX-style / wrong-class-count head
    with pytest.raises(ValueError, match="YOLOv8"):
        ppe_model.PpeDetector(model)
    out = np.zeros((1, 6, 84), np.float32)
    out[0, :, 3] = [32, 32, 20, 20, 0.1, 0.9]                              # NO-Hardhat in the centre of the 64-px input
    _patch_runtime(monkeypatch, _FakeSession(channels=6, out=out))
    det = ppe_model.PpeDetector(model)
    dets = det.detect(np.zeros((128, 128, 3), np.uint8), 0.35)
    assert [d["class"] for d in dets] == ["NO-Hardhat"] and dets[0]["bbox"] == pytest.approx([0.34, 0.34, 0.66, 0.66], abs=0.02)
    assert det.items == {"helmet": {"positive": True, "negative": True}}


def test_synthetic_detector_blobs(monkeypatch) -> None:
    monkeypatch.setenv("VMS_PPE_MODEL", "synthetic")
    img = np.full((100, 200, 3), 90, np.uint8)
    img[10:30, 20:60] = (0, 255, 255)
    img[50:80, 100:150] = (0, 128, 255)
    img[5:20, 150:170] = (255, 0, 255)
    dets = ppe_model.get_ppe_detector().detect(img, 0.35)
    by = {d["class"]: d for d in dets}
    assert set(by) == {"Hardhat", "Safety Vest", "NO-Hardhat"}
    assert by["Hardhat"]["bbox"] == pytest.approx([0.1, 0.1, 0.3, 0.3]) and by["Safety Vest"]["bbox"] == pytest.approx([0.5, 0.5, 0.75, 0.8])
    assert all(set(d) == {"class", "class_id", "conf", "bbox"} for d in dets)
    assert ppe_model.get_ppe_detector() is ppe_model.get_ppe_detector()


def test_infer_with_state_builds_frame_coordinate_detections(monkeypatch) -> None:
    """Fake person detector + the synthetic PPE detector on a drawn scene → what process() consumes."""
    import app.inference.yolox as yx
    monkeypatch.setenv("VMS_PPE_MODEL", "synthetic")
    monkeypatch.setattr(yx, "get_detector", lambda model="yolox_nano": SimpleNamespace(detect=lambda f, class_ids=None, score_thr=0.1: [person()]))
    frame = np.full((360, 640, 3), 60, np.uint8)
    head = item_region(PERSON, "helmet")
    frame[int(0.14 * 360):int(0.20 * 360), int(0.42 * 640):int(0.48 * 640)] = (0, 255, 255)          # yellow hardhat on the head
    algo = PpeSafetyAlgorithm()
    cfg = algo.defaults()
    state = algo.create_state("CAM", cfg)
    dets = algo.infer_with_state(frame, cfg, state)
    classes = [d["class"] for d in dets]
    assert classes.count("__ppe_checked") == 1 and "ppe:helmet" in classes and "ppe:vest" not in classes
    helmet = next(d for d in dets if d["class"] == "ppe:helmet")["bbox"]
    assert helmet == pytest.approx([0.42, 0.14, 0.48, 0.20], abs=0.01)                                # frame, not crop, coordinates
    assert head[0] <= (helmet[0] + helmet[2]) / 2 <= head[2] and head[1] <= (helmet[1] + helmet[3]) / 2 <= head[3]
    marker = next(d for d in dets if d["class"] == "__ppe_checked")
    assert marker["feat"]["items"]["helmet"] == {"positive": True, "negative": True} and marker["bbox"] == PERSON
    again = algo.infer_with_state(frame, cfg, state)                                                  # rate limited: same place, < 1 s
    assert not any(d["class"] == "__ppe_checked" for d in again)
    # the whole chain: helmet yes, vest not found while the model knows vests → vest violation, helmet fine
    algo2 = PpeSafetyAlgorithm()
    st2 = algo2.create_state("CAM", {**cfg, "stage2_interval_s": 0.2})
    out = []
    for k in range(14):
        st2.last_check.clear()
        out += algo2.process(st2, {"wall_ts": START + k / 2, "frame_size": [640, 360]}, algo2.infer_with_state(frame, cfg, st2)).candidate_events
    assert [e["kind"] for e in out] == ["created"] and out[0]["extra"]["missing_items"] == ["vest"] and out[0]["extra"]["present_items"] == ["helmet"]


# ------------------------------------------------------------------ tools/eval_ppe.py
def _eval_module():
    import importlib.util
    spec = importlib.util.spec_from_file_location("eval_ppe", Path(__file__).resolve().parents[1] / "tools" / "eval_ppe.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_eval_scoring() -> None:
    ev = _eval_module()
    truth = [("vest", 10, 25), ("vest", 60, 70), ("helmet", 5, 15)]
    pred = [("vest", 12, 26), ("vest", 100, 110), ("helmet", 20, 30)]
    s = ev.score(pred, truth)
    assert s["vest"] == {"predicted": 2, "tp": 1, "fp": 1, "labelled": 2, "found": 1, "missed": 1, "precision": 0.5, "recall": 0.5}
    assert s["helmet"]["precision"] == 0.0 and s["helmet"]["recall"] == 0.0                # an item must match its own labels
    assert ev.score([], [("vest", 1, 2)])["vest"]["precision"] is None
    total = ev.merge_scores([s, ev.score([("vest", 1, 3)], [("vest", 2, 4)])])
    assert total["vest"]["predicted"] == 3 and total["vest"]["tp"] == 2 and total["vest"]["recall"] == 0.667
    assert ev.false_alerts_per_hour(3, 1800) == 6.0 and ev.false_alerts_per_hour(1, 0) is None


def test_eval_episodes_from_events() -> None:
    ev = _eval_module()
    events = [{"kind": "created", "key": "k1", "ts": 13.0, "extra": {"rule": "ppe", "missing_items": ["helmet"]}},
              {"kind": "updated", "key": "k1", "ts": 20.0, "extra": {"rule": "ppe", "missing_items": ["helmet", "vest"]}},
              {"kind": "ended", "key": "k1", "ts": 40.0, "ended_at": 30.0},
              {"kind": "created", "key": "k2", "ts": 50.0, "extra": {"rule": "ppe", "missing_items": ["vest"]}},
              {"kind": "created", "key": "p", "ts": 5.0, "extra": {"rule": "phone"}}]
    assert sorted(ev.episodes(events, 60.0)) == [("helmet", 13.0, 30.0), ("vest", 20.0, 30.0), ("vest", 50.0, 60.0)]


def test_eval_smoke_on_a_generated_clip(monkeypatch, tmp_path, capsys) -> None:
    ev = _eval_module()
    monkeypatch.setenv("VMS_PPE_MODEL", "synthetic")
    monkeypatch.setattr(PpeSafetyAlgorithm, "infer", PpeSafetyAlgorithm.infer)          # restored after main() patches it
    clips, labels = ev.write_demo(tmp_path)
    code = ev.main(["--fps", "2", "--persons", "synthetic", "--labels", str(labels), "--out", str(tmp_path / "sheets"), *map(str, clips)])
    out = capsys.readouterr().out
    assert code == 0 and "vest" in out and "precision 1.0  recall 1.0" in out and "0 in 0.008 h" in out
    assert (tmp_path / "sheets" / "demo_violation.jpg").is_file()


def test_eval_exits_2_without_a_model(monkeypatch, tmp_path, capsys) -> None:
    ev = _eval_module()
    monkeypatch.delenv("VMS_PPE_MODEL", raising=False)
    monkeypatch.setenv("VMS_MODELS_DIR", str(tmp_path))
    assert ev.main(["--fps", "2", "x.mp4"]) == 2
    assert "no PPE model" in capsys.readouterr().err


# ------------------------------------------------------------------ review fixes
def test_person_cut_by_a_frame_edge_is_not_judged_there() -> None:
    caps = {k: {"positive": True, "negative": False} for k in ITEMS}
    judge = lambda item, box: item_status(item, box, [], caps, 360, 120)[0]  # noqa: E731
    top = [0.40, 0.0, 0.50, 0.75]
    assert [judge(i, top) for i in ("helmet", "goggles", "mask")] == ["unknown"] * 3
    assert judge("vest", top) == "missing"                                       # the chest is visible
    for box in ([0.0, 0.1, 0.10, 0.8], [0.90, 0.1, 1.0, 0.8]):                  # left / right edge: nothing is judged
        assert [judge(i, box) for i in ITEMS] == ["unknown"] * len(ITEMS)
    bottom = [0.40, 0.2, 0.50, 1.0]
    assert judge("shoes", bottom) == "unknown" and judge("helmet", bottom) == "missing"
    interior = [0.40, 0.10, 0.50, 0.90]
    assert [judge(i, interior) for i in ITEMS] == ["missing"] * len(ITEMS)


def test_broken_model_is_tried_once_and_does_not_stop_the_other_rules(monkeypatch, tmp_path) -> None:
    import app.inference.yolox as yx
    m = tmp_path / "ppe.onnx"
    m.write_bytes(b"\x00" * 1000)
    (tmp_path / "ppe.classes.json").write_text('["Hardhat", "NO-Hardhat"]')
    monkeypatch.setenv("VMS_PPE_MODEL", str(tmp_path))
    monkeypatch.setattr(ppe_model, "_shared", {})
    monkeypatch.setattr(ppe_model, "_failed", {})
    tries = []

    class Boom:
        def __init__(self, path):
            tries.append(path)
            raise ValueError("junk model")
    monkeypatch.setattr(ppe_model, "PpeDetector", Boom)
    monkeypatch.setattr(yx, "get_detector", lambda model="yolox_nano": SimpleNamespace(detect=lambda f, class_ids=None, score_thr=0.1: [person()]))
    algo = PpeSafetyAlgorithm()
    cfg = {**algo.defaults(), "rules": {"ppe": True, "phone_in_hand": True, "talking": False, "sleeping": True}}
    state = algo.create_state("CAM", cfg)
    assert state.ppe_ok
    frame = np.zeros((360, 640, 3), np.uint8)
    for _ in range(5):
        state.last_check.clear()
        dets = algo.infer_with_state(frame, cfg, state)                           # never raises
        assert any(d["class"] == "person" and "patch" in d["feat"] for d in dets)  # persons + sleeping patch keep working
        assert any(d["class"] == "__checked" for d in dets)                       # phone stage keeps working
        assert not any(d["class"] == "__ppe_checked" for d in dets)
    assert len(tries) == 1 and not state.ppe_ok
    ok, reason = ppe_model.model_available()
    assert not ok and "junk model" in reason
    assert algo.available is False and "junk model" in algo.unavailable_reason
    m.write_bytes(b"\x01" * 1200)                                                 # the file changed: retried
    assert ppe_model.model_available()[0] is True
    with pytest.raises(ValueError):
        ppe_model.get_ppe_detector()
    assert len(tries) == 2


def test_availability_is_not_rechecked_every_frame(monkeypatch) -> None:
    import app.inference.yolox as yx
    monkeypatch.setenv("VMS_PPE_MODEL", "synthetic")
    monkeypatch.setattr(yx, "get_detector", lambda model="yolox_nano": SimpleNamespace(detect=lambda f, class_ids=None, score_thr=0.1: [person()]))
    calls = []
    real = ppe_model.model_available
    monkeypatch.setattr(ppe_model, "model_available", lambda: calls.append(1) or real())
    algo = PpeSafetyAlgorithm()
    state = algo.create_state("CAM", algo.defaults())
    for _ in range(10):
        state.last_check.clear()
        algo.infer_with_state(np.zeros((360, 640, 3), np.uint8), algo.defaults(), state)
    assert len(calls) == 1


def test_nothing_is_shown_or_cropped_outside_the_shift(monkeypatch) -> None:
    import app.inference.yolox as yx
    off = {"always": False, "windows": [{"days": [0], "from": "00:00", "to": "00:01"}]}
    zones = [{"zone_id": "A", "name": "Night", "polygon": [[0.3, 0.0], [0.6, 0.0], [0.6, 1], [0.3, 1]], "schedule": off}]
    evs, st, outs = run([check(have=()) for _ in range(12)], {"zones": zones})
    shown = outs[-1].tracked_objects[0]["state"]
    assert evs == [] and shown["violation"] is False and shown["ppe"] == {}
    assert PpeSafetyAlgorithm().summary(st)["violations"] == 0
    monkeypatch.setenv("VMS_PPE_MODEL", "synthetic")
    monkeypatch.setattr(yx, "get_detector", lambda model="yolox_nano": SimpleNamespace(detect=lambda f, class_ids=None, score_thr=0.1: [person()]))
    algo = PpeSafetyAlgorithm()
    cfg = {**algo.defaults(), "zones": zones}
    state = algo.create_state("CAM", cfg)
    dets = algo.infer_with_state(np.zeros((360, 640, 3), np.uint8), cfg, state)
    assert not any(d["class"] == "__ppe_checked" for d in dets)


def test_posture_check_can_be_switched_off() -> None:
    cfg = {"rules": {"ppe": False, "sleeping": True}, "sleep_after_s": 20.0}
    lying = [[person([0.20, 0.50, 0.60, 0.70])] for _ in range(40)]
    assert kinds(run(lying, cfg)[0]) == ["created"]
    assert run(lying, {**cfg, "posture_check": False})[0] == []
    algo = PpeSafetyAlgorithm()
    assert algo.defaults()["posture_check"] is True and algo.validate_config({**algo.defaults(), "posture_check": "yes"})
    assert "title" in algo.config_schema()["properties"]["posture_check"]


def test_crowd_limit_is_documented_in_the_descriptor() -> None:
    text = " ".join(PpeSafetyAlgorithm().descriptor()["caveats"])
    assert "Crowded scenes may never alert" in text and "≈ 6 people" in text
