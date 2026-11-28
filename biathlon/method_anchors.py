"""Canonical prescription anchors; no power-to-speed or HR-percentage conversion.

The source catalogue and scheduler share this resolver. Native coach methods
keep their actual effort definition instead of acquiring a source-study name.
"""
from copy import deepcopy
import math
import re

from . import speed_duration

VERSION = "method-anchors-v3-v50-threshold"


def _positive(value):
    return (isinstance(value, (int, float)) and not isinstance(value, bool)
            and math.isfinite(value) and value > 0)


def primary_distance(profile):
    text = str(profile.get("discipline") or "").strip().lower()
    if text in {"marathon", "маратон"}:
        return 42195.
    if text in {"half marathon", "half-marathon", "полумаратон"}:
        return 21097.5
    if re.search(r"\d\s*[xх×*]\s*\d", text):
        return None
    matches = list(re.finditer(r"(?<![\w.,+\-])([0-9]+(?:[.,][0-9]+)?)\s*(km|км|m|м)(?!\w)", text))
    if len(matches) != 1:
        return None
    m = matches[0]
    if re.search(r"\d", text[:m.start()] + text[m.end():]):
        return None
    value = float(m[1].replace(",", ".")) * (1000 if m[2] in {"km", "км"} else 1)
    return value if 0 < value <= 1e6 else None


def resolve_speed(spec, profile, view, curve, tests):
    kind = spec.get("type")
    result = deepcopy(spec)
    heuristic = (view or {}).get("status") == "INITIAL_HEURISTIC"
    if heuristic:
        result.update(speed_role="RAW_MOVING_SPEED", initial_heuristic=True,
                      calibration_source="INITIAL_HEURISTIC", calibration_eligible=False)
    if kind in {"CV", "CS", "AnT", "ANT"}:
        # A measured/manual threshold belongs to the athlete; a model estimate
        # must never overwrite it. The estimate is only a prescription anchor.
        actual_sport = profile.get("actual_sport") or profile.get("sport")
        threshold = next((item for item in profile.get("ant_references", [])
                          if item.get("sport") == actual_sport and item.get("source") in {"MEASURED", "MANUAL"}), {})
        if kind in {"AnT", "ANT"} and _positive(threshold.get("speed_kmh")):
            if heuristic and threshold.get("speed_role") != "RAW_MOVING_SPEED":
                raise ValueError("THRESHOLD_SPEED_FRAME_REQUIRED")
            return {**result, **deepcopy(threshold), "type": kind,
                    "is_estimate": threshold.get("source") not in {"MEASURED", "MANUAL"},
                    "source": threshold.get("source", "EXPLICIT_ATHLETE_REFERENCE")}
        allow_model = (profile.get("planning_controls") or {}).get("capacity_policy", "MODEL_WITH_PRIOR") == "MODEL_WITH_PRIOR"
        if kind in {"AnT", "ANT"}:
            durations = [t["duration_s"] for t in tests if _positive(t.get("duration_s"))]
            if not allow_model and (not durations or not min(durations) <= 3000. <= max(durations)):
                raise ValueError("OUTSIDE_OBSERVED_CAPACITY_SUPPORT")
            velocity = curve.speed(3000.) * 3.6
            result.update(source="INITIAL_HEURISTIC_THRESHOLD" if heuristic else "V_3000_SECONDS_WORKING_ESTIMATE",
                          duration_seconds=3000., is_measured_lactate_threshold=False,
                          label="AnT · работна оценка V(50 мин)")
        else:
            descriptor = speed_duration.prescription_critical_speed(
                tests, curve, allow_model_estimate=allow_model, prefer_curve=True)
            velocity = descriptor["speed_kmh"]
            result["evidence"] = descriptor
    elif kind in {"MAS", "V5", "V6", "V_DURATION", "RACE_DURATION"}:
        seconds = {"MAS": 360., "V5": 300., "V6": 360.}.get(kind, spec.get("duration_seconds"))
        if not _positive(seconds):
            raise ValueError("RACE_DURATION_REQUIRED")
        velocity = curve.speed(seconds) * 3.6
        result["duration_seconds"] = seconds
        if kind == "MAS":
            result.update(source="V_360_SECONDS_WORKING_ESTIMATE", is_laboratory_measurement=False,
                          label="MAS · работна оценка V(6 мин)")
    elif kind in {"RACE_DISTANCE", "PRIMARY_RACE"}:
        distance = spec.get("distance_m") or primary_distance(profile)
        if _positive(distance):
            seconds = curve.inverse(distance, distance=True)
            velocity = curve.speed(seconds) * 3.6
            result.update(distance_m=distance, duration_seconds=seconds,
                          inverse_equation="distance_m = duration_seconds * speed_m_per_second")
        elif _positive(profile.get("race_duration_min")):
            seconds = profile["race_duration_min"] * 60
            velocity = curve.speed(seconds) * 3.6
            result.update(duration_seconds=seconds, evidence="PROFILE_RACE_DURATION_ON_CURRENT_CURVE")
        else:
            raise ValueError("PRIMARY_RACE_DISTANCE_OR_DURATION_REQUIRED")
        result["discipline"] = profile.get("discipline")
    else:
        raise ValueError("UNSUPPORTED_OR_NON_SPEED_ANCHOR")
    if not _positive(velocity):
        raise ValueError("INVALID_ANCHOR_SPEED")
    return {**result, "speed_kmh": velocity, "is_estimate": True}


