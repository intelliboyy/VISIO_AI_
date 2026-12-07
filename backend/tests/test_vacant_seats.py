"""People away from desks (vacant_seats) — component tests, each piece in isolation, then the group rule.

Seats are learned from where people sit; the alert fires when ≥ y people have been away from their seats > x minutes.
Frames are engine-shaped (frame_size [w, h]).
"""
from __future__ import annotations

import math

import pytest

from app.analytics.algorithms_vacant_seats import VacantSeatsAlgorithm, matches_seat

START = 1_000_000.0
FAST = {"seat_learn_s": 10.0, "occupied_after_s": 3.0, "return_grace_s": 10.0, "establish_min": 0.5}


def seated(x: float, k: int = 0, jitter: float = 0.002) -> dict:
    """A seated person at a desk (box 0.06 × 0.12, feet at y 0.70) with realistic detector jitter."""
    j = jitter * math.sin(k * 1.7)
    return {"class": "person", "conf": 0.8, "bbox": [x - 0.03 + j, 0.58, x + 0.03 + j, 0.70]}


def run(frames, cfg=None, fps=1.0, start=START):
    algo = VacantSeatsAlgorithm()
    full = {"version": 1, **FAST, **(cfg or {})}
    assert algo.validate_config(full) == [], algo.validate_config(full)
    state = algo.create_state("CAM", full)
    outs = [algo.process(state, {"wall_ts": start + k / fps, "frame_size": [640, 480]}, f) for k, f in enumerate(frames)]
    return outs, state, algo


def events(outs):
    return [{**e, **e.get("extra", {})} for o in outs for e in o.candidate_events]


# ------------------------------------------------------------------ 1. geometry
def test_matches_seat_distance_and_size() -> None:
    seat = [0.47, 0.58, 0.53, 0.70]
    assert matches_seat([0.47, 0.58, 0.53, 0.70], seat) == pytest.approx(0.0)
    assert matches_seat([0.50, 0.58, 0.56, 0.70], seat) == pytest.approx(0.25)          # leaned over: same seat
    assert matches_seat([0.60, 0.58, 0.66, 0.70], seat) is None                          # next desk
    assert matches_seat([0.47, 0.50, 0.53, 0.70], seat) is not None                      # stood up at the desk
    assert matches_seat([0.49, 0.66, 0.51, 0.70], seat) is None                          # far smaller: someone behind


# ------------------------------------------------------------------ 2. stillness + learning
def test_sitter_creates_one_seat_after_learning_time() -> None:
    outs, state, _ = run([[seated(0.5, k)] for k in range(60)])
    assert list(state.seats) == ["SEAT-1"]                                               # exactly one, never duplicated
    first = next(k for k, o in enumerate(outs) if o.overlay["seats"])
    assert 9 <= first <= 12                                                              # seat_learn_s = 10 s


def test_walkers_never_create_seats() -> None:
    frames = [[{"class": "person", "conf": 0.8, "bbox": [0.05 + 0.02 * k, 0.5, 0.11 + 0.02 * k, 0.7]}] for k in range(45)]
    _, state, _ = run(frames)
    assert state.seats == {}


def test_two_adjacent_desks_two_seats() -> None:
    _, state, _ = run([[seated(0.40, k), seated(0.50, k)] for k in range(40)])
    assert len(state.seats) == 2


# ------------------------------------------------------------------ 3. occupancy, away timing, return
def test_away_after_grace_counted_from_last_seen() -> None:
    frames = [[seated(0.5, k)] for k in range(60)] + [[]] * 40
    outs, state, _ = run(frames)
    seat = state.seats["SEAT-1"]
    assert seat.state == "away" and seat.since == START + 59                              # last seen at frame 59
    states = [o.overlay["seats"][0]["state"] for o in outs[60:]]
    assert states.index("away") == 10                                                    # only after return_grace_s
    assert outs[-1].overlay["seats"][0]["away_s"] == pytest.approx(40.0)


def test_short_occlusion_keeps_seat_occupied() -> None:
    frames = [[seated(0.5, k)] for k in range(60)] + [[]] * 8 + [[seated(0.5, k)] for k in range(20)]
    outs, state, _ = run(frames)
    assert {o.overlay["seats"][0]["state"] for o in outs[11:]} == {"occupied"}


def test_return_reoccupies_after_persistence() -> None:
    frames = [[seated(0.5, k)] for k in range(60)] + [[]] * 30 + [[seated(0.5, k)] for k in range(10)]
    outs, state, _ = run(frames)
    states = [o.overlay["seats"][0]["state"] if o.overlay["seats"] else None for o in outs]
    back = 90
    # back at frame 90; a new track is confirmed on its 2nd sighting (91), then occupied_after_s = 3 s
    assert states[back + 1] == "away" and states[back + 4] == "occupied"
    assert START + back <= state.seats["SEAT-1"].since <= START + back + 1                # occupied since they sat down


