"""Profile-scoped model settings, frozen performance tests and recovery view.

The immutable load snapshot remains the source. The v2 projection is evaluated
with one settings revision for all readiness surfaces, including older snapshots.
"""
from __future__ import annotations
from copy import deepcopy
from datetime import date, datetime, timedelta, timezone
from hashlib import sha256
import json
import math
import os
from urllib.parse import quote
from zoneinfo import ZoneInfo
from fastapi import HTTPException

from biathlon import recovery_v2, speed_duration, preliminary_capacity, dosing_curve, speed_anchor_policy, training_curve
from biathlon.athlete_functional_profile import build_functional_profile
from biathlon.sport_heart_rate import local_settings, reference_offset, policy as sport_hr_policy, is_cycling
from .trainability_history import usable_admission, HISTORY_DAYS, history_from_calendar, robust_mean, read_calendar, window_start
from .model_schemas import RecoveryConfigInput, RecoveryHistoryV2, initial_settings
from .oauth_store import HistoricalGenerationReferenceConflict, PersistentStoreFailure
from .speed_candidates import offers as speed_candidate_offers
from .speed_segments import segment_measurement
from . import segment_reserve

SPEED_TEST_DAYS=90
RETROSPECTIVE_TEST_DAYS = 14
HISTORICAL_SPEED_POLICY = "PRIOR_DAY_FRESH_INDEX_WITH_14_DAY_MAXIMAL_TEST_RETROSPECTIVE_V2"


def historical_speed_inputs(inputs, activity_day, *, evaluation_day=None):
    """Keep training evidence causal while admitting nearby real test anchors.

    A maximal test can describe the preceding fourteen calendar days. Its real
    date is never moved, and this exception never advances the HR/index window.
    """
    evaluation_day = evaluation_day or inputs.get("evaluation_day") or inputs["today"]
    from .hr_settings_history import at
    return {**inputs, **({"settings": at(inputs["settings"], activity_day)} if "settings" in inputs else {}),
            "today": activity_day-timedelta(days=1),
            "evaluation_day": evaluation_day,
            "test_end": min(activity_day+timedelta(days=RETROSPECTIVE_TEST_DAYS), evaluation_day),
            "historical_calibration": {"policy": HISTORICAL_SPEED_POLICY,
                "activity_day": activity_day.isoformat(), "evaluation_day": evaluation_day.isoformat(),
                "retrospective_test_days": RETROSPECTIVE_TEST_DAYS}}


def _current_ski_anchor(test, sport):
    from vflat_b65.sports import is_nordic, speed_model_versions
    return (not is_nordic(sport) or test.get("source") == "MANUAL" or
            (test.get("vflat_version"), test.get("vflat_config_version")) == speed_model_versions(sport))


def _maximal_test(test):
    """Only an explicitly accepted maximal measurement is a hard anchor."""
    return (test.get("test_mode", "STRICT") == "STRICT"
            and test.get("maximal") is True and test.get("comparable") is True
            and str(test.get("source", "")).upper() not in {"MODEL", "MODEL_GENERATED", "GENERATED", "ESTIMATED", "REFERENCE"}
            and str(test.get("kind", "")).upper() not in {"ESTIMATE", "MODEL_POINT"}
            and not test.get("generated") and not test.get("is_estimated")
            and test.get("is_maximal_test") is not False
            and all(isinstance(test.get(key), (int, float)) and not isinstance(test[key], bool)
                    and math.isfinite(test[key]) and test[key] > 0 for key in ("duration_s", "speed_kmh")))


def _boundary_only_test(test):
    return (_maximal_test(test) and test.get("source") == "MANUAL"
            and test.get("sport") in {"Run", "VirtualRun"}
            and isinstance(test.get("duration_s"), (int, float))
            and abs(test["duration_s"]-10.) < 1e-8)


def _curve_test(test):
    return _maximal_test(test) and not _boundary_only_test(test)


def _dosing_boundary(dosing, zone_profile):
    """Measured V10 is an independent boundary, not a fitted curve anchor."""
    v10 = (zone_profile or {}).get("v10") or {}
    if v10.get("evidence") == "MEASURED" and (dosing.get("speed_zones") or {}).get("status") == "AVAILABLE":
        if v10["speed_kmh"] <= dosing["speed_zones"]["bounds_kmh"][-2]:
            return {**dosing, "status": "UNAVAILABLE", "reason": "V10_BELOW_Z5_BOUNDARY", "speed_zones": None, "hr_model": None}
        dosing["speed_zones"]["v10"] = deepcopy(v10)
        dosing["speed_zones"]["zones"][-1]["high_kmh"] = v10["speed_kmh"]
        dosing["speed_zones"]["bounds_kmh"][-1] = v10["speed_kmh"]
        dosing["speed_zones"]["supported_z5_high_kmh"] = v10["speed_kmh"]
        dosing["speed_zones"]["parameters_version"] = sha256(json.dumps(
            {k:v for k,v in dosing["speed_zones"].items() if k != "parameters_version"},
            sort_keys=True, allow_nan=False, separators=(",", ":")).encode()).hexdigest()
    return dosing


def enabled():
    return os.getenv("ONFLOWS_RECOVERY_V2_ENABLED", "false").lower()=="true"


