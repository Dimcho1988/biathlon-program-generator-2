import math

import numpy as np
import pytest

from biathlon import speed_duration, training_curve


def model():
    return speed_duration.Curve((10., 30000.), (10., 10.*3000**-.22))


def group(base, i, residual, t=1050):
    ref = base.speed(t)*3.6
    return {"day": f"2026-11-{i:02}", "activity_ref": f"r{i}", "points": [{
        "duration_s": t, "speed_kmh": ref*(1+residual), "reference_kmh": ref, "status": "CANDIDATE"}]}


@pytest.mark.parametrize("days", [1, 2, 10])
def test_local_weights_and_independent_days(days):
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


def test_local_trends_preserve_speed_distance_order_and_inverse():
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
