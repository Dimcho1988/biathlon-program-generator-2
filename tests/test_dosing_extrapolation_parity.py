from copy import deepcopy

import pytest

from apps.api.component_load_context import context_from_speed_view
from biathlon import dosing_curve, hr_speed, method_library, preliminary_capacity, speed_duration, speed_zones, training_curve
from tests.test_dosing_curve import BOUNDS, INDICES


def view_fixture(blended):
    test = {"duration_s": 1050., "speed_kmh": 20.5714285714, "maximal": True, "sport": "Run"}
    tests = [test]
    tuned = speed_duration.with_ten_second_tail(speed_duration.calibrated(tests))
    d, limit = 12., 3600.
    fit = {"observed_duration_s": [d, limit], "log_residual_slope": -.0049888748103,
           "knots": [(10., .03), (d, .03), (limit, .01), (6120., 0.), (tuned.times[-1], 0.)]}
    before = training_curve.apply(tuned, fit)
    published, metadata = training_curve.extrapolate(before, fit, tests)
    fit["extrapolation"] = metadata
    assert all(metadata[key] == "BOUNDED_LOG_EXTRAPOLATION" for key in ("short", "long"))
    prior = preliminary_capacity.build(BOUNDS, 205, INDICES, total_weekly_minutes=240)
    dose = dosing_curve.describe(prior["curve"] if blended else None, published, tests,
                                 BOUNDS, 205, INDICES, prior["anchors"])
    assert (dose["status"] == "AVAILABLE") == blended
    curve = dosing_curve.Curve(prior["curve"], published) if blended else published
    # Check the load service's actual inversion path with a controlled, known
    # Z1 reference in the extrapolated range, not an assumed real zone threshold.
    predictor = hr_speed.ZonalPredictor(published, BOUNDS, 205, INDICES)
    hr = predictor.summary()
    active_hr = dose["hr_model"] if blended else hr
    next(z for z in active_hr["zones"] if z["zone"] == "Z1")["speed_kmh"] = curve.speed(10800.) * 3.6
    view = {"status": "CALIBRATED", "sport": "Run", "training_adjustment": fit,
            "tests": [{"entry_key": "test", "payload": test}], "active_test_keys": ["test"],
            "dosing_model": dose, "hr_model": hr,
            "speed_zones": speed_zones.build(published, predictor, tests),
            "preliminary_capacity": preliminary_capacity.summary(prior)}
    return view, before, curve


@pytest.mark.parametrize("blended", [False, True])
def test_published_and_working_curve_match_through_dosing_recipe_and_inverse(blended):
    view, before, expected = view_fixture(blended)
    selected, _, _ = dosing_curve.selected(view)
    assert selected.speed(360.) == pytest.approx(expected.speed(360.), rel=1e-13)
    for t in (10., 360., 10800.):
        assert selected.speed(t) == pytest.approx(expected.speed(t), rel=1e-13)
        assert selected.inverse(expected.distance(t), distance=True) == pytest.approx(t)
    context = context_from_speed_view(view)
    assert context["minutes"]["Z1"] == pytest.approx(180.)
    record = next(row for row in method_library.entries() if row["id"] == "AO38")
    result = method_library.resolve(record, {"actual_sport": "Run", "discipline": "marathon"},
                                    view, phase="SPECIAL_PREPARATION")
    assert result["status"] == "READY", (result["status"], result.get("reason"))
    anchor = result["segments"][-1]["anchor"]
    seconds = expected.inverse(42195, distance=True)
    assert seconds > 3600
    assert anchor["duration_seconds"] == pytest.approx(seconds)
    assert anchor["speed_kmh"] == pytest.approx(expected.speed(seconds)*3.6)

    legacy = deepcopy(view)
    del legacy["training_adjustment"]["extrapolation"]
    old, _, _ = dosing_curve.selected(legacy)
    old_perf = old.test_curve if blended else old
    assert old_perf.speed(10800.) == pytest.approx(before.speed(10800.), rel=1e-13)


def test_index_only_preserves_single_source_and_no_anchor_fallback():
    view, _, _ = view_fixture(True)
    view.update(status="PRELIMINARY", active_test_keys=[], dosing_model={"status": "UNAVAILABLE"})
    fit = view["training_adjustment"]
    prior = preliminary_capacity.curve_from_summary(view["preliminary_capacity"])
    base = speed_duration.with_ten_second_tail(prior)
    # Use knots on the index-only curve's own domain.
    fit["knots"] = [(base.times[0], .01), (3600., .01), (base.times[-1], 0.)]
    legacy = training_curve.apply(base, fit)
    expected, fit["extrapolation"] = training_curve.extrapolate(legacy, fit, [])
    selected, tests, source = dosing_curve.selected(view)
    assert source == "INDIVIDUAL_PRIOR_CURVE" and tests == []
    assert fit["extrapolation"]["long"] == "NO_CONFIRMED_ANCHOR"
    assert selected.speed(10800.) == pytest.approx(expected.speed(10800.))