class ModelStore:
    def __init__(self, repository): self.repository=repository

    def entries(self,alias):
        reader = getattr(self.repository, "planning_model_entries", None)
        captured = reader(alias) if callable(reader) else None
        if captured is not None:
            return captured
        latest_reader = getattr(self.repository, "latest_model_entries", None)
        if callable(latest_reader):
            latest = latest_reader(alias)
            if not isinstance(latest, list):
                raise PersistentStoreFailure("Invalid latest model history")
            return latest
        rows=[]
        for offset in range(0,10000,1000):
            result=self.repository._request("GET", "/onflows_model_entries?select=kind,entry_key,revision,payload,recorded_at"
                f"&athlete_alias=eq.{quote(alias,safe='')}&order=kind.asc,entry_key.asc,revision.desc&limit=1000&offset={offset}")
            batch=self.repository._json(result)
            if not isinstance(batch,list): raise PersistentStoreFailure("Invalid model entries")
            rows.extend(batch)
            if len(batch)<1000: break
        else: raise PersistentStoreFailure("Model history exceeds bounded read")
        latest={}
        for row in rows: latest.setdefault((row["kind"],row["entry_key"]),row)
        return list(latest.values())

    def config(self,alias,entries=None):
        for row in entries if entries is not None else self.entries(alias):
            if row["kind"]=="RECOVERY":
                parsed=RecoveryConfigInput(zones=row["payload"]["zones"],expected_revision=row["revision"])
                return parsed.model_dump(mode="json")
        return {"expected_revision":0,"zones":initial_settings()}

    def save(self,alias,kind,key,payload,revision,actor):
        try:
            result=self.repository._json(self.repository._request("POST","/rpc/save_onflows_model_entry",json={
                "p_alias":alias,"p_kind":kind,"p_key":key,"p_payload":payload,
                "p_expected_revision":revision,"p_actor":str(actor)}))
        except HistoricalGenerationReferenceConflict as exc:
            raise HTTPException(409,"Historical model sources changed; reload before saving the model input") from exc
        if not isinstance(result,dict): raise PersistentStoreFailure("Invalid model save result")
        if result.get("conflict"): raise HTTPException(409,"Model input changed; reload before editing")
        return result


def project_recovery(repository,alias,snapshot,*,now=None,config=None):
    if snapshot is None: return snapshot
    from .component_load_projection import project_snapshot, project_legacy_recovery
    snapshot = project_snapshot(repository, alias, snapshot)
    if not enabled(): return project_legacy_recovery(snapshot)
    cfg=config or ModelStore(repository).config(alias)
    settings=repository.athlete_settings(alias)
    if settings is None: raise ValueError("Athlete settings are required")
    today=(now or datetime.now(timezone.utc)).astimezone(ZoneInfo(settings.timezone)).date()
    source=snapshot["load_history"]
    from biathlon.planning_history import recovery_coverage
    from .recovery_load_projection import prepare as prepare_recovery_load
    recovery_source, coverage = prepare_recovery_load(repository, alias, source, today, recovery_coverage(source, today))
    from biathlon.recovery_capacity import daily_rows
    daily = daily_rows(recovery_source)
    if not daily: raise ValueError("Daily E history is required for Recovery v2")
    result=recovery_v2.simulate(daily,cfg["zones"],target=today)
    stale=date.fromisoformat(source["period_end"]) < today
    fingerprint=sha256(json.dumps({"model":recovery_v2.VERSION,"zones":cfg["zones"]},sort_keys=True,separators=(",",":")).encode()).hexdigest()
    history=RecoveryHistoryV2(**result,athlete_id=alias,
        period_start=source["period_start"],period_end=source["period_end"],
        model={"algorithm_version":recovery_v2.VERSION,"parameter_version":f"profile-{cfg['expected_revision']}",
               "parameter_fingerprint":fingerprint,"practical_full_recovery_percent":90},
        config_revision=cfg["expected_revision"],settings=cfg["zones"],source_as_of=source["period_end"],source_stale=stale,
        data_quality=coverage,
        wellness_diagnostics=(snapshot.get("recovery_history") or {}).get("wellness_diagnostics"),
        warnings=["EXPERT_MODEL", "DAILY_AGGREGATED_DOSES", "UNKNOWN_FATIGUE_BEFORE_HISTORY",
                  "NO_INTRASESSION_RECONSTITUTION", "CAPACITY_Q_RECOVERY_WITH_LEGACY_STR"]
            + (["REFERENCE_CAPACITY_ESTIMATE"] if any(r.get("capacity_estimated") for r in result["daily"]) else [])
            + (["SOURCE_STALE_NO_NEW_LOAD_ASSUMPTION"] if stale else [])
            + (["INCOMPLETE_LOAD_COVERAGE"] if not coverage["complete"] else [])
            + (["ESTIMATED_LOAD_RECOVERY"] if coverage["estimated"] else [])
            + (["BASELINE_USES_PRIOR"] if any(r["baseline_source"]!="PERSONAL" for r in result["current"]) else []))
    out=deepcopy(snapshot)
    out["recovery_history"]=history.model_dump(mode="json")
    by_zone={r["zone"]:r for r in result["current"]}
    for row in out["training_status"]["zones"]:
        current=by_zone[row["zone"]]
        row["recovery_readiness_percent"]=current["readiness_percent"]
        row["recovery_days_to_full"]=current["days_to_practical_recovery"]
    return out


def save_config(repository,alias,body,actor):
    return ModelStore(repository).save(alias,"RECOVERY","recovery-v2",{"schema_version":"recovery-config-v2","zones":body.model_dump(mode="json")["zones"]},body.expected_revision,actor)


