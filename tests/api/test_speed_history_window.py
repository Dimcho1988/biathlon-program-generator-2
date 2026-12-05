"""Regression checks for stale or incompatible inputs to both HR directions."""
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from uuid import UUID

import pytest
from fastapi import HTTPException

from apps.api import model_service as service
from apps.api.activity_shadow_pipeline import activity_shadow_configuration_fingerprint
from apps.api.model_schemas import SpeedTestInput
from apps.api.trainability import MODEL_VERSION, SCHEMA_VERSION
from apps.api.trainability_history import admit_activities
from biathlon.speed_duration import calibrated
from vflat_b65.running import MODEL_VERSION as VF_VERSION, CONFIG_VERSION as VF_CONFIG
from vflat_b65.sports import speed_model_versions


NOW = datetime(2026, 9, 19, 12, tzinfo=timezone.utc)
BOUNDS = (100, 125, 145, 160, 175, 190)
KEY = activity_shadow_configuration_fingerprint(BOUNDS, 190, sport="Run")
REF = "act_" + "1" * 32
ACTOR = UUID("11111111-1111-4111-8111-111111111111")


def index(value=5., seconds=600):
    def band(name):
        return {"name": name, "valid": True, "index": value, "hr_seconds": seconds}
    return {"schema_version": SCHEMA_VERSION, "model_version": MODEL_VERSION,
            "comparison_key": KEY, "hrmax_bpm": 190, "zone_bounds_bpm": list(BOUNDS),
            "source_versions": {"vflat": VF_VERSION},
            "signal_quality": {"status": "PASSED_SCREEN", "reason": None},
            "zones": [band(f"Z{i}") for i in range(1, 6)], "general": band("GENERAL")}


class Repository:
    def __init__(self):
        self.activities = []
        self.summaries = {}
        self.rows = []
        self.saved = []
        self.activity_day = NOW.date().isoformat()

    def athlete_settings(self, alias):
        assert alias == "ath-test"
        return SimpleNamespace(timezone="Europe/Sofia", hrmax_bpm=190, zone_bounds_bpm=BOUNDS)

    def add(self, name, days, *, sport="Run", value=5., seconds=600, changes=None):
        day = (NOW.date() + timedelta(days=days)).isoformat()
        self.activities.append({"activity_ref": name, "sport": sport, "local_date": day,
                                "start_at_utc": day + "T09:00:00Z", "latest_shadow_run_key": name})
        self.summaries[name] = {"activity_ref": name, "trainability_index": {
            **index(value, seconds),
            "comparison_key": activity_shadow_configuration_fingerprint(BOUNDS, 190, sport=sport),
            "source_versions": {"vflat": speed_model_versions(sport)[0]}, **(changes or {})}}

    def test(self, days=0, **extra):
        self.rows.append({"kind": "SPEED_TEST", "entry_key": str(len(self.rows)), "revision": 1,
                          "payload": {"sport": "Run", "day": (NOW.date() + timedelta(days=days)).isoformat(),
                                      "enabled": True, "duration_s": 600., "speed_kmh": 22., "maximal": True, "comparable": True,
                                      "vflat_version": VF_VERSION, "vflat_config_version": VF_CONFIG, **extra}})

    def active_activity_calendar(self, alias, start, end):
        # Deliberately do not date-filter: the consumer must bound its inputs too.
        assert alias == "ath-test"
        return {"activities": deepcopy(self.activities), "snapshot_payload": {}}

    def trainability_summaries(self, alias, keys):
        assert alias == "ath-test"
        return {k: deepcopy(self.summaries[k]) for k in keys}

    def _request(self, method, path, **kwargs):
        if method == "GET":
            assert "athlete_alias=eq.ath-test" in path
            if path.startswith("/onflows_management_entries?"):
                return []
            return self.rows
        self.saved.append(kwargs["json"])
        return {"saved": True, "revision": 1}

    def _json(self, value):
        return value

    def active_activity_view(self, alias, ref):
        assert alias == "ath-test" and ref == REF
        return {"catalog_payload": {"sport": "Run", "local_date": self.activity_day},
                "shadow_run_key": "a" * 64, "shadow_payload": {
                    "vflat_model_version": VF_VERSION, "vflat_config_version": VF_CONFIG,
                    "timeseries": [{"elapsed_s": t, "vflat_b65_kmh": 20., "grade_smoothed_pct": 0.}
                                   for t in range(721)]}}


