"""Models HTTP routes."""

import re
from datetime import date
from typing import Annotated
from uuid import UUID
from fastapi import Header, HTTPException, Query, Response
from ..oauth_store import PersistentStoreFailure
from .. import model_service, reserve_inbox, segment_reserve
from ..model_schemas import RecoveryConfigInput, SpeedTestInput, ManualSpeedTestInput
from fastapi import APIRouter
from .. import dependencies

from ..prepared_views import endpoint as prepared_endpoint

router = APIRouter()


@router.get("/api/v2/athlete/models/speed-load")
@prepared_endpoint("speed-load")
def speed_load_history(sport: str | None = None,
    as_of: date | None = None,
    period_start: date | None = None, period_end: date | None = None,
    authorization: Annotated[str | None, Header()] = None,
    athlete_alias: Annotated[str | None, Header(alias="X-OnFlows-Athlete-Alias")] = None):
    from ..speed_load import history_view
    alias=dependencies.model_alias(authorization,athlete_alias)
    try:
        dates = {"period_start": period_start, "period_end": period_end} if period_start is not None or period_end is not None else {}
        if as_of is not None:
            dates["as_of"] = as_of
        return history_view(dependencies.repository(),alias,sport,**dates)
    except PersistentStoreFailure as exc:
        raise HTTPException(503,"Speed load sources are unavailable") from exc


@router.get("/api/v2/athlete/models/speed-history")
@prepared_endpoint("speed-history")
def speed_history(sport: str | None = None,
    authorization: Annotated[str | None, Header()] = None,
    athlete_alias: Annotated[str | None, Header(alias="X-OnFlows-Athlete-Alias")] = None):
    from datetime import date
    from ..speed_zone_history import exposure_history
    alias = dependencies.model_alias(authorization,athlete_alias)
    try:
        repository = dependencies.repository()
        view = model_service.speed_view(repository,alias,sport)
        return exposure_history(repository,alias,view,date.fromisoformat(view["index_window"]["end"]))
    except PersistentStoreFailure as exc:
        raise HTTPException(503,"Speed exposure sources are unavailable") from exc


@router.get("/api/v2/athlete/models/recovery")
def recovery_configuration(authorization: Annotated[str | None, Header()] = None,
    athlete_alias: Annotated[str | None, Header(alias="X-OnFlows-Athlete-Alias")] = None):
    alias = dependencies.model_alias(authorization, athlete_alias)
    try:
        return model_service.ModelStore(dependencies.repository()).config(alias)
    except PersistentStoreFailure as exc:
        raise HTTPException(503,"Model settings are unavailable") from exc


@router.put("/api/v2/athlete/models/recovery")
def save_recovery_configuration(body: RecoveryConfigInput,
    authorization: Annotated[str | None, Header()] = None,
    athlete_alias: Annotated[str | None, Header(alias="X-OnFlows-Athlete-Alias")] = None,
    actor: Annotated[UUID | None, Header(alias="X-OnFlows-Actor-Id")] = None):
    alias = dependencies.model_alias(authorization, athlete_alias)
    if actor is None: raise HTTPException(401,"Actor session is required")
    try:
        return model_service.save_config(dependencies.repository(),alias,body,actor)
    except PersistentStoreFailure as exc:
        raise HTTPException(503,"Model settings could not be saved") from exc


@router.get("/api/v2/athlete/models/speed")
@prepared_endpoint("speed")
def speed_model(sport: str | None = None, duration_s: float | None = None,
    distance_m: float | None = None, speed_kmh: float | None = None, hr_bpm: float | None = None,
    initial_history_days: Annotated[int | None, Query(ge=7, le=28)] = None,
    authorization: Annotated[str | None, Header()] = None,
    athlete_alias: Annotated[str | None, Header(alias="X-OnFlows-Athlete-Alias")] = None):
    alias = dependencies.model_alias(authorization, athlete_alias)
    try:
        return model_service.speed_view(dependencies.repository(),alias,sport,duration_s=duration_s,distance_m=distance_m,speed_kmh=speed_kmh,hr_bpm=hr_bpm,
            initial_history_days=initial_history_days,include_candidates=True)
    except PersistentStoreFailure as exc:
        raise HTTPException(503,"Speed model sources are unavailable") from exc