def save_test(repository,alias,body,actor):
    key=sha256(f"{body.activity_ref}:{body.start_s}:{body.duration_s}".encode()).hexdigest()[:32]
    entries=ModelStore(repository).entries(alias)
    if not body.enabled:
        old=next((e for e in entries if e["kind"]=="SPEED_TEST" and e["entry_key"]==key),None)
        if old is None: raise HTTPException(404,"Saved test is unavailable")
        return ModelStore(repository).save(alias,"SPEED_TEST",key,{**old["payload"],"enabled":False},body.expected_revision,actor)
    row=repository.active_activity_view(alias,body.activity_ref)
    if not row: raise HTTPException(404,"Activity is unavailable for this athlete")
    # Use the repository's decoder for packed immutable shadow samples.
    activity=row["catalog_payload"]
    shadow=row.get("shadow_payload")
    if not shadow: raise HTTPException(409,"Activity requires a shadow refresh")
    if body.expected_source_run_key and body.expected_source_run_key != row.get("shadow_run_key"):
        raise HTTPException(409,"Activity analysis changed; preview the segment again")
    day=activity.get("local_date") or activity.get("date")
    settings=repository.athlete_settings(alias)
    today=datetime.now(timezone.utc).astimezone(ZoneInfo(settings.timezone)).date()
    if not day or not window_start(today,SPEED_TEST_DAYS).isoformat()<=day<=today.isoformat():
        raise HTTPException(422,"Choose a test within the last 90 days")
    if body.candidate_end_s is None:
        measured=segment_measurement(shadow,body.start_s,body.duration_s,body.test_mode)
    else:
        # A training candidate may compress pauses/excluded samples. It can
        # only become a hard test when its clock is the actual elapsed window
        # and it passes the same full-resolution checks as a direct test.
        if body.candidate_end_s - body.start_s != body.duration_s:
            raise HTTPException(422, "Избери точна непрекъсната отсечка от записа. Предложението използва различно тренировъчно и реално време.")
        strict = segment_measurement(shadow,body.start_s,body.duration_s,"STRICT")
        saved = next((e["payload"] for e in entries if e["kind"] == "SPEED_TEST" and e["entry_key"] == key), {})
        if (body.expected_revision and saved.get("source") == "CANDIDATE"
                and saved.get("candidate_end_s") == body.candidate_end_s and saved.get("source_run_key") == row.get("shadow_run_key")):
            reference = saved
        else:
            view = speed_view(repository, alias, activity["sport"], include_candidates=True)
            reference = next((p for group in view["candidate_activities"]
                              if group["activity_ref"] == body.activity_ref and group["source_run_key"] == body.expected_source_run_key
                              for p in group["points"] if p["status"] == "CANDIDATE"
                              and (p["start_s"], p["end_s"], p["duration_s"]) ==
                                  (body.start_s, body.candidate_end_s, body.duration_s)), None)
            if reference is None:
                raise HTTPException(409, "Speed candidate changed; reload before confirming")
        reference_kmh = reference["reference_kmh"]
        measured = {**strict, "source": "CANDIDATE", "reference_kmh": reference_kmh,
                    "difference_percent": 100 * (strict["speed_kmh"] / reference_kmh - 1)}
    payload=body.model_dump(mode="json",exclude={"expected_revision","expected_source_run_key"})
    if body.candidate_end_s is None:
        payload.pop("candidate_end_s", None)
    payload.update(measured)
    payload.update({"schema_version":"speed-test-v1","day":day,"sport":activity["sport"],
        "input_hash":shadow.get("input_hash"),"configuration_fingerprint":shadow.get("configuration_fingerprint"),
        "vflat_version":shadow.get("vflat_model_version"),"vflat_config_version":shadow.get("vflat_config_version"),
        "hrmod_version":shadow.get("hrmod_model_version"),
        "source_run_key":row.get("shadow_run_key")})
    comparable=[e["payload"] for e in entries if e["kind"]=="SPEED_TEST" and e["entry_key"]!=key
        and e["payload"].get("enabled") and _curve_test(e["payload"]) and e["payload"].get("sport")==payload["sport"]
        and (e["payload"].get("source")=="MANUAL" or
             (e["payload"].get("vflat_version"),e["payload"].get("vflat_config_version"))==(payload["vflat_version"],payload["vflat_config_version"]))
        and window_start(today,SPEED_TEST_DAYS).isoformat()<=e["payload"].get("day","")<=today.isoformat()]
    if body.enabled and _maximal_test(payload):
        try: speed_duration.calibrated(comparable+[payload])
        except ValueError as exc: raise HTTPException(422,str(exc)) from exc
    return ModelStore(repository).save(alias,"SPEED_TEST",key,payload,body.expected_revision,actor)


def save_manual_test(repository,alias,body,actor):
    key=f"manual_{body.test_id.hex}"
    store=ModelStore(repository)
    entries=store.entries(alias)
    old=next((e for e in entries if e["kind"]=="SPEED_TEST" and e["entry_key"]==key),None)
    if (body.expected_revision or not body.enabled) and old is None:
        raise HTTPException(404,"Saved test is unavailable")
    if old and old["payload"].get("source")!="MANUAL":
        raise HTTPException(409,"Model input changed; reload before editing")
    if not body.enabled:
        payload={**old["payload"],"enabled":False}
    else:
        settings=repository.athlete_settings(alias)
        if settings is None: raise HTTPException(409,"Athlete settings are required")
        today=datetime.now(timezone.utc).astimezone(ZoneInfo(settings.timezone)).date()
        start=window_start(today,SPEED_TEST_DAYS)
        if not start<=body.day<=today:
            raise HTTPException(422,"Choose a test within the last 90 days")
        speed=body.speed_kmh if body.speed_kmh is not None else body.distance_m/body.duration_s*3.6
        payload=body.model_dump(mode="json",exclude={"expected_revision"})
        payload.update({"schema_version":"speed-test-v1","source":"MANUAL","test_mode":"STRICT",
            "start_s":0,"speed_kmh":speed,
            "distance_m":body.distance_m if body.distance_m is not None else speed*body.duration_s/3.6,
            "measurement_input":"DISTANCE" if body.distance_m is not None else "SPEED",
            "distance_basis":"MEASURED_FLAT","coverage_percent":None})
        comparable=[e["payload"] for e in entries if e["kind"]=="SPEED_TEST" and e["entry_key"]!=key
            and e["payload"].get("enabled") and _curve_test(e["payload"]) and e["payload"].get("sport")==body.sport
            and _current_ski_anchor(e["payload"], body.sport)
            and start.isoformat()<=e["payload"].get("day","")<=today.isoformat()]
        imported=[t for t in comparable if t.get("source")!="MANUAL"]
        if len({(t.get("vflat_version"),t.get("vflat_config_version")) for t in imported})>1:
            raise HTTPException(422,"Resolve incompatible Vflat test versions first")
        payload["boundary_only"] = _boundary_only_test(payload)
        if not payload["boundary_only"]:
            try: speed_duration.calibrated(comparable+[payload])
            except ValueError as exc: raise HTTPException(422,str(exc)) from exc
    result=store.save(alias,"SPEED_TEST",key,payload,body.expected_revision,actor)
    return {**result,"entry_key":key}


