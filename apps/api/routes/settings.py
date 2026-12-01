"""Settings HTTP routes."""

from dataclasses import replace
from datetime import date
from hashlib import sha256
import json
import math
import logging
import os
from typing import Annotated
from uuid import UUID, uuid4
from fastapi import Header, HTTPException
from biathlon.methodology import CANONICAL_METHODOLOGY_VERSION, canonical_methodology
from biathlon.hr_zones import bounds_from_hrmax, edit_ranges, validate_percentages
from ..cloud import (
    MESOCYCLE_ACCENT_COMPONENTS,
    AthleteMesocycleAccentPreferences,
    AthleteModelSettings,
    AthletePlanningCalendar,
    AthletePlanningCalendarEvent,
    AthletePlanningProfile,
    planning_generation_context,
)
from ..oauth_store import PersistentStoreFailure, SupabasePilotRepository
from ..schemas import (
    AthleteSettingsInput,
    AthleteSettingsResponse,
    AthletePlanningProfileInput,
    AthletePlanningProfileResponse,
    MesocycleAccentPreferencesInput,
    MesocycleAccentPreferencesResponse,
    MesocycleAccentResolution,
    PlanningCalendarInput,
    PlanningCalendarResponse,
    PlanningGenerationContext,
    PlanningMethodologyMetadata,
)
from fastapi import APIRouter
from .. import dependencies

router = APIRouter()
logger = logging.getLogger(__name__)


def _automatic_hr_zone_percentages():
    from biathlon.zone_profile import HR_PERCENTAGES
    return HR_PERCENTAGES


def _settings_response(settings):
    return AthleteSettingsResponse(
        configured=settings is not None,
        hr_zone_edit_reference_bpm=settings.zone_edit_reference if settings else None,
        hr_zone_bounds_bpm=settings.zone_bounds_bpm if settings else None,
        timezone=settings.timezone if settings else None,
        hrmax_bpm=settings.hrmax_bpm if settings else None,
        hr_zone_source=settings.hr_zone_source if settings else None,
        hr_zone_percentages=settings.hr_zone_percentages if settings else None,
        automatic_hr_zone_percentages=_automatic_hr_zone_percentages(),
        age_years=settings.age_years if settings else None,
        leading_indicator=settings.leading_indicator if settings else "HEART_RATE",
        hrmax_source=settings.hrmax_source if settings else None,
        hrmax_observation=dict(settings.hrmax_observation) if settings and settings.hrmax_observation else None,
        hrmax_effective_from=(settings.hr_history[-1]["from"] if settings and settings.hr_history else None),
    )


def _resolve_settings(body, previous):
    from biathlon.hrmax import tanaka
    age = body.age_years if body.age_years is not None else previous.age_years if previous else None
    maximum = body.hrmax_bpm
    maximum_source = "MANUAL"
    observation = None
    if maximum is None:
        if previous and previous.hrmax_bpm is not None and previous.hrmax_source != "TANAKA":
            maximum, maximum_source, observation = previous.hrmax_bpm, previous.hrmax_source, previous.hrmax_observation
        elif age is not None:
            maximum, maximum_source = tanaka(age), "TANAKA"
        elif previous:
            maximum, maximum_source, observation = previous.hrmax_bpm, previous.hrmax_source, previous.hrmax_observation
    elif previous and maximum == previous.hrmax_bpm:
        maximum_source, observation = previous.hrmax_source, previous.hrmax_observation
    source = body.hr_zone_source
    if source is None:
        source = "MANUAL" if body.hr_zone_bounds_bpm is not None else (
            previous.hr_zone_source if previous else "AUTOMATIC_HRMAX"
        )
    reference = None
    if source == "AUTOMATIC_HRMAX":
        percentages = _automatic_hr_zone_percentages()
        if percentages is None:
            raise ValueError("An expert HRmax zone scheme has not been configured")
        bounds = bounds_from_hrmax(maximum, percentages)
    else:
        percentages = None
        bounds = body.hr_zone_bounds_bpm
        if bounds is None and previous:
            bounds = previous.zone_bounds_bpm
        if bounds is None:
            raise ValueError("Manual HR zone boundaries are required")
        if previous and previous.hr_zone_source == "MANUAL":
            reference = previous.zone_edit_reference
        if maximum is None:
            if not previous or bounds[1:5] != previous.zone_bounds_bpm[1:5]:
                raise ValueError("За корекция на границите въведете максимален пулс или възраст.")
        else:
            if not 30 <= maximum <= 240:
                raise ValueError("Максималният пулс трябва да е между 30 и 240 уд./мин.")
            if reference is None:
                reference = bounds_from_hrmax(maximum, _automatic_hr_zone_percentages())[1:5]
            ranges = edit_ranges(maximum, reference)
            for zone, (value, (low, high)) in enumerate(zip(bounds[1:5], ranges), 2):
                if low > high:
                    raise ValueError(f"Изходната граница за Z{zone} е несъвместима с този максимален пулс. Изберете автоматичните зони.")
                if not low <= value <= high:
                    raise ValueError(f"Началото на Z{zone} трябва да е между {low} и {high} уд./мин.")
            bounds = (math.floor(.45*maximum+.5), *bounds[1:5], maximum)
    resolved = AthleteModelSettings(
        tuple(bounds), body.timezone.strip(), maximum, source, percentages,
        age_years=age, leading_indicator=body.leading_indicator or (previous.leading_indicator if previous else "HEART_RATE"),
        hrmax_source=maximum_source, hrmax_observation=observation,
        manual_zone_reference_bpm=reference,
        hr_history=previous.hr_history if previous else (),
        hr_settings_revision=previous.hr_settings_revision if previous else None,
        hr_recompute_from=previous.hr_recompute_from if previous else None,
    ).validate()
    from ..hr_settings_history import effective_date
    if previous and (resolved.hrmax_bpm != previous.hrmax_bpm or resolved.zone_bounds_bpm != previous.zone_bounds_bpm
                     or resolved.hr_zone_source != previous.hr_zone_source or resolved.hr_zone_percentages != previous.hr_zone_percentages):
        resolved = replace(resolved, hrmax_apply_from=effective_date(body, resolved))
    return resolved


