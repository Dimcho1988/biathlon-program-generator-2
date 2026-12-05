import math

import numpy as np
import pytest

from biathlon import speed_duration, training_curve


TEST = {"duration_s": 1050, "speed_kmh": 20.571428571428573, "maximal": True, "test_mode": "STRICT"}


def test_published_trend_is_continued_only_outside_support():
    ideal = speed_duration.with_ten_second_tail(speed_duration.calibrated([TEST]))
    left, right = 12, 3600
    prior = training_curve.Curve(ideal, {"knots": [(10,0.03),(left,0.03),(right,0.01),(6120,0),(43516,0)]})
    params = {"observed_duration_s": [left,right], "log_residual_slope": -.00498887481}
    candidate, info = training_curve.extrapolate(prior, params, [TEST])
    assert info == {"corridor_fraction":.05,"short":"BOUNDED_LOG_EXTRAPOLATION","long":"BOUNDED_LOG_EXTRAPOLATION"}
    g = np.unique(np.r_[np.geomspace(10,43516,10000),left,right])
    actual = np.array([candidate.speed(t) for t in g])
    norm = np.array([ideal.speed(t) for t in g])
    support = (g>=left)&(g<=right)
    assert np.array_equal(actual[support], [prior.speed(t) for t in g[support]])
    assert np.max(np.abs((actual/norm-1)[~support])) <= .05+1e-12
    assert np.all(np.diff(actual)<0) and np.all(np.diff(actual*g)>0)
    for t in (10, 7200, 43200):
        edge = left if t<left else right
        assert candidate.speed(t)/ideal.speed(t)-1 == pytest.approx(
            prior.speed(edge)/ideal.speed(edge)-1+params["log_residual_slope"]*math.log(t/edge))
        assert candidate.inverse(candidate.distance(t), distance=True) == pytest.approx(t)
    assert candidate.speed(43200) < ideal.speed(43200)  # Signed continuation, not uplift-only.


def test_bounds_saturate_and_preserve_unsupported_joins():
    ideal = speed_duration.with_ten_second_tail(speed_duration.calibrated([TEST]))
    for slope, expected in [(-.02, -.05), (.02, .05)]:
        assert training_curve._BoundedTail(ideal, 12, ideal.speed(12), slope).evaluate(43516) == pytest.approx((expected,0.,True))
    prior = training_curve.Curve(ideal, {"knots":[(10,0),(12,.08),(3600,.01),(43516,0)]})
    params = {"observed_duration_s":[12,3600],"log_residual_slope":-.004}
    candidate, info = training_curve.extrapolate(prior,params,[TEST])
    assert info["short"]=="JOIN_OUTSIDE_CORRIDOR" and candidate.speed(10)==prior.speed(10)
    unchanged, info = training_curve.extrapolate(prior,params,[])
    assert unchanged is prior and info["long"]=="NO_CONFIRMED_ANCHOR"


def test_does_not_shift_a_confirmed_anchor_that_is_outside_support():
    ideal = speed_duration.with_ten_second_tail(speed_duration.calibrated([TEST]))
    params={"observed_duration_s":[12,600],"log_residual_slope":-.005}
    fitted, info=training_curve.extrapolate(ideal,params,[TEST])
    assert info["long"] == "PRESERVE_TEST"
    assert fitted.speed(TEST["duration_s"]) == ideal.speed(TEST["duration_s"])
