"""Profile-bound MCP tools for the saved daily plan and race calendar."""
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo
import json
from typing import Annotated, Literal
from uuid import uuid5, NAMESPACE_URL

from fastapi import HTTPException
from mcp import types
from mcp.server.fastmcp import Context
from pydantic import Field
from starlette.concurrency import run_in_threadpool

from . import assistant_commands, assistant_context, dependencies
from .assistant_planning_commands import calendar_state
from .oauth_store import PersistentStoreFailure
from .routes import chatgpt_oauth as oauth


def _pick(row, names):
    return {key: row[key] for key in names if key in row}


def _block(row):
    fields = ("kind", "label", "zone", "duration_s", "duration_min", "target_hr_bpm",
              "target_speed_kmh", "repeat_count", "recovery_type", "passive_rest", "instructions")
    result = _pick(row, fields)
    if "sequence" in row:
        result["sequence"] = [_block(item) for item in row["sequence"]]
    return result


def training_day(repo, alias, actor, rights, day):
    report = assistant_context.read(repo, alias, rights, {"kind": "day", "date": day.isoformat()}, actor=actor)
    result = _pick(report, ("availability", "reason", "date", "plan_revision", "plan_status",
                            "day_status", "prescription_active", "timezone"))
    result["sessions"] = [
        {**_pick(row, ("title", "sport_label_bg", "zone", "purpose", "total_minutes", "main_work_minutes")),
         "blocks": [_block(block) for block in row.get("blocks", [])]} for row in report.get("sessions", [])
    ]
    return result


def nutrition_target(repo, alias, actor, rights, day):
    selected = day.isoformat()
    report = assistant_context.read(repo, alias, rights, {"kind": "energy", "date": selected}, actor=actor)
    result = {"date": selected, **_pick(report, ("availability", "reason", "timezone", "today"))}
    if report.get("availability") != "AVAILABLE":
        return result
    row = next((d for d in report["data"].get("days", []) if d["day"] == selected), None)
    if row is None or not row.get("targets"):
        return {**result, "availability": "UNAVAILABLE", "reason": "NO_DAILY_TARGET"}
    return {**result, "targets": _pick(row["targets"], ("kcal", "carbohydrate_g", "protein_g", "fat_g")),
            "basis": _pick(row.get("nutrition_basis") or {}, ("status", "available_days", "window_start",
                "window_end", "mean_expenditure_kcal", "correction_kcal", "anchor_source"))}


def races(repo, alias, actor, rights):
    state = calendar_state(repo, alias)
    return {"athlete_alias": alias, "revision": state["revision"], "events": [
        _pick(event, ("event_id", "name", "event_type", "start_date", "end_date"))
        for event in state["payload"]["events"] if event.get("event_type") in {"MAIN_RACE", "CONTROL_RACE"}]}


def move_race(repo, alias, actor, rights, expected_athlete, event_id, revision, new_day):
    if expected_athlete != alias:
        raise HTTPException(409, "Свързаният профил се различава от избрания календар.")
    operation = uuid5(NAMESPACE_URL, json.dumps([oauth.RESOURCE, alias, actor, event_id, revision, new_day.isoformat()]))
    previous = assistant_commands.operation_status(repo, alias, actor, operation)
    if previous.get("status") == "SAVED":
        return {"status": "SAVED", "event_id": event_id, "saved_start_date": new_day.isoformat(),
                "revision": previous.get("revision"), "already_applied": True}
    calendar = races(repo, alias, actor, rights)
    if calendar["revision"] != revision:
        raise HTTPException(409, "Календарът е променен. Прочетете отново стартовете.")
    event = next((row for row in calendar["events"] if row["event_id"] == event_id), None)
    if not event:
        raise HTTPException(404, "Този старт липсва в избрания календар.")
    duration = date.fromisoformat(event["end_date"]) - date.fromisoformat(event["start_date"])
    if date.max - new_day < duration:
        raise HTTPException(422, "Крайната дата е извън допустимия период.")
    patch = {"start_date": new_day.isoformat(), "end_date": (new_day + duration).isoformat()}
    receipt = assistant_commands.execute(repo, alias, actor, operation,
        {"kind": "CALENDAR_EVENT", "entry_key": event_id, "expected_revision": revision, "patch": patch})
    if receipt.get("status") != "SAVED":
        raise HTTPException(409, "Промяната не е записана. Проверете актуалния календар.")
    return {"status": "SAVED", "event_id": event_id, **patch, "revision": receipt.get("revision")}