@router.get("/api/v2/athlete/settings", response_model=AthleteSettingsResponse)
def athlete_settings(
    authorization: Annotated[str | None, Header()] = None,
    athlete_alias: Annotated[
        str | None, Header(alias="X-OnFlows-Athlete-Alias")
    ] = None,
):
    dependencies.authorize(authorization)
    try:
        settings = dependencies.repository().athlete_settings(dependencies.validated_alias(athlete_alias))
    except PersistentStoreFailure as exc:
        raise HTTPException(
            status_code=503, detail="Persistent server storage is unavailable"
        ) from exc
    return _settings_response(settings)


@router.put("/api/v2/athlete/settings", response_model=AthleteSettingsResponse)
def update_athlete_settings(
    body: AthleteSettingsInput,
    authorization: Annotated[str | None, Header()] = None,
    athlete_alias: Annotated[
        str | None, Header(alias="X-OnFlows-Athlete-Alias")
    ] = None,
):
    dependencies.authorize(authorization)
    resolved_alias = dependencies.validated_alias(athlete_alias)
    try:
        repository = dependencies.repository()
        connection = repository.connection(resolved_alias)
        if connection is None or connection.status != "CONNECTED":
            raise HTTPException(status_code=409, detail="Intervals profile is not connected")
        settings = _resolve_settings(body, repository.athlete_settings(resolved_alias))
        repository.save_athlete_settings(resolved_alias, settings)
        settings = repository.athlete_settings(resolved_alias) or settings
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except PersistentStoreFailure as exc:
        raise HTTPException(
            status_code=503, detail="Persistent server storage is unavailable"
        ) from exc
    return _settings_response(settings)


@router.get(
    "/api/v2/planning/methodology",
    response_model=PlanningMethodologyMetadata,
)
def planning_methodology(
    authorization: Annotated[str | None, Header()] = None,
):
    dependencies.authorize(authorization)
    return PlanningMethodologyMetadata.model_validate(canonical_methodology())


@router.get(
    "/api/v2/athlete/planning-profile",
    response_model=AthletePlanningProfileResponse,
)
def athlete_planning_profile(
    authorization: Annotated[str | None, Header()] = None,
    athlete_alias: Annotated[
        str | None, Header(alias="X-OnFlows-Athlete-Alias")
    ] = None,
):
    dependencies.authorize(authorization)
    try:
        profile = dependencies.repository().athlete_planning_profile(
            dependencies.validated_alias(athlete_alias)
        )
    except PersistentStoreFailure as exc:
        raise HTTPException(
            status_code=503, detail="Persistent server storage is unavailable"
        ) from exc
    if profile is None:
        return AthletePlanningProfileResponse(configured=False)
    return AthletePlanningProfileResponse(
        configured=True,
        profile=AthletePlanningProfileInput.model_validate(profile.to_payload()),
    )