@pytest.fixture(autouse=True)
def fixed_time(monkeypatch):
    class FixedDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            return NOW.astimezone(tz)
    monkeypatch.setattr(service, "datetime", FixedDatetime)


def test_only_current_compatible_accepted_sport_indices_enter_exact_40_day_window():
    repo = Repository()
    repo.test()
    repo.add("boundary", -39, value=5.)
    repo.add("today", 0, value=5.4, seconds=1800)
    repo.add("too-old", -40, value=8.)
    repo.add("future", 1, value=9.)
    repo.add("other-sport", -1, sport="NordicSki", value=50.)
    repo.add("old-profile", -1, value=30., changes={"hrmax_bpm": 180})
    repo.add("old-config", -1, value=30., changes={"comparison_key": "old-config"})
    repo.add("bad-signal", -1, value=30., changes={"signal_quality": {"status": "EXCLUDED", "reason": "HR_SIGNAL_SUSPECT"}})
    repo.add("legacy", -1, changes={"model_version": "old-index"})
    original = deepcopy(repo.summaries)
    result = service.speed_view(repo, "ath-test", "Run")
    assert result["index_window"] == {"start": "2026-08-11", "end": "2026-09-19", "days": 40,
                                      "last_activity_date": "2026-09-19"}
    assert result["index_summary"]["Z3"] == pytest.approx({"index": 5.3, "count": 2, "seconds": 2400})
    assert result["index_admission"] == {"activities": 6, "used": 2, "excluded": 1, "refresh_required": 1, "incompatible": 2}
    assert all(a["day"] <= "2026-09-19" for a in result["activities"])
    assert repo.summaries == original and repo.saved == []


def test_default_sport_follows_recent_training_and_explicit_choice_still_wins():
    repo=Repository()
    repo.add("run",-1,sport="Run")
    repo.activities[-1]["moving_time_s"]=3600
    repo.add("hike",-2,sport="Hike")
    repo.activities[-1]["moving_time_s"]=600
    repo.add("old-ski",-50,sport="NordicSki")
    repo.activities[-1]["moving_time_s"]=20000
    repo.test(sport="Hike",source="MANUAL")
    default=service.speed_view(repo,"ath-test")
    assert default["sports"][0]=="Hike"
    assert default["sport"]=="Run" and default["active_test_count"]==0
    assert default["index_admission"]["used"]==1
    explicit=service.speed_view(repo,"ath-test","Hike")
    assert explicit["sport"]=="Hike" and explicit["active_test_count"]==1


def test_legacy_ski_corrected_running_requires_recomputation_not_relabelling():
    from vflat_b65 import MODEL_VERSION as OLD_VFLAT
    repo=Repository()
    repo.add("run-old",-1,changes={"source_versions":{"vflat":OLD_VFLAT}})
    repo.add("run-current",0)
    model=service.speed_view(repo,"ath-test","Run")
    assert model["index_admission"]["refresh_required"]==1
    assert model["index_admission"]["used"]==1
    assert model["index_summary"]["Z2"]["count"]==1


@pytest.mark.parametrize("change", [{"vflat_version": "old-model"}, {"vflat_config_version": "old-config"}])
def test_frozen_test_with_different_vflat_settings_cannot_use_current_index(change):
    repo = Repository()
    repo.test(**change)
    repo.add("current", -1)
    result = service.speed_view(repo, "ath-test", "Run", hr_bpm=150)
    assert result["status"] == "CALIBRATED" and result["active_test_count"] == 1
    assert result["index_summary"]["Z3"]["index"] is None
    assert result["index_admission"]["incompatible"] == 1
    assert result["prediction"]["hr_prediction_source"] == "NORMATIVE_HRMAX_CS"
    assert "INCOMPARABLE_INDEX_CONFIGURATION" in result["warnings"]


def test_manual_flat_test_uses_current_index_and_both_directions_share_the_same_map():
    repo = Repository()
    repo.test(source="MANUAL", vflat_version=None, vflat_config_version=None)
    repo.test(duration_s=1200.,speed_kmh=20.,source="MANUAL",vflat_version=None,vflat_config_version=None)
    curve = calibrated([r["payload"] for r in repo.rows])
    value = 100 * BOUNDS[3] / 190 / (curve.speed(3300) * 3.6)
    repo.add("current", -1, value=value)
    for band in repo.summaries["current"]["trainability_index"]["zones"]:
        band["valid"] = band["name"] == "Z3"
    result = service.speed_view(repo, "ath-test", "Run", hr_bpm=160)
    prediction = result["prediction"]
    assert prediction["hr_prediction_source"] == "NORMATIVE_HRMAX_CS"
    assert prediction["speed_kmh"] == pytest.approx(result["speed_zones"]["bounds_kmh"][3])
    inverse = service.speed_view(repo, "ath-test", "Run", speed_kmh=prediction["speed_kmh"])
    assert inverse["prediction"]["estimated_hr_bpm"] == pytest.approx(160)
    assert "INCOMPARABLE_INDEX_CONFIGURATION" not in result["warnings"]


