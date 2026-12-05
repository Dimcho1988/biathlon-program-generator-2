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


def test_nested_offers_only_expand_for_nordicski_and_keep_quality_gate():
    curve = SimpleNamespace(speed=lambda sec: 20/3.6)
    points = [{"duration_s":t, "start_s":0, "end_s":t, "speed_kmh":v,
               "measured_duration_s":t} for t,v in ((1200,22),(2700,20.5),(2700,20.5),(3600,18.9))]
    from apps.api.speed_candidates import VERSION
    for sport, expected in (("NordicSki",[1200,2700]),("RollerSki",[1200]),("Run",[1200])):
        row={"sport":sport,"activity_ref":"one","local_date":"2026-12-03","latest_shadow_run_key":"active",
             "speed_candidate_summary":{"run_key":"active","version":VERSION,"sport":sport,"points":points}}
        result=offers([row],sport,curve)
        assert sorted(p["duration_s"] for p in result[0]["points"])==expected


def test_reserve_write_requires_current_selected_segment_and_valid_time(monkeypatch):
    from fastapi import HTTPException
    from pydantic import ValidationError
    from apps.api import model_service, segment_reserve
    p = {"start_s": 0, "end_s": 2720, "duration_s": 2700, "speed_kmh": 20}
    ref, source = "act_"+"a"*32, "b"*64
    args = dict(activity_ref=ref,start_s=0,end_s=2720,duration_s=2700,expected_source_run_key=source,expected_revision=0)
    with pytest.raises(ValidationError):
        segment_reserve.SegmentReserveInput(**args,reserve_s=2691)
    groups = [{"activity_ref":ref,"source_run_key":source,"points":[p]}]
    monkeypatch.setattr(model_service,"speed_view",lambda *a, **k: {"candidate_activities":groups})
    body=segment_reserve.SegmentReserveInput(**args,reserve_s=90)
    with pytest.raises(HTTPException) as exc:
        segment_reserve.save(None,"alias",body,"actor")
    assert exc.value.status_code == 409
    p["training_representative"] = True
    requests = []
    def write(method, path, *, json):
        requests.append(json)
        return {"saved":True,"revision":1}
    repository = SimpleNamespace(_json=lambda result:result, _request=write)
    assert segment_reserve.save(repository,"alias",body,"actor")["revision"] == 1
    assert requests[0]["p_payload"]["measured_speed_kmh"] == 20
    assert requests[0]["p_payload"]["reserve_s"] == 90


def test_snow_ski_scans_exact_forty_second_window_without_a_lap():
    stream = rows([8]*20+[26]*40+[8]*20)
    p = duration(catalog(stream, "NordicSki"), 40)
    assert (p["start_s"],p["end_s"],p["speed_kmh"]) == (20,60,26)
    assert selected(catalog(stream, "CrossCountrySkiing"),40)["status"] == "CANDIDATE"
    assert selected(catalog(stream, "RollerSki"),40) is None


def test_running_fifteen_seconds_keeps_independent_repeat_rule():
    assert selected(catalog(rows([22]*40)),15)["status"] == "OBSERVATION"
    repeated = selected(catalog(rows([22]*15+[8]*12+[21]*15)),15)
    assert repeated["status"] == "CANDIDATE" and repeated["repeat"]["start_s"] == 27