@router.put(
    "/api/v2/athlete/planning-profile",
    response_model=AthletePlanningProfileResponse,
)
def update_athlete_planning_profile(
    body: AthletePlanningProfileInput,
    authorization: Annotated[str | None, Header()] = None,
    athlete_alias: Annotated[
        str | None, Header(alias="X-OnFlows-Athlete-Alias")
    ] = None,
):
    dependencies.authorize(authorization)
    resolved_alias = dependencies.validated_alias(athlete_alias)
    try:
        profile = AthletePlanningProfile(
            schema_version=body.schema_version,
            season_start=body.season_start,
            season_end=body.season_end,
            annual_target_hours=body.annual_target_hours,
            sessions_per_week=body.sessions_per_week,
            rest_days=body.rest_days,
            double_session_days=body.double_session_days,
            long_session_day=body.long_session_day,
            intensity_days=body.intensity_days,
            strength_days=body.strength_days,
            max_key_sessions_per_week=body.max_key_sessions_per_week,
            mesocycle_anchor_date=body.mesocycle_anchor_date,
            mesocycle_length_weeks=body.mesocycle_length_weeks,
            camp_default_accent_limit=body.camp_default_accent_limit,
            double_threshold_enabled=body.double_threshold_enabled,
            double_threshold_day=body.double_threshold_day,
            double_threshold_components=body.double_threshold_components,
        ).validate()
    except ValueError as exc:
        raise HTTPException(
            status_code=422, detail="Planning profile values are inconsistent"
        ) from exc
    try:
        repository = dependencies.repository()
        if repository.athlete_settings(resolved_alias) is None:
            raise HTTPException(
                status_code=409,
                detail="Athlete HR zones and timezone must be configured first",
            )
        repository.save_athlete_planning_profile(resolved_alias, profile)
    except PersistentStoreFailure as exc:
        raise HTTPException(
            status_code=503, detail="Persistent server storage is unavailable"
        ) from exc
    return AthletePlanningProfileResponse(
        configured=True,
        profile=AthletePlanningProfileInput.model_validate(profile.to_payload()),
    )


def _mesocycle_accent_response(
    preferences: AthleteMesocycleAccentPreferences | None,
) -> MesocycleAccentPreferencesResponse:
    if preferences is None:
        return MesocycleAccentPreferencesResponse(configured=False)
    return MesocycleAccentPreferencesResponse(
        configured=True,
        preferences=MesocycleAccentPreferencesInput.model_validate(
            preferences.to_payload()
        ),
        resolution=MesocycleAccentResolution.model_validate(
            {
                "methodology_version": CANONICAL_METHODOLOGY_VERSION,
                **preferences.resolution_preview(),
            }
        ),
    )


@router.get(
    "/api/v2/athlete/mesocycle-accent-preferences",
    response_model=MesocycleAccentPreferencesResponse,
)
def athlete_mesocycle_accent_preferences(
    authorization: Annotated[str | None, Header()] = None,
    athlete_alias: Annotated[
        str | None, Header(alias="X-OnFlows-Athlete-Alias")
    ] = None,
):
    dependencies.authorize(authorization)
    try:
        preferences = dependencies.repository().athlete_mesocycle_accent_preferences(
            dependencies.validated_alias(athlete_alias)
        )
    except PersistentStoreFailure as exc:
        raise HTTPException(
            status_code=503, detail="Persistent server storage is unavailable"
        ) from exc
    return _mesocycle_accent_response(preferences)


@router.put(
    "/api/v2/athlete/mesocycle-accent-preferences",
    response_model=MesocycleAccentPreferencesResponse,
)
def update_athlete_mesocycle_accent_preferences(
    body: MesocycleAccentPreferencesInput,
    authorization: Annotated[str | None, Header()] = None,
    athlete_alias: Annotated[
        str | None, Header(alias="X-OnFlows-Athlete-Alias")
    ] = None,
):
    dependencies.authorize(authorization)
    resolved_alias = dependencies.validated_alias(athlete_alias)
    selected = set(body.manual_components)
    try:
        if len(selected) != len(body.manual_components):
            raise ValueError("manual mesocycle accents must be unique")
        preferences = AthleteMesocycleAccentPreferences(
            schema_version=body.schema_version,
            accent_mode=body.accent_mode,
            accent_limit=body.accent_limit,
            manual_components=tuple(
                component
                for component in MESOCYCLE_ACCENT_COMPONENTS
                if component in selected
            ),
        ).validate()
    except ValueError as exc:
        raise HTTPException(
            status_code=422,
            detail="Mesocycle accent preferences are inconsistent",
        ) from exc
    try:
        repository = dependencies.repository()
        if repository.athlete_planning_profile(resolved_alias) is None:
            raise HTTPException(
                status_code=409,
                detail="Athlete planning profile must be configured first",
            )
        repository.save_athlete_mesocycle_accent_preferences(
            resolved_alias, preferences
        )
    except PersistentStoreFailure as exc:
        raise HTTPException(
            status_code=503, detail="Persistent server storage is unavailable"
        ) from exc
    return _mesocycle_accent_response(preferences)