def test_seat_is_positional_not_tied_to_track_id() -> None:
    """A different track (ID switch after occlusion) on the same seat re-occupies it; no new seat is learned."""
    frames = [[seated(0.5, k)] for k in range(60)] + [[]] * 30 + [[seated(0.5, k)] for k in range(60)]
    _, state, _ = run(frames)
    assert list(state.seats) == ["SEAT-1"] and state.seats["SEAT-1"].state == "occupied"


def test_establishment_and_forgetting() -> None:
    cfg = {"establish_min": 2.0, "forget_after_h": 0.1}                                   # 2 min to count, forget after 6 min
    frames = [[seated(0.5, k)] for k in range(60)] + [[]] * 430
    outs, state, algo = run(frames, cfg)
    assert outs[59].metrics["learning"] == 1 and outs[59].metrics["seats"] == 0          # 50 s occupied: still learning
    assert state.seats == {}                                                             # empty > 6 min: forgotten


def test_area_filter() -> None:
    cfg = {"area": [[0.0, 0.0], [0.45, 0.0], [0.45, 1.0], [0.0, 1.0]]}
    _, state, _ = run([[seated(0.30, k), seated(0.70, k)] for k in range(30)], cfg)
    assert len(state.seats) == 1                                                         # only the person inside the area


# ------------------------------------------------------------------ 4. group rule (x minutes, y people)
def office(n_desks, leaves, total_s, fps=1.0):
    """leaves: {desk index: [(leave_t, back_t), ...]} (seconds). Seated people jitter; absent while away."""
    xs = [0.15 + 0.12 * i for i in range(n_desks)]
    frames = []
    for k in range(int(total_s * fps)):
        t = k / fps
        frames.append([seated(x, k) for i, x in enumerate(xs) if not any(a <= t < b for a, b in leaves.get(i, []))])
    return frames


def test_two_people_away_more_than_x_minutes_fire_once_and_end_on_return() -> None:
    cfg = {"away_after_min": 2.0, "min_people_away": 2}
    leaves = {1: [(120, 400)], 3: [(150, 420)]}                                          # 2 of 5 people leave
    outs, state, _ = run(office(5, leaves, 480), cfg)
    evs = events(outs)
    created = [e for e in evs if e["kind"] == "created"]
    ended = [e for e in evs if e["kind"] == "ended"]
    assert len(created) == 1 and created[0]["type"] == "people_away"
    # the second person left at 150 (last seen 149) → 2 people away ≥ 2 min at 269
    assert created[0]["ts"] - START == pytest.approx(269, abs=1)
    assert created[0]["people_away"] == 2 and created[0]["occupied"] == 3 and created[0]["seats"] == 5
    assert sorted(a["away_s"] for a in created[0]["away"]) == pytest.approx([120.0, 150.0], abs=1.0)
    assert len(ended) == 1 and ended[0]["key"] == created[0]["key"]
    assert 400 <= ended[0]["ts"] - START <= 405                                          # first person back + 3 s
    # the ended update must not erase who was away (EventStore merges `extra` into the alert's payload)
    assert "away" not in ended[0]["extra"] and "people_away" not in ended[0]["extra"]
    assert ended[0]["max_people_away"] == 2 and ended[0]["still_away_at_end"] == 1


def test_one_person_away_is_not_enough_for_y_2() -> None:
    outs, _, _ = run(office(5, {2: [(120, 470)]}, 480), {"away_after_min": 2.0, "min_people_away": 2})
    assert events(outs) == []


def test_short_breaks_below_x_do_not_fire() -> None:
    outs, _, _ = run(office(5, {1: [(120, 200)], 3: [(130, 210)]}, 400), {"away_after_min": 2.0, "min_people_away": 2})
    assert events(outs) == []


def test_third_person_leaving_updates_the_event() -> None:
    cfg = {"away_after_min": 2.0, "min_people_away": 2}
    outs, _, _ = run(office(5, {0: [(100, 900)], 1: [(110, 900)], 2: [(200, 900)]}, 500), cfg)
    evs = events(outs)
    assert [e["kind"] for e in evs] == ["created", "updated"]
    assert evs[1]["people_away"] == 3


def test_visitor_seat_not_established_never_counts() -> None:
    """Someone sits for 20 s (seat learned, not established) and leaves: they are not a 'person away'."""
    cfg = {"away_after_min": 1.0, "min_people_away": 2, "establish_min": 1.0}
    frames = office(3, {1: [(100, 400)]}, 400)
    for k in range(0, 30):                                                                # visitor at x 0.85, t 0–29 s
        frames[k].append(seated(0.85, k))
    outs, _, _ = run(frames, cfg)
    assert events(outs) == []