def _speed_access(rights):
    if not rights.get("can_view_recovery"):
        raise HTTPException(403, "Нямате достъп до скоростните тестове на този спортист.")


def speed_activities(repo, alias, actor, rights, day):
    _speed_access(rights)
    settings = repo.athlete_settings(alias)
    if not settings:
        raise HTTPException(409, "Липсват настройки на спортиста.")
    today = datetime.now(ZoneInfo(settings.timezone)).date()
    if not today - timedelta(days=89) <= day <= today:
        raise HTTPException(422, "Избери ден от последните 90 дни.")
    calendar = repo._rpc_row("active_onflows_activity_calendar?select=activities", {
        "p_athlete_alias": alias, "p_period_start": day.isoformat(), "p_period_end": day.isoformat()}) or {}
    rows = [row for row in calendar.get("activities", []) if row.get("local_date") == day.isoformat()]
    return {"day": day.isoformat(), "activities": [
        _pick(row, ("activity_ref", "name", "sport", "local_date", "start_time", "elapsed_time_s"))
        for row in rows[:40]], "truncated": len(rows) > 40}


def speed_preview(repo, alias, actor, rights, activity_ref, start_s, duration_s):
    from .speed_segments import preview
    _speed_access(rights)
    result = preview(repo, alias, activity_ref, start_s, duration_s)
    return _pick(result, ("activity_ref", "name", "sport", "day", "elapsed_s", "status", "selection", "source_run_key"))


def speed_save(repo, alias, actor, rights, kind, patch):
    _speed_access(rights)
    operation = uuid5(NAMESPACE_URL, json.dumps([oauth.RESOURCE, alias, str(actor), kind, patch], sort_keys=True))
    receipt = assistant_commands.execute(repo, alias, actor, operation,
        {"kind": kind, "entry_key": "", "expected_revision": 0, "patch": patch})
    if receipt.get("status") != "SAVED":
        raise HTTPException(409, "Тестът не е записан. Провери текущите данни в onFlows.")
    return {"status": "SAVED", **_pick(receipt, ("entry_key", "revision"))}


ActivityRef = Annotated[str, Field(pattern=r"^act_[a-f0-9]{32}$")]
StartSeconds = Annotated[int, Field(ge=0, le=172800, strict=True)]
DurationSeconds = Annotated[int, Field(ge=11, le=43516, strict=True)]
Conditions = Annotated[str, Field(min_length=3, max_length=400)]

def error(message, challenge=None):
    return types.CallToolResult(isError=True, content=[types.TextContent(type="text", text=message)],
                               _meta={"mcp/www_authenticate": [challenge]} if challenge else None)