@router.get("/api/v2/athlete/models/segment-reserve-prompts")
def pending_segment_reserve(response: Response,
    authorization: Annotated[str | None, Header()] = None,
    athlete_alias: Annotated[str | None, Header(alias="X-OnFlows-Athlete-Alias")] = None,
    actor: Annotated[UUID | None, Header(alias="X-OnFlows-Actor-Id")] = None):
    alias = dependencies.model_alias(authorization, athlete_alias)
    if actor is None:
        raise HTTPException(401, "Actor session is required")
    try:
        response.headers["Cache-Control"] = "private, no-store"
        return {"prompts": segment_reserve.dashboard_prompts(dependencies.repository(), alias, actor)}
    except PersistentStoreFailure as exc:
        raise HTTPException(503, "Reserve prompts are unavailable") from exc


@router.get("/api/v2/athlete/notifications")
def get_notifications(response: Response,
    authorization: Annotated[str | None, Header()] = None,
    athlete_alias: Annotated[str | None, Header(alias="X-OnFlows-Athlete-Alias")] = None,
    actor: Annotated[UUID | None, Header(alias="X-OnFlows-Actor-Id")] = None,
    page: Annotated[int, Query(ge=1, le=1000)] = 1):
    alias = dependencies.model_alias(authorization, athlete_alias)
    if actor is None:
        raise HTTPException(401, "Actor session is required")
    try:
        response.headers["Cache-Control"] = "private, no-store"
        return reserve_inbox.read(dependencies.repository(), alias, actor, page)
    except PersistentStoreFailure as exc:
        raise HTTPException(503, "Notifications are unavailable") from exc


@router.put("/api/v2/athlete/models/segment-reserve")
def save_segment_reserve(body: segment_reserve.SegmentReserveInput,
    authorization: Annotated[str | None, Header()] = None,
    athlete_alias: Annotated[str | None, Header(alias="X-OnFlows-Athlete-Alias")] = None,
    actor: Annotated[UUID | None, Header(alias="X-OnFlows-Actor-Id")] = None):
    alias = dependencies.model_alias(authorization, athlete_alias)
    if actor is None:
        raise HTTPException(401, "Actor session is required")
    try:
        return segment_reserve.save(dependencies.repository(), alias, body, actor)
    except PersistentStoreFailure as exc:
        raise HTTPException(503, "Segment reserve could not be saved") from exc


@router.put("/api/v2/athlete/models/speed-test")
def save_speed_test(body: SpeedTestInput,
    authorization: Annotated[str | None, Header()] = None,
    athlete_alias: Annotated[str | None, Header(alias="X-OnFlows-Athlete-Alias")] = None,
    actor: Annotated[UUID | None, Header(alias="X-OnFlows-Actor-Id")] = None):
    alias = dependencies.model_alias(authorization, athlete_alias)
    if actor is None: raise HTTPException(401,"Actor session is required")
    try:
        return model_service.save_test(dependencies.repository(),alias,body,actor)
    except PersistentStoreFailure as exc:
        raise HTTPException(503,"Speed test could not be saved") from exc


@router.put("/api/v2/athlete/models/speed-test-manual")
def save_manual_speed_test(body: ManualSpeedTestInput,
    authorization: Annotated[str | None, Header()] = None,
    athlete_alias: Annotated[str | None, Header(alias="X-OnFlows-Athlete-Alias")] = None,
    actor: Annotated[UUID | None, Header(alias="X-OnFlows-Actor-Id")] = None):
    alias = dependencies.model_alias(authorization, athlete_alias)
    if actor is None: raise HTTPException(401,"Actor session is required")
    try:
        return model_service.save_manual_test(dependencies.repository(),alias,body,actor)
    except PersistentStoreFailure as exc:
        raise HTTPException(503,"Speed test could not be saved") from exc


@router.get("/api/v2/athlete/models/speed-preview")
@prepared_endpoint("speed-preview")
def speed_test_preview(activity_ref: str, start_s: int | None = None, duration_s: int | None = None, test_mode: str = "STRICT",
    authorization: Annotated[str | None, Header()] = None,
    athlete_alias: Annotated[str | None, Header(alias="X-OnFlows-Athlete-Alias")] = None):
    from ..speed_segments import preview
    alias = dependencies.model_alias(authorization, athlete_alias)
    if not re.fullmatch(r"act_[a-f0-9]{32}", activity_ref):
        raise HTTPException(422, "Invalid activity reference")
    if ((start_s is None) != (duration_s is None) or
        start_s is not None and not 0 <= start_s <= 172800 or
        duration_s is not None and not 11 <= duration_s <= 43516):
        raise HTTPException(422, "Invalid segment bounds")
    try:
        return preview(dependencies.repository(), alias, activity_ref, start_s, duration_s, test_mode)
    except PersistentStoreFailure as exc:
        raise HTTPException(503, "Speed test preview is unavailable") from exc
