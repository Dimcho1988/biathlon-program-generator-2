import math

import numpy as np
import pytest

from biathlon import speed_duration, training_curve


def model():
    return speed_duration.Curve((10., 30000.), (10., 10.*3000**-.22))


def group(base, i, residual, t=1050):
    ref = base.speed(t)*3.6
    return {"day": f"2026-11-{i:02}", "activity_ref": f"r{i}", "points": [{
        "start_s": 0, "end_s": t, "duration_s": t, "speed_kmh": ref*(1+residual), "reference_kmh": ref, "status": "CANDIDATE"}]}


@pytest.mark.parametrize("days", [1, 2, 10])
def test_base_and_independent_day_weights(days):
    base = model()
    groups = [group(base, i+1, .08) for i in range(days)]
    r = training_curve.fit(base, groups + groups[:1], [])
    v = training_curve.apply(base, r)
    assert r["days"] == days
    assert v.speed(1050)/base.speed(1050) == pytest.approx(1+.08*days/(10+days))
    for t in (30, 600, 1800, 3000):
        assert v.speed(t) == base.speed(t)


def test_confirmation_short_observations_and_ordinary_training():
    base = model()
    groups = [group(base, i, .1) for i in range(1,4)]
    groups[0]["points"][0]["status"] = "OBSERVATION"
    assert training_curve.fit(base, groups, [{"activity_ref":"r2"},{"day":groups[2]["day"], "source":"MANUAL"}]) is None
    r = training_curve.fit(base, [group(base,1,-.03)], [])
    assert training_curve.apply(base,r) is base


def test_global_trend_preserves_speed_distance_order_and_inverse():
    base = model()
    groups = [group(base,i+1,e,t) for i,(t,e) in enumerate([(30,1.5),(150,.01),(720,.4),(900,-.04),(1050,.09),(1400,.8)])]
    v = training_curve.apply(base, training_curve.fit(base,groups,[]))
    grid = np.geomspace(10,30000,1201)
    assert np.all(np.diff([v.speed(t) for t in grid]) < 0)
    assert np.all(np.diff([v.distance(t) for t in grid]) > 0)
    for t in grid[1:-1:20]:
        assert -1 < v.log_slope(t) < 0
        assert math.isclose(v.inverse(v.speed(t)), t, rel_tol=1e-8)
        assert math.isclose(v.inverse(v.distance(t),distance=True),t,rel_tol=1e-8)


def effort(b, t, r, start=0):
    v = b.speed(t)*3.6
    return {"start_s":start, "end_s":start+t, "duration_s":t, "speed_kmh":v*(1+r),
            "reference_kmh":v, "status":"CANDIDATE"}


def test_exact_nested_windows_cannot_shift_45_minutes_even_after_shape_limit():
    base = model()
    original = [group(base,1,.08,2700),group(base,2,.09,720),group(base,3,.04,3600)]
    extra = {**original[0], "points":[*original[0]["points"],effort(base,2580,.24),effort(base,2640,-.045)]}
    v = training_curve.fit(base,original,[])
    for g in ([extra,*original[1:]], [*original[1:],extra,extra]):
        updated = training_curve.fit(base,g,[])
        evidence = training_curve.Evidence(g,[])
        assert np.allclose(evidence.global_line(),training_curve.Evidence(original,[]).global_line())
        assert training_curve.apply(base,updated).speed(2700) == pytest.approx(training_curve.apply(base,v).speed(2700))


def test_distinct_sessions_and_overlapping_groups_share_one_day():
    b=model()
    points=[effort(b,1200,.08),effort(b,2700,.07),effort(b,1200,.03,start=3000)]
    g=group(b,1,.08)
    g["points"]=points
    e=training_curve.Evidence([g,g,{**g,"activity_ref":"another"}],[])
    x,_,w=e.weighted_representatives()
    assert len(e.clusters)==4 and e.point_count==6
    assert w.sum()==pytest.approx(1.)
    assert sorted(np.round(np.exp(x)))==[1200,1200,1200,1200,2700,2700]



def test_symmetric_log_taper_with_positive_edges_and_zero_outside():
    b=model()
    # Both cutoffs are inside this test curve's domain.
    g=[group(b,i+1,.04,t) for i,t in enumerate([120,120,1800,1800])]
    c=training_curve.apply(b,training_curve.fit(b,g,[]))
    gain=lambda t: c.speed(t)/b.speed(t)-1.
    for d,sign in [(120,-1),(1800,1)]:
        path=[gain(d*1.7**(sign*p)) for p in np.linspace(0,1,65)]
        assert path[0]>0 and path[-1]==pytest.approx(0,abs=1e-13)
        assert np.all(np.diff(path)<=1e-12)
        assert path[32] == pytest.approx(path[0]*.5,abs=2e-4)
        assert gain(d*1.71**sign)==pytest.approx(0,abs=1e-14)
    grid=np.geomspace(10,30000,2049)
    assert np.all(np.diff([c.speed(t) for t in grid])<0)
    assert np.all(np.diff([c.distance(t) for t in grid])>0)