def _planning_calendar_response(
    repository: SupabasePilotRepository,
    athlete_alias: str,
    calendar: AthletePlanningCalendar | None,
    revision: int | None = None,
) -> PlanningCalendarResponse:
    # Match latest()'s storage mode. Calendar readiness only checks for presence.
    read_reference = (
        repository.active_analysis_metadata
        if getattr(repository, "_generation_reads", False)
        else repository.latest
    )
    context = planning_generation_context(
        calendar=calendar,
        profile=repository.athlete_planning_profile(athlete_alias),
        accent_preferences=repository.athlete_mesocycle_accent_preferences(
            athlete_alias
        ),
        training_snapshot=read_reference(athlete_alias),
        as_of=date.today(),
    )
    return PlanningCalendarResponse(
        configured=calendar is not None,
        calendar=(
            PlanningCalendarInput.model_validate(calendar.to_payload())
            if calendar is not None
            else None
        ),
        context=PlanningGenerationContext.model_validate(context),
        revision=revision,
    )


@router.get(
    "/api/v2/athlete/planning-calendar",
    response_model=PlanningCalendarResponse,
)
def athlete_planning_calendar(
    authorization: Annotated[str | None, Header()] = None,
    athlete_alias: Annotated[
        str | None, Header(alias="X-OnFlows-Athlete-Alias")
    ] = None,
):
    dependencies.authorize(authorization)
    resolved_alias = dependencies.validated_alias(athlete_alias)
    try:
        repository = dependencies.repository()
        snapshot_reader = getattr(repository, "athlete_planning_calendar_snapshot", None)
        if callable(snapshot_reader):
            snapshot = snapshot_reader(resolved_alias)
            return _planning_calendar_response(repository, resolved_alias, snapshot["calendar"], snapshot["revision"])
        # Repository test doubles and immutable legacy projections do not expose
        # a mutable calendar revision; forms cannot save without that revision.
        calendar = repository.athlete_planning_calendar(resolved_alias)
        return _planning_calendar_response(repository, resolved_alias, calendar)
    except PersistentStoreFailure as exc:
        raise HTTPException(
            status_code=503, detail="Persistent server storage is unavailable"
        ) from exc


@router.put(
    "/api/v2/athlete/planning-calendar",
    response_model=PlanningCalendarResponse,
)
def update_athlete_planning_calendar(
    body: PlanningCalendarInput,
    authorization: Annotated[str | None, Header()] = None,
    athlete_alias: Annotated[
        str | None, Header(alias="X-OnFlows-Athlete-Alias")
    ] = None,
    actor: Annotated[UUID | None, Header(alias="X-OnFlows-Actor-Id")] = None,
    expected_revision: Annotated[int | None, Header(alias="X-OnFlows-Expected-Revision", ge=0)] = None,
    operation_id: Annotated[UUID | None, Header(alias="X-OnFlows-Operation-Id")] = None,
):
    dependencies.authorize(authorization)
    resolved_alias = dependencies.validated_alias(athlete_alias)
    if actor is None:
        raise HTTPException(401, "An authenticated actor is required")
    if expected_revision is None:
        raise HTTPException(422, "A current calendar revision is required")
    try:
        calendar = AthletePlanningCalendar(
            schema_version=body.schema_version,
            events=tuple(
                AthletePlanningCalendarEvent(
                    event_id=event.event_id,
                    event_type=event.event_type,
                    name=event.name,
                    start_date=event.start_date,
                    end_date=event.end_date,
                    race_course=event.race_course,
                )
                for event in body.events
            ),
        ).validate()
    except ValueError as exc:
        raise HTTPException(
            status_code=422, detail="Planning calendar values are inconsistent"
        ) from exc
    try:
        repository = dependencies.repository()
        if repository.athlete_settings(resolved_alias) is None:
            raise HTTPException(
                status_code=409,
                detail="Athlete HR zones and timezone must be configured first",
            )
        from ..assistant_planning_commands import prepare
        from ..assistant_commands import apply_prepared
        command = {"kind": "CALENDAR_REPLACE", "entry_key": "planning-calendar-v1",
                   "expected_revision": expected_revision, "patch": calendar.to_payload()}
        prepared = prepare(repository, resolved_alias, command["kind"], command["entry_key"],
                           command["patch"], expected_revision, actor)
        request_hash = sha256(json.dumps(command, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        receipt = apply_prepared(repository, resolved_alias, str(actor), str(operation_id or uuid4()),
                                 prepared, request_hash, origin="FORM")
        if receipt.get("saved") is not True:
            raise HTTPException(409, "The calendar changed; reload before saving")
        snapshot = repository.athlete_planning_calendar_snapshot(resolved_alias)
        result = _planning_calendar_response(repository, resolved_alias, snapshot["calendar"], snapshot["revision"])
        if result.revision != receipt.get("revision"):
            raise HTTPException(409, "The operation was saved but the calendar has since changed; reload")
        return result
    except PersistentStoreFailure as exc:
        raise HTTPException(
            status_code=503, detail="Persistent server storage is unavailable"
        ) from exc