def _default_speed_sport(activities, entries, today):
    """Use recent training exposure, never the alphabetic order of sport names."""
    from .activity_catalog import calendar_item
    recent=[a for a in activities if window_start(today).isoformat()<=a["local_date"]<=today.isoformat()]
    totals={}
    for activity in recent or activities:
        sport=activity["sport"]
        if sport=="WeightTraining":continue
        minutes=calendar_item(activity).get("duration_min")
        minutes=minutes if isinstance(minutes,(int,float)) and math.isfinite(minutes) and minutes>0 else 0.
        total,count,last=totals.get(sport,(0.,0,""))
        totals[sport]=(total+minutes,count,max(last,activity["local_date"]))
    if totals:return max(sorted(totals),key=totals.get)
    tests=[e["payload"] for e in entries if e["payload"].get("enabled") and
           window_start(today,SPEED_TEST_DAYS).isoformat()<=e["payload"]["day"]<=today.isoformat()]
    return max(tests,key=lambda p:(p["day"],p["sport"]))["sport"] if tests else "Run"


def speed_view_inputs(repository, alias):
    """One fresh, athlete-scoped snapshot shared by all sport models in a read."""
    from .read_session import ReadSession
    if isinstance(repository, ReadSession):
        return repository.memoize(("speed_inputs", alias), lambda: _speed_view_inputs(repository, alias))
    return _speed_view_inputs(repository, alias)


def _speed_view_inputs(repository, alias):
    from .management_store import ManagementStore
    settings = repository.athlete_settings(alias)
    if settings is None:
        raise HTTPException(409, "Athlete settings are required")
    today = datetime.now(timezone.utc).astimezone(ZoneInfo(settings.timezone)).date()
    calendar = read_calendar(repository, alias, date.min, today) or {"activities": []}
    model_entries = ModelStore(repository).entries(alias)
    entries = [e for e in model_entries if e["kind"] == "SPEED_TEST"]
    reserves = {e["entry_key"]: e for e in model_entries if e["kind"] == "SEGMENT_RESERVE"}
    stored_profile = ManagementStore(repository).profile(alias)
    initial_profile = {"training_experience_years": (stored_profile.get("profile") or {}).get("training_experience_years"),
                       "revision": stored_profile.get("revision", 0)}
    return {"alias": alias, "settings": settings, "today": today, "calendar": calendar,
            "entries": entries, "segment_reserves": reserves, "history": history_from_calendar(repository, alias, calendar),
            "initial_profile": initial_profile}