def test_no_recent_index_uses_explicit_expert_fallback_without_reaching_further_back():
    repo = Repository()
    repo.test()
    repo.add("old", -40)
    result = service.speed_view(repo, "ath-test", "Run", hr_bpm=155)
    assert result["index_window"]["last_activity_date"] is None
    assert result["index_admission"]["used"] == 0
    assert all(x["index"] is None and x["count"] == 0 for x in result["index_summary"].values())
    assert result["prediction"]["hr_prediction_source"] == "NORMATIVE_HRMAX_CS"


def test_window_uses_athlete_local_day_in_both_prediction_directions(monkeypatch):
    class MidnightUTC(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2026, 9, 18, 22, 30, tzinfo=timezone.utc).astimezone(tz)
    monkeypatch.setattr(service, "datetime", MidnightUTC)
    repo = Repository()
    repo.test()
    repo.add("current", 0)
    result = service.speed_view(repo, "ath-test", "Run")
    assert result["index_window"]["end"] == "2026-09-19"
    assert result["index_admission"]["used"] == 1


def test_test_calibration_window_is_90_dates_and_cannot_include_future_or_91st_day():
    repo = Repository()
    repo.test(-89)
    repo.test(-90, duration_s=1200, speed_kmh=40.)
    repo.test(1, duration_s=1800, speed_kmh=45.)
    result = service.speed_view(repo, "ath-test", "Run")
    assert result["test_window"] == {"start": "2026-06-22", "end": "2026-09-19"}
    assert result["active_test_keys"] == ["0"]
    assert "CONFLICTING_TESTS" not in result["warnings"]


@pytest.mark.parametrize("activity_offset,test_offset,extra,accepted", [
    (-14, 0, {}, True),
    (-15, 0, {}, False),
    (0, 0, {}, True),
    (-5, 1, {}, False),  # A scheduled future test is not an observed anchor.
    (-5, 0, {"maximal": False}, False),
    (-5, 0, {"comparable": False}, False),
    (-5, 0, {"test_mode": "EXPLORATORY"}, False),
    (-5, 0, {"source": "MODEL"}, False),
    (-5, 0, {"source": "MANUAL", "kind": "MODEL_POINT"}, False),
    (-5, 0, {"source": "MANUAL", "kind": "ESTIMATE"}, False),
    (-5, 0, {"duration_s": False}, False),
    (-5, 0, {"speed_kmh": float("nan")}, False),
    (-5, 0, {"enabled": False}, False),
])
def test_retrospective_window_admits_only_actual_accepted_maximal_tests(activity_offset, test_offset, extra, accepted):
    repo = Repository()
    repo.test(test_offset, **extra)
    original = deepcopy(repo.rows)
    day = NOW.date()+timedelta(days=activity_offset)
    inputs = service.historical_speed_inputs(service.speed_view_inputs(repo, "ath-test"), day)
    result = service.speed_view(repo, "ath-test", "Run", _inputs=inputs)
    assert result["active_test_keys"] == (["0"] if accepted else [])
    assert result["historical_calibration"]["retrospective_test_keys"] == (["0"] if accepted else [])
    assert result["index_window"]["end"] == (day-timedelta(days=1)).isoformat()
    assert repo.rows == original and repo.saved == []


def test_retrospective_test_never_imports_same_day_or_later_hr_indices():
    repo = Repository()
    repo.test(source="MANUAL")
    repo.add("prior", -6, value=5.)
    repo.add("same-day", -5, value=8.)
    repo.add("later", -1, value=9.)
    inputs = service.speed_view_inputs(repo, "ath-test")
    saved = deepcopy(inputs)
    historical = service.historical_speed_inputs(inputs, NOW.date()-timedelta(days=5))
    result = service.speed_view(repo, "ath-test", "Run", _inputs=historical)
    assert result["active_test_keys"] == ["0"]
    assert result["index_summary"]["Z3"] == pytest.approx({"index": 5., "count": 1, "seconds": 600})
    assert result["test_window"]["end"] == NOW.date().isoformat()
    assert result["tests"][0]["payload"]["day"] == NOW.date().isoformat()
    assert inputs == saved


