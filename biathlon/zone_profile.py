"""Sport-specific CS scales one bidirectional coaching reference for HR and speed.

The percentages use the agreed reference V50/V6 shape normalized at 90% HRmax.
The starting floor and the ten-second ceiling bound accounting. V10 is not a
heart-rate observation. Callers supply HR in the common reference frame.
"""
from bisect import bisect_right
from collections.abc import Mapping
from hashlib import sha256
import json
import math

VERSION = "common-zone-profile-v3-normative-cs"
HR_PERCENTAGES = (45., 72., 79., 89., 94., 100.)
MAPPING_SOURCE = "NORMATIVE_HRMAX_CS"
HR_KNOTS = (45., 72., 79., 86., 90., 98.)
CS_FRACTIONS = (.21958974037909856, .7418000062607578, .8273923146754606,
                .9510256490522535, 1., 1.0979487018954928)
ZONES = tuple(f"Z{i}" for i in range(1, 6))


def positive(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) and value > 0


def _accepted_tests(tests, sport):
    """Retain real, comparable measurements; declarations alone are not evidence."""
    generated_sources = {"MODEL", "MODEL_GENERATED", "GENERATED", "ESTIMATED", "REFERENCE"}
    return tuple(t for t in (tests or ()) if isinstance(t, Mapping)
                 and t.get("maximal") is True and t.get("comparable") is True
                 and t.get("sport", sport) == sport
                 and t.get("enabled") is not False and t.get("is_maximal_test") is not False
                 and t.get("test_mode", "STRICT") == "STRICT"
                 and str(t.get("source", "")).upper() not in generated_sources
                 and str(t.get("kind", "")).upper() not in {"ESTIMATE", "MODEL_POINT"}
                 and not t.get("generated") and not t.get("is_estimated")
                 and positive(t.get("duration_s")) and positive(t.get("speed_kmh")))


def _ordered(speeds):
    return all(positive(v) for v in speeds) and all(a < b for a, b in zip(speeds, speeds[1:]))


def interpolate(x, xs, ys):
    if not math.isfinite(x) or x < xs[0] or x > xs[-1]:
        raise ValueError("Outside paired profile")
    i = min(len(xs)-2, max(0, bisect_right(xs, x)-1))
    return ys[i] + (x-xs[i])/(xs[i+1]-xs[i])*(ys[i+1]-ys[i])


def build(curve, bounds, hrmax, indices=None, *, sport="Run", tests=()):
    from .sport_heart_rate import policy
    from .speed_duration import prescription_critical_speed
    from .speed_zones import v10_anchor

    try:
        raw = tuple(bounds)
        valid = (len(raw) == 6 and positive(hrmax) and _ordered(raw) and raw[-1] <= hrmax)
    except TypeError:
        valid = False
    bounds = list(map(float, raw)) if valid else []
    result = {"version": VERSION, "status": "UNAVAILABLE", "sport": sport, "zones": [],
              "basis": MAPPING_SOURCE, "reference_bounds_bpm": bounds,
              "reference_hrmax_bpm": hrmax if positive(hrmax) else None,
              "speed_role": "FLAT_EQUIVALENT", "is_measured_hr": False, "calibration_eligible": False,
              "hr_policy": policy(sport, bounds, hrmax if positive(hrmax) else None), "v10": None}
    if not valid:
        return {**result, "reason": "HR_PROFILE_REQUIRED"}
    if curve is None:
        return {**result, "reason": "ABSOLUTE_SPEED_EVIDENCE_REQUIRED"}
    tests = _accepted_tests(tests, sport) if isinstance(tests, (list, tuple)) else ()
    try:
        cs = prescription_critical_speed(tests, curve, prefer_curve=True)["speed_kmh"]
        v50, v6 = (curve.speed(t)*3.6 for t in (3000., 360.))
    except (ValueError, ArithmeticError):
        return {**result, "reason": "WORKING_CURVE_CS_UNAVAILABLE"}
    v10 = v10_anchor(curve, tests)
    result.update(v10=v10, cs_kmh=cs, cs_source="CURRENT_CURVE_V3_V12")
    pulse = [p*hrmax/100 for p in HR_KNOTS]
    speed = [r*cs for r in CS_FRACTIONS]
    # Manual/rounded HR floors may be below 45%. They include resting work
    # for accounting only; the physiological conversion starts at 45%.
    try:
        edges = [interpolate(max(bounds[0], pulse[0]), pulse, speed),
                 *[interpolate(h, pulse, speed) for h in bounds[1:5]], v10.get("speed_kmh")]
    except ValueError:
        return {**result, "reason": "HR_EDGE_OUTSIDE_NORMATIVE_RANGE"}
    if not _ordered(edges):
        return {**result, "reason": "CONFLICTING_SPEED_ANCHORS"}
    rows = []
    for i, zone in enumerate(ZONES):
        source = MAPPING_SOURCE if i < 4 else "V10_BOUNDARY"
        rows.append({"zone": zone, "low_kmh": edges[i], "high_kmh": edges[i+1],
                     "source": source, "boundary_source": source,
                     "low_reference_hr_bpm": bounds[i], "high_reference_hr_bpm": bounds[i+1],
                     "upper_reference_duration_s": 10. if i == 4 else None})
    result.update(status="AVAILABLE", reason=None, zones=rows, bounds_kmh=edges,
                  mapping_hr_bpm=pulse, mapping_speed_kmh=speed, v6_kmh=v6, v50_kmh=v50,
                  rest_threshold_kmh=edges[0], supported_low_kmh=edges[0],
                  supported_z5_high_kmh=edges[-1], supported_z5_high_basis="V10",
                  accepted_test_count=len(tests))
    result["parameters_version"] = sha256(json.dumps(result, sort_keys=True, allow_nan=False,
                                                      separators=(",", ":")).encode()).hexdigest()
    return result


def speed_for_hr(profile, reference_hr):
    if profile.get("status") != "AVAILABLE" or profile.get("version") != VERSION:
        raise ValueError("Current normative profile required")
    return interpolate(reference_hr, profile["mapping_hr_bpm"], profile["mapping_speed_kmh"])


def hr_for_speed(profile, speed):
    if profile.get("status") != "AVAILABLE" or profile.get("version") != VERSION:
        raise ValueError("Current normative profile required")
    return interpolate(speed, profile["mapping_speed_kmh"], profile["mapping_hr_bpm"])