def speed_view(repository,alias,sport=None,*,duration_s=None,distance_m=None,speed_kmh=None,hr_bpm=None,
               initial_history_days=None, _inputs=None, _capacity_only=False, include_candidates=False, _reserve_only=False):
    from biathlon import hr_speed
    from .activity_shadow_pipeline import activity_shadow_configuration_fingerprint
    from vflat_b65.sports import speed_model_versions
    inputs = _inputs if _inputs is not None else speed_view_inputs(repository, alias)
    if inputs["alias"] != alias:
        raise ValueError("Speed model inputs belong to another athlete")
    settings, today = inputs["settings"], inputs["today"]
    start=window_start(today,SPEED_TEST_DAYS)
    calendar=inputs["calendar"]
    activities=[a for a in (calendar.get("activities") or []) if start.isoformat()<=a["local_date"]<=today.isoformat()]
    entries=inputs["entries"]
    sports=sorted({r["sport"] for r in activities}|{e["payload"]["sport"] for e in entries})
    sport=sport or _default_speed_sport(activities,entries,today)
    sport_settings=local_settings(settings,sport)
    offset=reference_offset(sport)
    vflat_version,vflat_config=speed_model_versions(sport)
    test_end = inputs.get("test_end", today)
    selected=[e["payload"] for e in entries if e["payload"].get("enabled") and e["payload"]["sport"]==sport
           and start.isoformat()<=e["payload"]["day"]<=test_end.isoformat()
           and (e["payload"]["day"]<=today.isoformat() or _maximal_test(e["payload"]))]
    # Imported ski speeds depend on the terrain transform. Preserve saved
    # records, but do not use old-transform anchors with the current model.
    stale_ski_tests = [t for t in selected if not _current_ski_anchor(t, sport)]
    selected = [t for t in selected if t not in stale_ski_tests]
    historical_calibration = inputs.get("historical_calibration")
    if historical_calibration:
        historical_calibration = {**historical_calibration,
            "retrospective_test_keys": [e["entry_key"] for e in entries
                if e["payload"] in selected and e["payload"]["day"] > today.isoformat()]}
    boundary_tests=[t for t in selected if _boundary_only_test(t)]
    tests=[t for t in selected if _curve_test(t)]
    imported=[t for t in tests if t.get("source")!="MANUAL"]
    warnings=["EXPERT_REFERENCE_NOT_POPULATION_VALIDATED", "HEART_RATE_ESTIMATE_FROM_NORMATIVE_CS"]
    if stale_ski_tests: warnings.append("INCOMPARABLE_MODEL_VERSIONS")
    incompatible_tests=len({(t.get("vflat_version"),t.get("vflat_config_version")) for t in imported})>1
    if is_cycling(sport) and any((t.get("vflat_version"),t.get("vflat_config_version"))!=(vflat_version,vflat_config) for t in imported):
        incompatible_tests=True
    if incompatible_tests: warnings.append("INCOMPARABLE_MODEL_VERSIONS")
    exploratory_count=sum(t.get("test_mode")=="EXPLORATORY" for t in selected)
    if exploratory_count:
        warnings.append("EXPLORATORY_OBSERVATIONS_NOT_MAXIMAL_TESTS")
    if len(selected)>len(tests)+len(boundary_tests): warnings.append("NONMAXIMAL_OBSERVATIONS_NOT_USED_AS_ANCHORS")
    if boundary_tests: warnings.append("TEN_SECOND_TEST_IS_BOUNDARY_ONLY_NOT_CURVE_ANCHOR")
    history=inputs["history"]
    index_start=window_start(today)
    recent=[a for a in history if a["sport"]==sport and index_start.isoformat()<=a["local_date"]<=today.isoformat()]
    comparison_key=activity_shadow_configuration_fingerprint(settings.zone_bounds_bpm,settings.hrmax_bpm,sport=sport)
    # Imported Vflat tests are frozen measurements. A config change can alter
    # speed even when its public model version stays the same. Manual flat tests
    # have no Vflat dependency and remain compatible with the current index.
    tests_match_index=all(t.get("source")=="MANUAL" or
        (t.get("vflat_version"),t.get("vflat_config_version"))==(vflat_version,vflat_config) for t in tests)
    compatible=[];incompatible=0
    for activity in recent:
        index=activity.get("index")
        if not index or not usable_admission(index):continue
        if (not tests_match_index or index.get("hrmax_bpm")!=settings.hrmax_bpm
            or list(index.get("zone_bounds_bpm",[]))!=list(settings.zone_bounds_bpm)
            or index.get("comparison_key")!=comparison_key
            or index.get("source_versions",{}).get("vflat")!=vflat_version):
            incompatible+=1;continue
        compatible.append(activity)
    if incompatible or not tests_match_index:warnings.append("INCOMPARABLE_INDEX_CONFIGURATION")
    indices={}
    band_dates={}
    for zone in [*speed_duration.VOLUME_RANGES_MIN,"GENERAL"]:
        values=[];weights=[];dates=[]
        for activity in compatible:
            index=activity["index"]
            for band in [*index["zones"],index["general"]]:
                if band["name"]==zone and band["valid"]:
                    values.append(band["index"]);weights.append(band["hr_seconds"])
                    dates.append(activity["local_date"])
        indices[zone]={"index":robust_mean(values,weights) if values else None,"count":len(values),"seconds":sum(weights)}
        band_dates[zone]=dates
    indices,index_freshness=speed_anchor_policy.select_current_indices(indices,band_dates,today)
    used_dates=[a["local_date"] for a in compatible if any(
        b["valid"] and index_freshness["bands"][b["name"]]["status"]=="CURRENT"
        for b in [*a["index"]["zones"],a["index"]["general"]])]
    index_window={"start":index_start.isoformat(),"end":today.isoformat(),"days":HISTORY_DAYS,
                  "last_activity_date":index_freshness["last_current_observation_date"]}
    if index_freshness["excluded_bands"]:
        warnings.append("STALE_PAIRED_INDEX_EXCLUDED")
    admission={"activities":len(recent),"excluded":sum(a.get("index",{}).get("admission",{}).get("status")=="EXCLUDED" for a in recent if a.get("index")),
               "refresh_required":sum(a["unavailable_reason"]=="REFRESH_REQUIRED" for a in recent),
               "used":len(used_dates),"incompatible":incompatible}
    source=(calendar.get("snapshot_payload") or {}).get("load_history") or {}
    volume_evidence=_speed_volume_evidence(source,calendar.get("activities") or [],today)
    volumes=volume_evidence["zone_weekly_q"]
    prior=preliminary_capacity.build(settings.zone_bounds_bpm,settings.hrmax_bpm,indices,
        zone_weekly_q=volumes if volume_evidence["basis"]=="HR_MEASURED" else None,
        total_weekly_minutes=volume_evidence["total_weekly_minutes"],position_basis=volume_evidence["basis"])
    warnings.extend(prior["warnings"])
    tuned=None
    model_error=None
    if incompatible_tests:
        model_error="INCOMPARABLE_MODEL_VERSIONS"
    elif tests:
        try: tuned=speed_duration.calibrated(tests,prior=prior["curve"])
        except ValueError:
            model_error="CONFLICTING_TESTS"
            warnings.append(model_error)
    else:
        tuned=prior["curve"]
    correction_fraction = 0.
    correction_volumes = volumes
    if tuned is not None and len(tests) == 1:
        correction_volumes = volume_evidence.get("tail_weekly_minutes", {})
    corrections = [speed_duration.volume_correction(z, correction_volumes.get(z)) for z in volumes]
    tail_params = None
    if tuned is not None and len(tests) == 1:
        duration_centers = hr_speed.volume_duration_centers(sport_settings.zone_bounds_bpm)
        tuned, correction_fraction = speed_duration.adjusted(
            tuned, tests, None, [], corrections, single_test_tail=True,
            duration_centers=duration_centers)
        if correction_fraction:
            tail_params = {"duration_centers":duration_centers, "corrections":corrections}
    tuned = speed_duration.with_ten_second_tail(tuned)
    base_curve = tuned
    training_fit = None
    offers = []
    if base_curve is not None and not model_error and not historical_calibration:
        first_day = window_start(today, training_curve.DAYS).isoformat()
        use_training_fit = training_curve.supports_training_adjustment(sport)
        if include_candidates or use_training_fit:
            rows = activities if include_candidates else [a for a in activities if a["local_date"] >= first_day]
            offers = speed_candidate_offers(rows, sport, base_curve, retain_duration_evidence=use_training_fit)
            if use_training_fit:
                segment_reserve.attach(offers, inputs.get("segment_reserves", {}), base_curve, sport=sport)
                training_fit = training_curve.fit(base_curve, [g for g in offers if g["day"] >= first_day], tests,
                                                  mark_representatives=include_candidates,
                                                  minimum_duration_s=training_curve.minimum_candidate_duration(sport))
                tuned = training_curve.apply(base_curve, training_fit)
                tuned, extrapolation = training_curve.extrapolate(tuned, training_fit, tests)
                if extrapolation:
                    training_fit = {**training_fit, "extrapolation": extrapolation}
    if _reserve_only:
        return {"candidate_activities": offers, "training_adjustment": training_fit}
    from biathlon import speed_zones
    dosing = _dosing_boundary(dosing_curve.describe(prior["curve"], tuned if not model_error else None, tests,
        sport_settings.zone_bounds_bpm, sport_settings.hrmax_bpm, indices, prior["anchors"],
        normalization_offset_bpm=offset, include_points=not _capacity_only, sport=sport),
        {"v10": speed_zones.v10_anchor(tuned, tests+boundary_tests)})
    active_profile = dosing.get("speed_zones") if dosing.get("status") == "AVAILABLE" else None
    predictor=None
    if tuned and settings.hrmax_bpm:
        try:
            predictor=hr_speed.ZonalPredictor(tuned,sport_settings.zone_bounds_bpm,sport_settings.hrmax_bpm,indices,
                expert_durations={a["zone"]:a["duration_s"] for a in prior["anchors"]},normalization_offset_bpm=offset,
                sport=sport, tests=tests+boundary_tests, profile=active_profile)
        except ValueError:
            warnings.append("HR_SPEED_MAPPING_UNAVAILABLE")
    index_after_test_conflict = False
    if model_error and prior["curve"] is not None:
        # Conflicting tests do not invalidate independently accepted paired
        # observations. Evaluate that profile without the rejected test curve.
        candidate = speed_duration.with_ten_second_tail(prior["curve"])
        try:
            index_predictor = hr_speed.ZonalPredictor(candidate, sport_settings.zone_bounds_bpm,
                sport_settings.hrmax_bpm, indices, normalization_offset_bpm=offset, sport=sport)
        except ValueError:
            pass
        else:
            tuned, predictor = candidate, index_predictor
            tests, boundary_tests = [], []
            index_after_test_conflict = True
            dosing = {**dosing, "status": "UNAVAILABLE", "reason": "VALID_INDEX_AFTER_TEST_CONFLICT",
                      "points": [], "speed_zones": None, "hr_model": None}
    zone_profile = speed_zones.build(tuned, predictor, tests+boundary_tests)
    reliable_anchor = "TESTS" if tests and tuned is not None and not model_error else None
    if reliable_anchor is None and prior["curve"] is not None and tuned is not None:
        reliable_anchor = "INDEX"
    from .initial_threshold_view import build as initial_threshold_view
    from biathlon import initial_speed_profile
    # A historical activity uses complete days before that activity. The real
    # evaluation date still caps the availability of recorded observations.
    initial_end = (date.fromisoformat(historical_calibration["activity_day"])
                   if historical_calibration else today)
    initial_threshold = initial_threshold_view(calendar, inputs.get("initial_profile"),
        inputs.get("evaluation_day", today), sport, reliable_anchor=reliable_anchor,
        requested_days=initial_history_days, window_end=initial_end)
    initial_policy = initial_speed_profile.build(initial_threshold, settings.zone_bounds_bpm,
        settings.hrmax_bpm, sport=sport, reliable_anchor=reliable_anchor)
    initial_active = initial_policy["status"] == "AVAILABLE"
    speed_role = "RAW_MOVING_SPEED" if initial_active else "FLAT_EQUIVALENT"
    if initial_active:
        # This is a separate model, never an extra test or an index/test blend.
        tuned, zone_profile = initial_policy["curve"], initial_policy["speed_zones"]
        predictor = hr_speed.ZonalPredictor(tuned, sport_settings.zone_bounds_bpm,
            sport_settings.hrmax_bpm, {}, normalization_offset_bpm=offset,
            sport=sport, profile=zone_profile)
        initial_threshold = {**initial_threshold, "used_for_zones": True, "use_status": "ZONES"}
        tests, boundary_tests = [], []
        dosing = {**dosing, "status": "UNAVAILABLE", "reason": "INITIAL_HEURISTIC_SELECTED",
                  "points": [], "speed_zones": None, "hr_model": None}
        warnings.append("INITIAL_HEURISTIC_UNVALIDATED_CONDITIONAL_V50")
    model_status = ("INITIAL_HEURISTIC" if initial_active else "PRELIMINARY" if index_after_test_conflict
                    else "CONFLICTING_TESTS" if model_error
                    else "CALIBRATED" if tests else "PRELIMINARY" if tuned else "UNAVAILABLE")
    hr_model = ({**predictor.summary(), "speed_role": speed_role,
                 "initial_heuristic": initial_active} if predictor else None)
    initial_metadata = {"training_adjustment": training_fit, "initial_threshold": initial_threshold,
                        "initial_speed_profile": initial_speed_profile.summary(initial_policy),
                        "speed_role": speed_role, "initial_heuristic": initial_active}
    if _capacity_only:
        # Capacity conversion does not consume chart points, test lists for the
        # editor, functional profiles or critical-speed diagnostics.
        return {"sport": sport,
                "status": model_status, **initial_metadata,
                "index_summary": indices, "index_window": index_window, "index_freshness": index_freshness,
                "tests": entries, "active_test_keys": [e["entry_key"] for e in entries if e["payload"] in tests],
                "single_test_volume_tail":tail_params,
                "preliminary_capacity": preliminary_capacity.summary(prior),
                "hr_model": hr_model,
                "speed_zones": zone_profile,
                "boundary_test_keys": [e["entry_key"] for e in entries if e["payload"] in boundary_tests],
                "boundary_test_count": len(boundary_tests),
                "historical_calibration": historical_calibration,
                "dosing_model": dosing,
                "source_generation_id": calendar.get("generation_id"), "source_revision": calendar.get("revision")}
    window=[min(t["duration_s"] for t in tests),max(t["duration_s"] for t in tests)] if tests else None
    def prediction(t):
        v=tuned.speed(t)*3.6
        hr=None;meta={"hr_prediction_source":None,"hr_prediction_reason":None,"zone":None}
        if predictor:
            try:
                hr=predictor.hr_for_duration(t);meta=predictor.metadata(hr)
            except ValueError:pass
        exact=any(math.isclose(t,test["duration_s"],rel_tol=1e-10) for test in tests)
        evidence="MEASURED" if exact else "INTERPOLATED" if window and window[0]<=t<=window[1] else "EXTRAPOLATED" if tests else "ESTIMATED"
        baseline = base_curve.speed(t)*3.6 if training_fit else None
        if baseline is not None and v > baseline*(1+1e-10):
            evidence = "TRAINING_ESTIMATE"
        point_meta=tuned.point_metadata(t) if hasattr(tuned,"point_metadata") else {}
        if point_meta.get("regression_tail"):
            evidence = "EXTRAPOLATED"
        return {"duration_s":t,"speed_kmh":v,"distance_m":t*v/3.6,"estimated_hr_bpm":hr,
                **({"base_speed_kmh":baseline} if baseline is not None else {}),
                "evidence":evidence,"capped":bool(point_meta.get("extrapolation_capped")),
                "speed_role":speed_role,"initial_heuristic":initial_active,
                **({"is_estimated": True, "calibration_eligible": False} if initial_active else {}),**meta}
    output=None
    prediction_error=None
    supplied=sum(v is not None for v in (duration_s,distance_m,speed_kmh,hr_bpm))
    if supplied>1: raise HTTPException(422,"Choose one prediction input")
    if supplied:
        if tuned is None:
            prediction_error=model_error or "ABSOLUTE_SPEED_EVIDENCE_REQUIRED"
        else:
            try:
                if hr_bpm is not None:
                    if predictor is None:raise ValueError("HR profile required")
                    t=predictor.duration(hr_bpm)
                else:
                    t=duration_s if duration_s is not None else tuned.inverse(distance_m,distance=True) if distance_m is not None else tuned.inverse(speed_kmh/3.6)
                output=prediction(t)
            except ValueError:
                if predictor is not None and (hr_bpm is not None or speed_kmh is not None):
                    try:
                        velocity = predictor.speed_for_hr(hr_bpm) if hr_bpm is not None else speed_kmh
                        pulse = hr_bpm if hr_bpm is not None else predictor.hr_for_speed(velocity)
                        output = {"duration_s": None, "distance_m": None, "speed_kmh": velocity,
                            "estimated_hr_bpm": pulse, "evidence": "ACCOUNTING_PROFILE_ESTIMATE", "capped": False,
                            "speed_role":speed_role,"initial_heuristic":initial_active,
                            **({"is_estimated": True, "calibration_eligible": False} if initial_active else {}),
                            "capacity_reason": "OUTSIDE_CURVE_DURATION_DOMAIN", **predictor.metadata(pulse)}
                    except ValueError:
                        prediction_error="OUTSIDE_PREDICTION_RANGE"
                else:
                    prediction_error="OUTSIDE_PREDICTION_RANGE"
    metadata=speed_duration.model_metadata(tuned) if tuned else {}
    from biathlon import speed_zones
    direct_cs = speed_duration.critical_speed(tests) if not model_error else {"status":"INCONSISTENT_TESTS","count":len(tests)}
    standardized_cs = (speed_duration.standardized_critical_speed(tests, base_curve if training_fit else tuned)
        if tuned and not initial_active else {"status":"UNAVAILABLE","points":[]})
    points=[prediction(math.exp(tuned._x[0]+(tuned._x[-1]-tuned._x[0])*i/180)) for i in range(181)] if tuned else []
    # Include the exact real anchors in the chart as well as its plotting grid.
    by_duration={p["duration_s"]:p for p in points}
    if tuned:
        by_duration.update({t["duration_s"]:prediction(t["duration_s"]) for t in tests})
    points=[by_duration[t] for t in sorted(by_duration)]
    limited_tails=[]
    if window:
        if any(p["capped"] and p["duration_s"]<window[0] for p in points):limited_tails.append("SHORT")
        if any(p["capped"] and p["duration_s"]>window[1] for p in points):limited_tails.append("LONG")
    return {"schema_version":"speed-model-v1","model_version":metadata.get("model_version",speed_duration.VERSION),"sport":sport,"sports":sports,
        **initial_metadata,
        "sport_hr_policy":sport_hr_policy(sport,settings.zone_bounds_bpm,settings.hrmax_bpm),
        "speed_correction":{"model_version":vflat_version,"config_version":vflat_config},
        "test_window":{"start":start.isoformat(),"end":test_end.isoformat()},
        "historical_calibration": historical_calibration,
        "candidate_activities": offers if include_candidates and not initial_active else [],
        "index_window":index_window,"index_freshness":index_freshness,
        "activities":[{"activity_ref":a["activity_ref"],"name":a.get("name") or a["sport"],"day":a.get("local_date"),"sport":a["sport"],"elapsed_s":a.get("elapsed_time_s")} for a in activities],
        "status":model_status,
        "tests":entries,"active_test_count":len(tests),"exploratory_test_count":exploratory_count,
        "active_test_keys":[e["entry_key"] for e in entries if e["payload"] in tests],
        "boundary_test_keys":[e["entry_key"] for e in entries if e["payload"] in boundary_tests],
        "boundary_test_count":len(boundary_tests),
        "points":points,"dosing_model":dosing,"curve_metadata":{"mode":metadata.get("calibration_mode","UNAVAILABLE"),
            "speed_role":speed_role,"initial_heuristic":initial_active,
            "absolute_speed_available":tuned is not None,"measured_window_s":window,
            "cap_percent":5 if metadata.get("additional_corridor_fraction")==.05 else None,
            "limited_tails":limited_tails,"reasons":[model_error] if model_error else [],
            "normative_version":speed_duration.NORMATIVE_VERSION},
        "volume_scope":"ALL_SPORTS","volume_weekly_min":volumes,"history_days":volume_evidence["days"],
        "volume_history_basis":volume_evidence["basis"],"total_weekly_minutes":volume_evidence["total_weekly_minutes"],
        "hr_zone_source":getattr(settings,"hr_zone_source","MANUAL"),
        "zone_corrections":dict(zip(volumes,corrections)),"correction_applied_fraction":correction_fraction,
        "correction_volume_weekly_min":correction_volumes,"single_test_volume_tail":tail_params,
        "preliminary_capacity":preliminary_capacity.summary(prior),
        "calibration_diagnostics":preliminary_capacity.calibration_diagnostics(prior,tests) if not model_error else {"model_error":model_error},
        "functional_profile":build_functional_profile(None if initial_active else tuned,tests,zone_weekly_min=volumes,exposure_source=volume_evidence["basis"]),
        "critical_speed":{**direct_cs, "standardized":standardized_cs}, "speed_zones":zone_profile,
        "prediction":output,"prediction_error":prediction_error,"warnings":list(dict.fromkeys(warnings)),"source_generation_id":calendar.get("generation_id"),
        "source_revision":calendar.get("revision"),"hr_speed_range_kmh":list(predictor.speed_range) if predictor else None,
        "hr_model":hr_model,"index_summary":indices,"index_admission":admission,
        "volume_position_basis":"EXPERT_DURATION"}


