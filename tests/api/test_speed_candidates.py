from types import SimpleNamespace

import pytest

from apps.api.speed_candidates import offers, summarize


def rows(speeds):
    return [{"elapsed_s": t, "dt_s": 1, "speed_raw_kmh": v, "vflat_b65_kmh": v,
             "grade_smoothed_pct": 0} for t, v in enumerate(speeds, 1)]


def catalog(points, sport="Run", laps=()):
    activity = {"sport": sport, "activity_ref": "act_"+"a"*32, "local_date": "2026-12-01",
                "latest_shadow_run_key": "key", "intervals": list(laps)}
    summary = summarize({"speed_test_series": points}, activity)
    activity["speed_candidate_summary"] = {**summary, "run_key": "key"}
    return activity


def duration(activity, t):
    return next(p for p in activity["speed_candidate_summary"]["points"] if p["duration_s"] == t)


def selected(activity, t):
    curve = SimpleNamespace(speed=lambda sec: (20 if sec == t else 200) / 3.6)
    result = offers([activity], activity["sport"], curve)
    return result[0]["points"][0] if result else None


def test_isolated_short_burst_and_one_continuous_effort_are_observations():
    for n in (20, 90):
        activity = catalog(rows([8]*30+[22]*n+[8]*30))
        assert selected(activity, 20)["status"] == "OBSERVATION"


def test_repeat_must_be_separate_and_reach_threshold_itself():
    for second, status in ((19, "CANDIDATE"), (18.9, "OBSERVATION")):
        activity = catalog(rows([22]*20+[8]*12+[second]*20))
        point = selected(activity, 20)
        assert point["status"] == status
        assert point["repeat"]["start_s"] == 32
        assert point["repeat"]["speed_kmh"] == pytest.approx(second)


@pytest.mark.parametrize("sport,missing,eligible", [("Run",3,True),("Run",4,False),
                                                     ("RollerSki",8,True),("NordicSki",9,False)])
def test_coverage_boundary_and_actual_lap(sport, missing, eligible):
    stream = rows([19]*100)
    for p in stream[20:20+missing]:
        p["exclusion_reason"] = "INVALID"
    lap = {"start_time_s": 0, "end_time_s": 100}
    a = catalog(stream,sport,[lap])
    result = selected(a,100)
    assert bool(result) is eligible
    if result:
        assert result["coverage_percent"] == 100-missing


def test_ski_descent_clock_and_long_relay_gap():
    stream = rows([20]*40+[38]*15+[20]*40+[0]*60+[21]*40)
    for p in stream[40:55]:
        p["grade_smoothed_pct"] = -5
    lap = {"start_time_s": 0,"end_time_s": 95}
    a = catalog(stream,"NordicSki",[lap])
    p = duration(a,80)
    assert (p["start_s"],p["end_s"],p["speed_kmh"]) == (0,95,20)
    assert all(not (p["start_s"] < 95 and p["end_s"] > 155) for p in a["speed_candidate_summary"]["points"])
    assert duration(catalog(stream,"Run",[lap]),95)["speed_kmh"] > 20


def test_sixty_seconds_of_unknown_data_splits_and_later_repetition_counts():
    stream = rows([20]*30+[20]*60+[22]*30)
    for row in stream[30:90]:
        row["dt_s"] = 0
    a = catalog(stream)
    assert selected(a,30)["status"] == "CANDIDATE"
    assert selected(a,60) is None
    a["latest_shadow_run_key"] = "updated"
    assert selected(a,30) is None


def test_repeated_equal_speed_ties_are_stable_and_no_cross_sport_comparison():
    a = catalog(rows([20]*20+[0]*10+[20]*20))
    p = selected(a,20)
    assert (p["start_s"],p["repeat"]["start_s"]) == (0,30)
    assert offers([a], "NordicSki", SimpleNamespace(speed=lambda _: 1)) == []
