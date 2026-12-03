"""Athlete-reported seconds saved on the same flat-equivalent segment."""
from hashlib import sha256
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

    @model_validator(mode="after")
    def valid_segment(self):
        if self.end_s-self.start_s < self.duration_s:
            raise ValueError("Invalid recorded segment")
        if self.reserve_s is not None and self.duration_s-self.reserve_s < 10:
            raise ValueError("Estimated duration is outside the speed curve")
        return self


def key(ref, point):
    identity = f"{ref}:{point['start_s']}:{point['end_s']}:{point['duration_s']}"
    return sha256(identity.encode()).hexdigest()[:32]


def attach(offers, entries, base):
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
            if saved.get("source_run_key") != g["source_run_key"] or type(seconds) is not int or seconds < 0:
                continue
            estimated = p["duration_s"]-seconds
            if not base.times[0] <= estimated <= base.times[-1]:
                continue
            p.update(reserve_s=seconds, estimated_duration_s=estimated,
                     estimated_speed_kmh=p["speed_kmh"]*p["duration_s"]/estimated,
                     estimated_reference_kmh=base.speed(estimated)*3.6)


def save(repository, alias, body, actor):
    from .model_service import speed_view
    view = speed_view(repository, alias, "NordicSki", include_candidates=True)
    point = next((p for group in view["candidate_activities"]
                  if group["activity_ref"] == body.activity_ref and group["source_run_key"] == body.expected_source_run_key
                  for p in group["points"] if p.get("training_representative")
                  and (p["start_s"], p["end_s"], p["duration_s"]) == (body.start_s, body.end_s, body.duration_s)), None)
    if point is None:
        raise HTTPException(409, "Segment is no longer a training representative")
    payload = {"sport": "NordicSki", "activity_ref": body.activity_ref, "source_run_key": body.expected_source_run_key,
               "start_s": body.start_s, "end_s": body.end_s, "duration_s": body.duration_s,
               "measured_speed_kmh": point["speed_kmh"], "reserve_s": body.reserve_s}
    result = repository._json(repository._request("POST", "/rpc/save_onflows_segment_reserve", json={
        "p_alias": alias, "p_key": key(body.activity_ref, point), "p_payload": payload,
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