def _speed_volume_evidence(source, activities, today):
    """Measured exposure and actual duration stay separate from estimated zones."""
    from .activity_catalog import calendar_item

    def valid(value):
        return isinstance(value,(int,float)) and not isinstance(value,bool) and math.isfinite(value) and value>=0

    first=max(date.fromisoformat(source.get("period_start",today.isoformat())),today-timedelta(days=40))
    last=min(date.fromisoformat(source.get("period_end",today.isoformat())),today-timedelta(days=1))
    days=max(0,(last-first).days+1)
    zones={z:None for z in speed_duration.VOLUME_RANGES_MIN}
    if not days:
        return {"zone_weekly_q":zones,"total_weekly_minutes":None,"days":0,"basis":"UNAVAILABLE"}
    source_activities=source.get("activities",[])
    measured=[a for a in source_activities if first.isoformat()<=a["date"]<=last.isoformat() and a.get("sport")!="WeightTraining"]
    catalog=[a for a in activities if first.isoformat()<=a.get("local_date","")<=last.isoformat() and a.get("sport")!="WeightTraining"]
    observed={a.get("activity_ref") or f"snapshot-{i}":a for i,a in enumerate(measured)}
    catalog_by_ref={a["activity_ref"]:a for a in catalog}
    extra_refs=set(catalog_by_ref)-set(observed)
    quality=source.get("quality") or {}

    # Aggregate flags can include older activities outside this window. Resolve
    # their identities first; only unexplained flags remain global uncertainty.
    quality_refs={status:set() for status in ("limited","excluded")}
    source_start,source_end=source.get("period_start",""),source.get("period_end",today.isoformat())
    for group,rows,day_key in (("snapshot",source_activities,"date"),("catalog",activities,"local_date")):
        for i,a in enumerate(rows):
            if source_start<=a.get(day_key,"")<=source_end and a.get("quality_status") in quality_refs:
                quality_refs[a["quality_status"]].add(a.get("activity_ref") or f"{group}-{i}")
    unexplained={status:max(0,quality.get(f"{status}_activities",0)-len(refs)) for status,refs in quality_refs.items()}
    incomplete_hr=bool(extra_refs or any(unexplained.values()) or any(
        a.get("quality_status") in {"limited","excluded","provider_missing"}
        or (a.get("hr_coverage_percent") is not None and
            (not valid(a["hr_coverage_percent"]) or a["hr_coverage_percent"]==0))
        for a in [*measured,*catalog]))
    all_zones_complete=not incomplete_hr
    # Every activity needs exactly one valid record per zone. Missing or invalid
    # rows are unknown, not zero; positive partial sums are explicit lower totals.
    tail_zones = {}
    independent = []
    for activity in measured:
        ledger = activity.get("load_source") or {}
        seconds = ledger.get("source_seconds") or {}
        hr_only = (ledger.get("leading_indicator") == "HEART_RATE"
                   and valid(seconds.get("HEART_RATE")) and seconds["HEART_RATE"] > 0
                   and seconds.get("SPEED") == 0)
        if hr_only or (not seconds and ledger.get("calibration_eligible") is not False
                       and activity.get("quality_status") not in {"limited", "excluded", "provider_missing"}
                       and (activity.get("hr_coverage_percent") or 0) > 0):
            independent.append(activity)
    for z in zones:
        values=[]
        complete=not incomplete_hr
        for a in measured:
            if (a.get("load_source") or {}).get("calibration_eligible") is False:
                # Accounting estimates may dose training, but never position
                # the curve that generated those same HR/speed estimates.
                complete = False
                continue
            rows=[r for r in a.get("zones",[]) if r.get("zone")==z]
            if len(rows)==1 and valid(rows[0].get("equivalent_time_min")):
                values.append(rows[0]["equivalent_time_min"])
            else:
                complete=False
        all_zones_complete=all_zones_complete and complete
        if complete or sum(values)>0:zones[z]=7*sum(values)/days
        if independent and len(independent) == len(measured) and not extra_refs and not any(unexplained.values()):
            rows_by_activity = [[row.get("equivalent_time_min") for row in a.get("zones", [])
                                 if row.get("zone") == z] for a in independent]
            if all(len(row) == 1 and valid(row[0]) for row in rows_by_activity):
                tail_zones[z] = 7*sum(row[0] for row in rows_by_activity)/days
    durations={}
    duration_sources={}
    missing=set()
    for key,a in observed.items():
        value=a.get("duration_min")
        if valid(value):
            durations[key]=value
            duration_sources[key]="CANONICAL_DURATION"
        else:missing.add(key)
    # Preserve canonical time and only fill missing values from the same pinned
    # calendar. Its standard serializer shares moving/recording/elapsed precedence.
    for key,a in catalog_by_ref.items():
        if key in durations:continue
        value=a.get("duration_min")
        duration_source="CATALOG_DURATION"
        if not valid(value):
            candidate={**a}
            for key_name in ("moving_time_s","recording_time_s","elapsed_time_s"):
                if not valid(candidate.get(key_name)):candidate[key_name]=None
            canonical=candidate.get("canonical_summary")
            if isinstance(canonical,dict) and not valid(canonical.get("duration_min")):
                candidate["canonical_summary"]={**canonical,"duration_min":None}
            value=calendar_item(candidate)["duration_min"]
            if isinstance(canonical,dict) and valid(canonical.get("duration_min")):
                duration_source="CATALOG_CANONICAL_DURATION"
            elif candidate.get("moving_time_s"):
                duration_source="CATALOG_MOVING_TIME"
            elif candidate.get("recording_time_s"):
                duration_source="CATALOG_RECORDING_TIME"
            else:duration_source="CATALOG_ELAPSED_TIME"
        if valid(value):
            durations[key]=value
            duration_sources[key]=duration_source
            missing.discard(key)
        else:missing.add(key)
    # Without activity identity, combining two lists could count a workout twice.
    ambiguous_identity=bool(catalog and any(not a.get("activity_ref") for a in measured))
    total=None if missing or unexplained["excluded"] or ambiguous_identity else 7*sum(durations.values())/days
    basis="HR_MEASURED" if all_zones_complete else "HR_PARTIAL" if any(v is not None and v>0 for v in zones.values()) else "TOTAL_DURATION" if total is not None else "UNAVAILABLE"
    warnings=(["ELAPSED_ONLY_DURATION_ESTIMATE"] if "CATALOG_ELAPSED_TIME" in duration_sources.values() else [])
    return {"zone_weekly_q":zones,"tail_weekly_minutes":tail_zones,"total_weekly_minutes":total,"days":days,"basis":basis,
            "duration_sources":duration_sources,"missing_duration_refs":sorted(missing),
            "unexplained_quality_counts":unexplained,"warnings":warnings}