@pytest.mark.parametrize("pairs", [[(720,21)],[(180,24),(1200,20)],[(180,24),(720,21),(1200,20)]])
def test_existing_calibration_and_anchors_are_preserved(pairs):
    tests=[{"duration_s":t,"speed_kmh":v,"source":"MANUAL","day":"2026-09-10"} for t,v in pairs]
    b=speed_duration.with_ten_second_tail(speed_duration.calibrated(tests))
    samples=np.geomspace(10,43516,200)
    before=[b.speed(t) for t in samples]
    c=training_curve.apply(b,training_curve.fit(b,[group(b,1,.08,720)],tests))
    assert np.array_equal(before,[b.speed(t) for t in samples])
    assert [b.speed(t)*3.6 for t,v in pairs]==pytest.approx([v for t,v in pairs])
    assert c.speed(720)>b.speed(720) and c.speed(3000)==b.speed(3000)


def test_inside_range_uses_only_one_line_independent_of_local_density():
    b=model()
    groups=[group(b,i+1,r,t) for i,(r,t) in enumerate([(0.03,120),(0.06,500),(.01,900),(.04,2700)])]
    evidence=training_curve.Evidence(groups,[])
    center, offset, slope=evidence.global_line()
    c=training_curve.apply(b,training_curve.fit(b,groups,[]))
    for t in (120,500,900,2700):
        expected=max(0.,offset+slope*(math.log(t)-center))
        assert c.speed(t)/b.speed(t)-1 == pytest.approx(expected)


def test_reported_reserve_replaces_only_the_selected_observation_at_equal_distance():
    from apps.api import segment_reserve
    b = model()
    g = group(b, 1, .02, 1200)
    p = g["points"][0]
    p["end_s"] = 1260  # downhill seconds excluded from the effort
    g["source_run_key"] = "run"
    entry_key = segment_reserve.key(g["activity_ref"], p)
    entries = {entry_key: {"revision": 2, "payload": {"source_run_key": "run", "reserve_s": 30}}}
    measured_speed = p["speed_kmh"]
    segment_reserve.attach([g], entries, b)
    assert p["estimated_duration_s"] == 1170 and p["duration_s"] == 1200
    assert p["estimated_speed_kmh"] * 1170 == pytest.approx(measured_speed * 1200)
    assert p["speed_kmh"] == measured_speed and p["reserve_revision"] == 2
    r = training_curve.fit(b, [g, g], [], mark_representatives=True)
    assert p["training_representative"] and r["observed_duration_s"] == [1170, 1170]
    assert r["point_count"] == 1 and r["days"] == 1
    expected = (measured_speed * 1200 / 1170 / (b.speed(1170)*3.6)-1)/11
    c = training_curve.apply(b,r)
    assert c.speed(1170)/b.speed(1170) == pytest.approx(1+expected)


@pytest.mark.parametrize("seconds,run,expected", [(0,"new",0),(None,"new",None),(40,"old",None)])
def test_reserve_zero_cleared_and_stale_sources(seconds,run,expected):
    from apps.api import segment_reserve
    b = model()
    g = group(b,1,.04,2700)
    g["source_run_key"] = "new"
    p = g["points"][0]
    entries = {segment_reserve.key(g["activity_ref"],p): {"revision": 3, "payload": {"source_run_key": run, "reserve_s": seconds}}}
    segment_reserve.attach([g],entries,b)
    assert p.get("reserve_s") == expected and p["reserve_revision"] == 3
    c = training_curve.apply(b,training_curve.fit(b,[g],[]))
    assert c.speed(2700)/b.speed(2700) == pytest.approx(1+.04/11)


def test_cap_three_protects_long_exact_points_and_shares_day_weight():
    base = model()
    first = group(base, 1, .04)
    first["points"] = [
        {**group(base, 1, .04, t)["points"][0], "start_s": 10, "end_s": t+10}
        for t in (15, 60, 120, 360, 1200, 2700, 3600)
    ]
    second = group(base, 1, .02, 180)
    second["activity_ref"] = "session-two"
    result = training_curve.fit(base, [first, second], [], mark_representatives=True)
    evidence = training_curve.Evidence([first, second], [])
    assert [p["duration_s"] for p in first["points"] if p.get("training_representative")] == [15, 2700, 3600]
    assert result["point_count"] == 8 and result["fit_point_count"] == 4
    assert result["observed_duration_s"] == [15, 3600]
    assert evidence.weighted_representatives()[2].tolist() == [.25] * 4