def definition(method):
    """Declare a native card's effort before a personal capacity is resolved."""
    if method["zone"] == "STR":
        return {"type": "STRENGTH_PROFILE", "method_id": method["id"],
                "basis": "WHOLE_SETS_REPETITIONS_RESERVE_AND_INTERNAL_RESTS"}
    interval = method.get("interval_template") or method.get("interval_profile") or {}
    if interval.get("anchor") and interval.get("speed_time_duration_ratio") is None:
        return {**deepcopy(interval["anchor"]), "speed_multiplier": interval.get("speed_multiplier", 1.),
                "source": "EXPLICIT_COACH_ANCHOR_ON_WORKING_CURVE"}
    if interval.get("speed_time_duration_ratio") is not None:
        duration = interval["work_seconds"]*interval["speed_time_duration_ratio"]
        if not _positive(duration):
            return {"type": "UNRESOLVED", "reason": "UNSUPPORTED_EFFORT_DURATION"}
        return {"type": "V_DURATION", "duration_seconds": duration,
                "source": "EXPERT_REPETITION_DURATION_COEFFICIENT_ON_CURVE"}
    if interval.get("target_speed_kmh") is not None:
        return {"type": "INDIVIDUAL_SPEED", "speed_kmh": interval["target_speed_kmh"],
                "source": "EXPLICIT_COACH_SPEED"}
    if method.get("structure") == "METABOLIC_INTERVALS":
        return {"type": "COACH_EFFORT", "method_id": method["id"], "source": "INDIVIDUAL_COACH_ASSESSMENT"}
    if method.get("structure") == "MODEL_INTERVALS" and method["zone"] == "Z5":
        return {"type": "INDIVIDUAL_ZONE", "zone": "Z5", "source": "ACTIVE_TEST_OR_ABOVE_ZONE_BOUNDARY_CURVE_CAPACITY"}
    return {"type": "HR_ZONE_POSITION", "zone": method["zone"], "position": method.get("position")}


def describe(method, capacity):
    """Freeze the effort actually used, without changing its definition.

    The resolved capacity remains authoritative for dose and model provenance;
    this small descriptor identifies the anchor, rather than duplicating it.
    """
    if method.get("combined_methods"):
        return {"type": "COMBINED", "parts": [
            {"method_id": part["id"], "zone": part["zone"], "anchor": cap["effort_anchor"]}
            for part, cap in zip(method["combined_methods"], capacity["combined_capacities"])]}
    resolution = (method.get("method_library") or {}).get("resolution") or {}
    if resolution:
        parts = [{"zone": s["zone"], "kind": s["kind"], "anchor": deepcopy(s["anchor"])}
                 for s in resolution.get("segments", []) if s.get("anchor")]
        return {"type": "SOURCE_RECIPE", "parts": parts,
                "anchor": deepcopy(resolution.get("anchor")),
                "standard_work_seconds": resolution.get("standard_work_seconds")}
    if method["zone"] == "STR":
        return definition(method)
    if capacity.get("curve_anchor"):
        return deepcopy(capacity["curve_anchor"])
    reference = capacity.get("capacity_reference")
    if capacity.get("target_hr_bpm") is not None:
        return {"type": "HR_ZONE_POSITION", "zone": method["zone"],
                "position": method.get("position"),
                "working_bounds_bpm": deepcopy(capacity.get("target_zone_working_bounds_bpm")),
                "target_hr_bpm": capacity["target_hr_bpm"]}
    if reference in {"EXPERT_REPETITION_DURATION_COEFFICIENT_ON_CURVE", "ACTIVE_MAXIMAL_TEST_DURATION"}:
        return {"type": "V_DURATION", "duration_seconds": capacity["capacity_minutes"]*60,
                "source": reference, "speed_kmh": capacity.get("target_speed_kmh")}
    if capacity.get("target_speed_kmh") is not None:
        return {"type": "INDIVIDUAL_SPEED", "speed_kmh": capacity["target_speed_kmh"],
                "source": reference, "speed_role": capacity.get("speed_role")}
    return {"type": "COACH_EFFORT", "method_id": method["id"],
            "source": capacity["capacity_source"], "is_estimate": True}


def bind_native(method, profile, view, *, selection=None):
    """Resolve a native speed recipe before the planner allocates by zone.

    The protocol selects effort; the accounting profile classifies that
    effort. A nominal Z4 label must never clip V5 into a slower HR band.
    """
    interval = method.get("interval_template") or method.get("interval_profile") or {}
    if (not interval.get("anchor") or interval.get("speed_time_duration_ratio") is not None
            or method.get("race_specific")):
        return deepcopy(method)
    from . import dosing_curve, speed_zones
    curve, tests, _ = selection if selection is not None else dosing_curve.selected(view)
    if curve is None:
        return None
    anchor = resolve_speed(interval["anchor"], profile, view, curve, tests)
    multiplier = interval.get("speed_multiplier", 1.)
    if not _positive(multiplier):
        raise ValueError("INVALID_NATIVE_SPEED_MULTIPLIER")
    speed = anchor["speed_kmh"] * multiplier
    zones = dosing_curve.selected_zones(view, curve, tests,
        sport=profile.get("actual_sport") or profile.get("sport"))
    zone = speed_zones.classify(zones, speed)
    if zone is None:
        return None
    result = deepcopy(method)
    original = result.get("protocol_zone", result["zone"])
    result.update(zone=zone, protocol_zone=original)
    result["title"] = result["title"].replace(method["zone"], zone)
    for key in ("interval_template", "interval_profile"):
        if result.get(key):
            result[key].update(zone=zone, protocol_zone=original)
    if zone != method["zone"]:
        result.pop("method_family", None)
    return result