def test_schedule_closes_the_episode() -> None:
    import datetime as dt
    day = dt.datetime(2026, 11, 16, 17, 50).timestamp()                                    # Monday 17:50, work until 18:00
    cfg = {"away_after_min": 1.0, "min_people_away": 2,
           "schedule": {"always": False, "windows": [{"days": [1, 2, 3, 4, 5], "from": "09:00", "to": "18:00"}]}}
    outs, _, _ = run(office(4, {0: [(100, 2000)], 1: [(100, 2000)]}, 900), cfg, start=day)
    evs = events(outs)
    assert [e["kind"] for e in evs] == ["created", "ended"]
    assert evs[1]["ts"] - day == pytest.approx(600, abs=1)                                # 18:00 sharp


def test_validation_paths() -> None:
    algo = VacantSeatsAlgorithm()
    bad = {"version": 1, "away_after_min": 0, "min_people_away": 0, "seat_learn_s": 1, "severity": "loud",
           "area": [[0, 0], [1, 1]], "schedule": {"always": False, "windows": []}}
    paths = {i.path for i in algo.validate_config(bad)}
    assert {"config.away_after_min", "config.min_people_away", "config.seat_learn_s", "config.severity",
            "config.area", "config.schedule.windows"} <= paths
    assert algo.validate_config({"version": 1}) == []                                    # start with nothing drawn


def test_determinism() -> None:
    frames = office(4, {1: [(100, 300)], 2: [(110, 300)]}, 320)
    a = [(e["kind"], e["ts"]) for e in events(run(frames, {"away_after_min": 1.0})[0])]
    b = [(e["kind"], e["ts"]) for e in events(run(frames, {"away_after_min": 1.0})[0])]
    assert a == b and a


# ------------------------------------------------------------------ 5. real-world robustness
def run_ts(frames_with_ts, cfg=None):
    """Like run(), but each frame carries its own time offset (to simulate stream outages)."""
    algo = VacantSeatsAlgorithm()
    state = algo.create_state("CAM", {"version": 1, **FAST, **(cfg or {})})
    outs = [algo.process(state, {"wall_ts": START + t, "frame_size": [640, 480]}, f) for t, f in frames_with_ts]
    return outs, state, algo


def test_stream_outage_does_not_turn_everyone_away() -> None:
    """Frames stop for 5 min, then resume with everybody still seated: no seat goes away, no alert."""
    cfg = {"away_after_min": 1.0, "min_people_away": 1}
    xs = (0.2, 0.4, 0.6)
    before = [(k, [seated(x, k) for x in xs]) for k in range(60)]
    after = [(360 + k, [seated(x, k) for x in xs]) for k in range(30)]
    outs, state, _ = run_ts(before + after, cfg)
    assert {s.state for s in state.seats.values()} == {"occupied"}
    assert [s["state"] for o in outs[60:] for s in o.overlay["seats"]].count("away") == 0
    assert events(outs) == []


def test_people_really_gone_after_outage_still_go_away() -> None:
    before = [(k, [seated(0.5, k)]) for k in range(60)]
    after = [(360 + k, []) for k in range(30)]
    _, state, _ = run_ts(before + after)
    assert state.seats["SEAT-1"].state == "away"                                         # after the fresh grace period


def standing_with_pose(x: float) -> dict:
    return {"class": "person", "conf": 0.8, "bbox": [x - 0.03, 0.52, x + 0.03, 0.70],
            "feat": {"posture": "standing", "seated": False}}


def test_someone_standing_at_an_empty_seat_does_not_end_the_absence() -> None:
    frames = [[seated(0.5, k)] for k in range(60)] + [[]] * 30 + [[standing_with_pose(0.5)] for _ in range(20)]
    outs, state, _ = run(frames)
    seat = state.seats["SEAT-1"]
    assert seat.state == "away" and seat.since == START + 59                              # still away since 59
    assert outs[-1].overlay["seats"][0]["bbox"][1] == pytest.approx(0.58, abs=0.01)      # seat box not pulled up


def test_changing_the_area_drops_seats_outside_it() -> None:
    algo = VacantSeatsAlgorithm()
    state = algo.create_state("CAM", {"version": 1, **FAST})
    for k in range(30):
        algo.process(state, {"wall_ts": START + k, "frame_size": [640, 480]}, [seated(0.30, k), seated(0.70, k)])
    assert len(state.seats) == 2
    algo.update_config(state, {"version": 1, **FAST, "area": [[0.0, 0.0], [0.45, 0.0], [0.45, 1.0], [0.0, 1.0]]})
    assert len(state.seats) == 1


def test_pose_status_reported_in_metrics() -> None:
    outs, _, _ = run([[seated(0.5, k)] for k in range(3)])
    assert outs[-1].metrics["pose"] == "off"                                              # process() alone: no pose ran