@pytest.mark.parametrize("days,accepted", [(-90, False), (-89, True), (0, True), (1, False)])
def test_imported_test_save_uses_same_calendar_window(days, accepted):
    repo = Repository()
    repo.activity_day = (NOW.date() + timedelta(days=days)).isoformat()
    body = SpeedTestInput(activity_ref=REF, start_s=0, duration_s=600, maximal=True,
                          comparable=True, conditions="Flat course")
    if accepted:
        service.save_test(repo, "ath-test", body, ACTOR)
        assert len(repo.saved) == 1
    else:
        with pytest.raises(HTTPException) as error:
            service.save_test(repo, "ath-test", body, ACTOR)
        assert error.value.status_code == 422 and repo.saved == []


def test_history_outlier_screen_also_uses_exact_40_dates():
    repo = Repository()
    for i, offset in enumerate([-40, -6, -5, -4, -3, -2, -1]):
        repo.add(str(i), offset, value=5.)
    repo.add("target", 0, value=10.)
    rows = [{**a, "index": repo.summaries[a["activity_ref"]]["trainability_index"]} for a in repo.activities]
    last = admit_activities(rows)[-1]["index"]["admission"]
    assert last["status"] == "ACCEPTED"
    assert last["reference_status"] == "INSUFFICIENT_HISTORY"
    # Moving the seventh reference inside the window makes the outlier screen eligible.
    rows[0]["local_date"] = "2026-08-11"
    rows[0]["start_at_utc"] = "2026-08-11T09:00:00Z"
    assert admit_activities(rows)[-1]["index"]["admission"]["reason"] == "INDEX_OUTLIER"


def test_old_ski_transform_anchors_do_not_mix_with_manual_flat_tests():
    repo = Repository()
    repo.test(sport="NordicSki", source="MANUAL")
    repo.test(sport="NordicSki", vflat_version=speed_model_versions("NordicSki")[0],
              vflat_config_version="vflat_b65_config_v6_relative_load_floor", duration_s=300., speed_kmh=30.)
    before = deepcopy(repo.rows)
    result = service.speed_view(repo, "ath-test", "NordicSki")
    assert result["active_test_count"] == 1
    assert result["active_test_keys"] == ["0"]
    assert "INCOMPARABLE_MODEL_VERSIONS" in result["warnings"]
    assert repo.rows == before


def test_recent_nordic_candidates_reach_prediction_and_planning_once():
    from apps.api.speed_candidates import VERSION
    from biathlon import dosing_curve
    sport = "NordicSki"
    repo = Repository()
    repo.test(days=-70, sport=sport, source="MANUAL", speed_kmh=20., duration_s=1050.)
    for day in (-62, -59, -5, -1, 1):
        ref = f"training{day}"
        repo.add(ref, day, sport=sport)
        repo.activities[-1]["speed_candidate_summary"] = {"version": VERSION, "run_key": ref, "sport":sport,
            "points":[{"start_s":0, "end_s":1050, "duration_s":1050, "measured_duration_s":1050, "speed_kmh":21.6}]}
    full = service.speed_view(repo, "ath-test", sport, duration_s=1050, include_candidates=True)
    compact = service.speed_view(repo, "ath-test", sport, _capacity_only=True)
    adjustment = full["training_adjustment"]
    assert adjustment["days"] == 3
    assert compact["training_adjustment"] == adjustment
    assert full["prediction"]["evidence"] == "TRAINING_ESTIMATE"
    assert full["prediction"]["base_speed_kmh"] == pytest.approx(20)
    assert full["prediction"]["speed_kmh"] == pytest.approx(20*(1+.08*3/13))
    assert all(p["reference_kmh"] == pytest.approx(20.) for g in full["candidate_activities"] for p in g["points"])
    working, _, _ = dosing_curve.selected(compact)
    performance = getattr(working, "test_curve", working)
    assert performance.speed(1050)*3.6 == pytest.approx(full["prediction"]["speed_kmh"])
    past = service.historical_speed_inputs(service.speed_view_inputs(repo,"ath-test"), NOW.date())
    assert service.speed_view(repo,"ath-test",sport,_inputs=past,_capacity_only=True)["training_adjustment"] is None