async def call(ctx, scope, action, *args, athlete_alias=None, list_if_multiple=False):
    authorization = ctx.request_context.request.headers.get("authorization", "")
    scheme, _, credential = authorization.partition(" ")
    wanted = f"{oauth.READ} {scope}" if scope != oauth.READ else oauth.READ
    challenge = f'Bearer resource_metadata="{oauth.METADATA}", scope="{wanted}"'

    def perform():
        if scheme.lower() != "bearer" or not oauth.CHALLENGE.fullmatch(credential):
            return error("Свържи профила си в onFlows.", challenge)
        repo = dependencies.repository()
        grant = oauth.read_grant(repo, credential)
        if not grant:
            return error("Свържи отново профила си в onFlows.", challenge)
        if scope not in grant["scopes"]:
            return error("За това действие е необходимо допълнително разрешение.",
                         challenge + ', error="insufficient_scope"')
        actor = grant["actor"]
        single = grant["athlete_alias"]
        selected = ([{**grant, "allow_write": oauth.WRITE in grant["scopes"]}]
                    if single else grant["onflows_chatgpt_athletes"])
        def identity(row):
            owner = row.get("onflows_user_athletes") or {}
            name = (owner.get("onflows_profiles") or {}).get("display_name")
            return {"athlete_alias": row["athlete_alias"], "athlete_name": name}

        if list_if_multiple and athlete_alias is None and not single:
            athletes = []
            for row in selected:
                try:
                    rights = assistant_commands.access(repo, row["athlete_alias"], actor)
                except HTTPException as exc:
                    if exc.status_code == 403:
                        continue
                    raise
                if rights["can_view_plan"]:
                    athletes.append({**identity(row), "can_move_race": rights["can_edit_plan"] and row["allow_write"]})
            result = {"athletes": athletes}
        else:
            alias = athlete_alias if athlete_alias is not None else single
            if not alias:
                return error("Избери спортист от get_connected_athlete и подай неговия athlete_alias.")
            row = next((item for item in selected if item["athlete_alias"] == alias), None)
            if row is None:
                return error("Спортистът не е сред профилите, избрани при свързване.")
            rights = assistant_commands.access(repo, alias, actor)
            if not rights["can_view_plan"] or scope == oauth.WRITE and not (rights["can_edit_plan"] and row["allow_write"]):
                return error("Текущите права за този спортист не позволяват действието.")
            result = {**action(repo, alias, actor, rights, *args), **identity(row)}
        return types.CallToolResult(structuredContent=result, content=[
            types.TextContent(type="text", text=json.dumps(result, ensure_ascii=False))])

    try:
        return await run_in_threadpool(perform)
    except HTTPException as exc:
        return error(str(exc.detail))
    except PersistentStoreFailure:
        return error("Връзката с данните временно е недостъпна. Няма потвърждение за нов запис.")


