"""Athlete-reported seconds saved on the same flat-equivalent segment."""
from datetime import timedelta
from hashlib import sha256
from urllib.parse import quote
from fastapi import HTTPException
from pydantic import Field, model_validator

from .model_schemas import Strict
from .oauth_store import PersistentStoreFailure


class SegmentReserveInput(Strict):
    activity_ref: str = Field(pattern=r"^act_[a-f0-9]{32}$")
    start_s: int = Field(ge=0, le=216316, strict=True)
    end_s: int = Field(ge=11, le=216316, strict=True)
    duration_s: int = Field(ge=11, le=43516, strict=True)
    expected_source_run_key: str = Field(pattern=r"^[a-f0-9]{64}$")
    expected_revision: int = Field(ge=0, strict=True)
    reserve_s: int | None = Field(ge=0, strict=True)
    sport: str = Field(default="NordicSki", min_length=1, max_length=40)
    skip_activity: bool = False
    regression_confirmed: bool | None = Field(default=None, strict=True)
    regression_rejected: bool | None = Field(default=None, strict=True)

    @model_validator(mode="after")
    def valid_segment(self):
        if self.skip_activity and (self.reserve_s is not None or self.regression_confirmed is not None or self.regression_rejected is not None):
            raise ValueError("An activity skip cannot contain a reserve")
        if self.regression_rejected is not None and (self.reserve_s is not None or self.regression_confirmed is not None):
            raise ValueError("Exclusion and reserve edits are separate actions")
        if self.end_s-self.start_s < self.duration_s:
            raise ValueError("Invalid recorded segment")
        if self.reserve_s is not None and self.duration_s-self.reserve_s < 10:
            raise ValueError("Estimated duration is outside the speed curve")
        return self


def key(ref, point):
    identity = f"{ref}:{point['start_s']}:{point['end_s']}:{point['duration_s']}"
    return sha256(identity.encode()).hexdigest()[:32]


def attach(offers, entries, base, *, sport=None):
    if not entries:
        return
    for g in offers:
        for p in g["points"]:
            entry = entries.get(key(g["activity_ref"], p))
            if not entry:
                continue
            p["reserve_revision"] = entry["revision"]
            saved = entry["payload"]
            seconds = saved.get("reserve_s")
            if (saved.get("source_run_key") != g["source_run_key"]
                    or (sport is not None and saved.get("sport") != sport)):
                continue
            if saved.get("regression_rejected") is True:
                p["regression_rejected"] = True
            if saved.get("regression_confirmed") is True:
                p["regression_confirmed"] = True
            if type(seconds) is not int or seconds < 0:
                continue
            estimated = p["duration_s"]-seconds
            if not base.times[0] <= estimated <= base.times[-1]:
                continue
            p["reserve_s"] = seconds
            if seconds == 0:
                # Confirming no reserve must preserve the measured fit exactly.
                continue
            p.update(estimated_duration_s=estimated,
                     estimated_speed_kmh=p["speed_kmh"]*p["duration_s"]/estimated,
                     estimated_reference_kmh=base.speed(estimated)*3.6)


def save(repository, alias, body, actor):
    from biathlon.training_curve import supports_training_adjustment
    from .model_service import speed_view
    if not supports_training_adjustment(body.sport):
        raise HTTPException(422, "Sport does not support training reserve")
    view = speed_view(repository, alias, body.sport, include_candidates=True, _reserve_only=True)
    point = next((p for group in view["candidate_activities"]
                  if group["activity_ref"] == body.activity_ref and group["source_run_key"] == body.expected_source_run_key
                  for p in group["points"] if (p.get("training_representative")
                      or body.regression_rejected is not None and p.get("regression_rejected"))
                  and (p["start_s"], p["end_s"], p["duration_s"]) == (body.start_s, body.end_s, body.duration_s)), None)
    if point is None:
        raise HTTPException(409, "Segment is no longer a training representative")
    payload = {"sport": body.sport, "activity_ref": body.activity_ref, "source_run_key": body.expected_source_run_key,
               "start_s": body.start_s, "end_s": body.end_s, "duration_s": body.duration_s,
               "measured_speed_kmh": point["speed_kmh"], "reserve_s": body.reserve_s}
    if body.regression_rejected is not None:
        # Keep prior responses, so undo restores the same evidence.
        payload["regression_rejected"] = body.regression_rejected
        payload["reserve_s"] = point.get("reserve_s")
    confirmed = body.regression_confirmed
    if confirmed is None and point.get("regression_confirmed") is True:
        # Older clients editing reserve do not silently clear a confirmation.
        confirmed = True
    if not body.skip_activity and confirmed is not None:
        payload["regression_confirmed"] = confirmed
    entry_key = key(body.activity_ref, point)
    if body.skip_activity:
        payload["skip_activity"] = True
        entry_key = skip_key(body.activity_ref)
    result = repository._json(repository._request("POST", "/rpc/save_onflows_segment_reserve", json={
        "p_alias": alias, "p_key": entry_key, "p_payload": payload,
        "p_expected_revision": body.expected_revision, "p_actor": str(actor)}))
    if not isinstance(result, dict):
        raise PersistentStoreFailure("Invalid segment reserve response")
    if result.get("forbidden"):
        raise HTTPException(403, "Only the athlete may report segment reserve")
    if result.get("conflict"):
        raise HTTPException(409, "Segment or answer changed")
    if result.get("saved") is not True:
        raise PersistentStoreFailure("Segment reserve was not saved")
    return result


