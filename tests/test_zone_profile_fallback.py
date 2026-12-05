from copy import deepcopy
import json

import pytest

from biathlon import dosing_curve, preliminary_capacity, speed_duration, zone_profile


BOUNDS = (90, 144, 158, 178, 188, 200)
TESTS = [{"duration_s": t, "speed_kmh": v, "maximal": True,
          "comparable": True, "source": "MANUAL", "test_mode": "STRICT"}
         for t, v in ((180., 23.), (720., 19.2))]


def curve():
    return speed_duration.with_ten_second_tail(speed_duration.calibrated(TESTS))


def pair(value):
    return {"index": value, "count": 2, "seconds": 900}


def conflicting():
    return {"Z1": pair(3), "Z2": pair(10), "GENERAL": pair(100)}


@pytest.mark.parametrize("sport", ["Run", "NordicSki", "Ride"])
def test_indices_cannot_rescale_the_selected_curve_twice(sport):
    indices = conflicting()
    original = deepcopy(indices)
    p = zone_profile.build(curve(), BOUNDS, 200, indices, tests=TESTS, sport=sport)
    cs = speed_duration.prescription_critical_speed(TESTS, curve(), prefer_curve=True)["speed_kmh"]
    assert p == zone_profile.build(curve(), BOUNDS, 200, {}, tests=TESTS, sport=sport)
    assert p["cs_kmh"] == pytest.approx(cs)
    assert all(z["boundary_source"] == zone_profile.MAPPING_SOURCE for z in p["zones"][:4])
    assert p["zones"][-1]["boundary_source"] == "V10_BOUNDARY"
    for percent, fraction in [(65, .60641), (79, .82739), (85, .93336), (88, .97551),
                              (90, 1.), (92, 1.02449), (94, 1.04897), (98, 1.09795)]:
        speed = zone_profile.speed_for_hr(p, 2*percent)
        assert speed == pytest.approx(cs*fraction, rel=2e-5)
        assert zone_profile.hr_for_speed(p, speed) == pytest.approx(2*percent)
    with pytest.raises(ValueError):
        zone_profile.hr_for_speed(p, p["v10"]["speed_kmh"])
    assert indices == original


def test_same_physiological_point_has_same_zone_and_q_in_both_coordinates():
    from biathlon import speed_equivalence
    p = zone_profile.build(curve(), BOUNDS, 200, tests=TESTS)
    params = speed_equivalence.prepare(p)
    for h in (138, 148, 171, 180, 187, 192, 196):
        speed = zone_profile.speed_for_hr(p, h)
        by_hr = speed_equivalence.evaluate_hr(params, h, bounds=BOUNDS)
        by_speed = speed_equivalence.evaluate(params, speed)
        assert by_speed["zone"] == by_hr["zone"]
        assert by_speed["coefficient"] == pytest.approx(by_hr["coefficient"])


def test_hr_without_an_absolute_curve_cannot_set_pace():
    assert zone_profile.build(None, BOUNDS, 200)["reason"] == "ABSOLUTE_SPEED_EVIDENCE_REQUIRED"


def test_invalid_sprint_cannot_change_the_accounting_ceiling():
    invalid = {"duration_s": 10, "speed_kmh": 70, "maximal": True, "comparable": False, "source": "MANUAL"}
    profile = zone_profile.build(curve(), BOUNDS, 200, tests=[invalid])
    assert profile["accepted_test_count"] == 0
    assert profile["v10"]["speed_kmh"] == pytest.approx(curve().speed(10)*3.6)


@pytest.mark.parametrize("bounds,hrmax", [(None, 200), ([90, None], 200),
    ([90, "bad"], 200), (BOUNDS, "bad"), (BOUNDS, float("nan")),
    ((False, 144, 158, 178, 188, 200), 200)])
def test_malformed_hr_inputs_return_unavailable(bounds, hrmax):
    profile = zone_profile.build(curve(), bounds, hrmax, tests=TESTS)
    assert profile["status"] == "UNAVAILABLE"
    assert profile["reason"] == "HR_PROFILE_REQUIRED"
    json.dumps(profile, allow_nan=False)