def register(server):
    read = {"annotations": types.ToolAnnotations(readOnlyHint=True, openWorldHint=False),
            "meta": {"securitySchemes": [{"type": "oauth2", "scopes": [oauth.READ]}]}}
    write = {"annotations": types.ToolAnnotations(readOnlyHint=False, destructiveHint=True, idempotentHint=True,
                                                   openWorldHint=False),
             "meta": {"securitySchemes": [{"type": "oauth2", "scopes": [oauth.READ, oauth.WRITE]}]}}

    @server.tool(**read)
    async def get_connected_athlete(ctx: Context, athlete_alias: str | None = None) -> types.CallToolResult:
        """Без параметър показва свързаните спортисти. С athlete_alias връща името и местната дата на конкретния спортист."""
        def profile(repo, alias, actor, rights):
            settings = repo.athlete_settings(alias)
            return {"timezone": settings.timezone, "today": datetime.now(ZoneInfo(settings.timezone)).date().isoformat()} if settings else {}
        return await call(ctx, oauth.READ, profile, athlete_alias=athlete_alias, list_if_multiple=True)

    @server.tool(**read)
    async def get_training_day(day: date, ctx: Context, athlete_alias: str | None = None) -> types.CallToolResult:
        """Прочита запазената тренировка за местната дата и свързания спортист."""
        return await call(ctx, oauth.READ, training_day, day, athlete_alias=athlete_alias)

    @server.tool(annotations=read["annotations"], meta={"securitySchemes": [
        {"type": "oauth2", "scopes": [oauth.READ, oauth.NUTRITION]}]})
    async def get_nutrition_target(day: date, ctx: Context, athlete_alias: str | None = None) -> types.CallToolResult:
        """Прочита запазената дневна хранителна цел за избрания спортист. За меню използвай kcal и грамовете от тази справка."""
        return await call(ctx, oauth.NUTRITION, nutrition_target, day, athlete_alias=athlete_alias)

    @server.tool(**read)
    async def list_races(ctx: Context, athlete_alias: str | None = None) -> types.CallToolResult:
        """Прочита основните и контролните стартове и текущата версия на календара."""
        return await call(ctx, oauth.READ, races, athlete_alias=athlete_alias)

    @server.tool(**write)
    async def move_race_date(athlete_alias: str, event_id: Annotated[str, Field(min_length=1, max_length=80)],
                             calendar_revision: Annotated[int, Field(ge=0)], new_start_date: date,
                             ctx: Context) -> types.CallToolResult:
        """Премества един съществуващ старт при изрична заявка. Вземи event_id и версията от list_races."""
        return await call(ctx, oauth.WRITE, move_race, athlete_alias, event_id, calendar_revision, new_start_date, athlete_alias=athlete_alias)


    @server.tool(**read)
    async def list_speed_test_activities(athlete_alias: str, day: date, ctx: Context) -> types.CallToolResult:
        """Намира записаните активности за избрания местен ден. Ако има няколко, уточни коя е тестът."""
        return await call(ctx, oauth.READ, speed_activities, day, athlete_alias=athlete_alias)

    @server.tool(**read)
    async def preview_speed_test(athlete_alias: str, activity_ref: ActivityRef, start_s: StartSeconds,
                                 duration_s: DurationSeconds, ctx: Context) -> types.CallToolResult:
        """Проверява точната непрекъсната отсечка в записа. Не записва тест. Покажи резултата преди потвърждение."""
        return await call(ctx, oauth.READ, speed_preview, activity_ref, start_s, duration_s, athlete_alias=athlete_alias)

    @server.tool(**write)
    async def save_speed_test(athlete_alias: str, activity_ref: ActivityRef, start_s: StartSeconds,
                              duration_s: DurationSeconds, source_run_key: Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")],
                              conditions: Conditions, maximal: Literal[True], comparable: Literal[True],
                              confirmed: Literal[True], ctx: Context) -> types.CallToolResult:
        """Създава нов максимален тест. След preview_speed_test покажи профил, спорт, дата, отсечка и Vflat.
        Извикай само след изрично потвърждение на показания тест като непрекъснат, максимален и проведен при сравними условия.
        Използвай точните параметри и source_run_key от предварителния преглед. Не извиквай за RPE или оценка на резерв."""
        patch = {"activity_ref": activity_ref, "start_s": start_s, "duration_s": duration_s,
                 "expected_source_run_key": source_run_key, "conditions": conditions.strip(),
                 "maximal": maximal, "comparable": comparable}
        return await call(ctx, oauth.WRITE, speed_save, "SPEED_TEST", patch, athlete_alias=athlete_alias)

    @server.tool(**write)
    async def save_manual_speed_test(athlete_alias: str, name: Annotated[str, Field(min_length=1, max_length=120)],
                                     day: date, sport: Annotated[str, Field(pattern=r"^[A-Za-z][A-Za-z0-9_]{0,39}$")],
                                     duration_s: Annotated[float, Field(ge=10, le=43516, allow_inf_nan=False)],
                                     conditions: Conditions, maximal: Literal[True], comparable: Literal[True],
                                     flat_terrain: Literal[True], confirmed: Literal[True], ctx: Context,
                                     distance_m: Annotated[float, Field(gt=0, le=1000000, allow_inf_nan=False)] | None = None,
                                     speed_kmh: Annotated[float, Field(gt=0, le=150, allow_inf_nan=False)] | None = None
                                     ) -> types.CallToolResult:
        """Създава ръчен тест само без подходящ запис и само след изрично потвърждение на профил, дата, спорт,
        продължителност, измерена дистанция ИЛИ средна скорост и сравними равнинни условия.
        Не отгатвай стойности и не записвай прогнозна скорост като измерена."""
        patch = {"name": name.strip(), "day": day.isoformat(), "sport": sport, "duration_s": duration_s,
                 "conditions": conditions.strip(), "maximal": maximal, "comparable": comparable,
                 "flat_terrain": flat_terrain}
        if (distance_m is None) == (speed_kmh is None):
            return error("Дай само една измерена стойност: дистанция или средна скорост.")
        if distance_m is not None:
            patch["distance_m"] = distance_m
        else:
            patch["speed_kmh"] = speed_kmh
        return await call(ctx, oauth.WRITE, speed_save, "MANUAL_SPEED_TEST", patch, athlete_alias=athlete_alias)