def test_cap_selects_log_midpoint_by_recorded_duration():
    base = model()
    activity = group(base, 1, .04)
    activity["points"] = [
        {**group(base, 1, .04, t)["points"][0], "start_s": 10, "end_s": t+10}
        for t in (15, 60, 120, 360, 1200)
    ]
    p = activity["points"][2]
    p.update(estimated_duration_s=75, estimated_speed_kmh=p["speed_kmh"]*120/75,
             estimated_reference_kmh=base.speed(75)*3.6)
    ev = training_curve.Evidence([activity], [], mark_representatives=True)
    assert [p["duration_s"] for p in activity["points"] if p.get("training_representative")] == [15, 120, 1200]
    assert any(math.isclose(math.exp(x), 75) for _, x, _ in ev.samples)


@pytest.mark.parametrize("sport,enabled", [("NordicSki", True), ("RollerSki", True),
    ("RollerSkiing", True), ("Run", True), ("TrailRun", True), ("Ride", False), ("Swim", False)])
def test_training_adjustment_sport_scope(sport, enabled):
    assert training_curve.supports_training_adjustment(sport) is enabled


def test_confirmed_sole_point_has_three_votes_and_shrink_uses_effective_total():
    base = model()
    a, b = group(base, 1, .01, 360), group(base, 2, .05, 360)
    b["points"][0]["regression_confirmed"] = True
    evidence = training_curve.Evidence([a, b], [])
    x, y, w = evidence.weighted_representatives()
    assert w.tolist() == [1., 3.]
    assert evidence.global_line() == pytest.approx((math.log(360), (.01+3*.05)/14, 0))
    result = training_curve.fit(base, [a, b], [])
    assert result["days"] == 2 and result["effective_training_weight"] == 4
    assert result["confirmed_points"] == 1
    assert training_curve.apply(base, result).speed(360)/base.speed(360) == pytest.approx(1+.16/14)


def test_day_bonus_only_goes_to_confirmed_representatives_and_does_not_stack():
    base = model()
    groups = [group(base, 1, .05, t) for t in (60, 360, 720)]
    for i, g in enumerate(groups):
        g["activity_ref"] = "session-" + str(i)
        g["points"][0]["regression_confirmed"] = i != 1
    e = training_curve.Evidence(groups, [])
    assert e.weighted_representatives()[2] == pytest.approx([4/3, 1/3, 4/3])
    groups[1]["points"][0]["regression_confirmed"] = True
    e = training_curve.Evidence(groups, [])
    assert e.weighted_representatives()[2] == pytest.approx([1, 1, 1])
    held_out = training_curve.Evidence(groups, [{"activity_ref": "session-0"}])
    assert held_out.point_count == 2 and all(held_out.confirmed)
    assert held_out.weighted_representatives()[2] == pytest.approx([1.5, 1.5])


def test_weighted_slope_and_intercept_use_the_same_day_weights():
    base = model()
    a, b, c = [group(base, d, y, t) for d, y, t in [(1,.01,60),(2,.07,360),(3,.02,1200)]]
    b["points"][0]["regression_confirmed"] = True
    e = training_curve.Evidence([a, b, c], [])
    x, y, w = e.weighted_representatives()
    assert w.tolist() == [1, 3, 1]
    slope, intercept = np.polyfit(x, y, 1, w=np.sqrt(w))
    center, offset, fitted_slope = e.global_line()
    shrink = 5/15
    assert fitted_slope == pytest.approx(slope*shrink)
    assert offset == pytest.approx((intercept+slope*center)*shrink)


@pytest.mark.parametrize("sport,floor", [("NordicSki",40),("CrossCountrySkiing",40),("Run",15),("TrailRun",15),("RollerSki",0)])
def test_training_floor_is_inclusive_and_rejected_points_are_removed_before_fitting(sport, floor):
    base = model()
    a, b, c = (group(base, i, .04, t) for i, t in enumerate((max(11, floor-1), max(12,floor),60),1))
    c["points"][0].update(regression_confirmed=True, regression_rejected=True)
    assert training_curve.minimum_candidate_duration(sport) == floor
    result = training_curve.fit(base, [a,b,c], [], minimum_duration_s=floor, mark_representatives=True)
    assert result["fit_point_count"] == (1 if floor else 2)
    assert result["confirmed_points"] == 0
    assert result["observed_duration_s"][-1] == max(12,floor)
    assert not c["points"][0].get("training_representative")
    assert c["points"][0]["regression_confirmed"] is True
    c["points"][0]["regression_rejected"] = False
    restored = training_curve.fit(base, [a,b,c], [], minimum_duration_s=floor)
    assert restored["confirmed_points"] == 1
    assert restored["effective_training_weight"] == result["effective_training_weight"]+3