def skip_key(ref):
    return sha256(f"{ref}:reserve-prompt-skip".encode()).hexdigest()[:32]


def is_answered(payload, source):
    return payload.get("source_run_key") == source and (
        type(payload.get("reserve_s")) is int or payload.get("regression_confirmed") is True
        or payload.get("regression_rejected") is True)


def unresolved(cards, entries):
    """Filter a prepared projection using the latest answers; do not refit."""
    pending = []
    for card in cards or ():
        ref = card["activity_ref"]
        if (entries.get(skip_key(ref), {}).get("payload") or {}).get("skip_activity") is True:
            continue
        points = []
        for point in card["points"]:
            entry = entries.get(key(ref, point), {})
            payload = entry.get("payload") or {}
            if is_answered(payload, card["source_run_key"]):
                continue
            points.append({**point, "reserve_revision": entry.get("revision", 0)})
        if points:
            pending.append({**card, "points": points})
    return pending


def prepare_prompts(repository, alias, *, include_answered=False):
    from biathlon.training_curve import supports_training_adjustment
    from . import model_service, speed_candidates
    inputs = model_service.speed_view_inputs(repository, alias)
    end = inputs["today"]
    start = (end - timedelta(days=2)).isoformat()
    recent = {}
    for row in inputs["calendar"].get("activities") or ():
        sport, day = row.get("sport"), row.get("local_date")
        summary = row.get("speed_candidate_summary") or {}
        if (isinstance(day, str) and start <= day <= end.isoformat()
                and supports_training_adjustment(sport) and summary.get("sport") == sport
                and summary.get("version") == speed_candidates.VERSION
                and row.get("latest_shadow_run_key") and summary.get("run_key") == row["latest_shadow_run_key"]):
            recent.setdefault(sport, set()).add(row["activity_ref"])
    cards = []
    for sport, activity_refs in sorted(recent.items()):
        view = model_service.speed_view(repository, alias, sport, include_candidates=True, _inputs=inputs, _reserve_only=True)
        for group in view.get("candidate_activities", ()):
            if group["activity_ref"] not in activity_refs:
                continue
            points = [{field: point[field] for field in ("start_s", "end_s", "duration_s")}
                      for point in group["points"] if point.get("training_representative")]
            if points:
                cards.append({**{field: group[field] for field in ("activity_ref", "source_run_key", "day", "name")},
                              "sport": sport, "points": points})
    cards.sort(key=lambda card: (card["day"], card["activity_ref"]), reverse=True)
    return cards if include_answered else unresolved(cards, inputs.get("segment_reserves", {}))


def dashboard_prompts(repository, alias, actor):
    from .model_service import ModelStore
    from .prepared_models import dashboard_envelope
    # The card is private even if a coach has read access to the speed chart.
    owner = repository._json(repository._request("GET", "/onflows_user_athletes?select=is_owner"
        f"&athlete_alias=eq.{quote(alias, safe='')}&user_id=eq.{quote(str(actor), safe='')}&is_owner=eq.true&limit=1"))
    if not isinstance(owner, list) or not any(row.get("is_owner") is True for row in owner):
        raise HTTPException(403, "Only the athlete may see reserve prompts")
    cards = dashboard_envelope(repository, alias).get("segment_reserve_prompts", ())
    if not cards:
        return []
    entries = {entry["entry_key"]: entry for entry in ModelStore(repository).entries(alias)
               if entry["kind"] == "SEGMENT_RESERVE"}
    return unresolved(cards, entries)
