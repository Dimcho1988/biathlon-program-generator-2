from types import SimpleNamespace
from unittest.mock import patch
import pytest
from fastapi import HTTPException

from apps.api import model_service, prepared_views, segment_reserve


@pytest.mark.parametrize("seconds", [0, 1, 2])
def test_small_reserves_keep_authoritative_measurement_and_use_narrow_view(seconds):
    ref, source = "act_" + "ab" * 16, "bc" * 32
    point = dict(start_s=0, end_s=60, duration_s=60, speed_kmh=22.7, training_representative=True)
    row = dict(activity_ref=ref, source_run_key=source, points=[point])
    body = segment_reserve.SegmentReserveInput(sport="Run", activity_ref=ref, expected_source_run_key=source,
        start_s=0, end_s=60, duration_s=60, expected_revision=0, reserve_s=seconds)
    repo = SimpleNamespace(_json=lambda x:x)
    def rpc(method, path, *, json):
        assert json["p_payload"]["measured_speed_kmh"] == 22.7
        assert json["p_payload"]["reserve_s"] == seconds
        return {"saved": True, "revision": 1}
    repo._request = rpc
    with patch.object(model_service, "speed_view", return_value={"candidate_activities":[row]}) as view:
        assert segment_reserve.save(repo, "alias", body, "owner")["saved"]
    assert view.call_args.kwargs == {"include_candidates": True, "_reserve_only": True}
    entry = {"revision": 1, "payload": {"source_run_key": source, "sport": "Run", "reserve_s": seconds}}
    segment_reserve.attach([row], {segment_reserve.key(ref, point): entry},
        SimpleNamespace(times=[10, 1000], speed=lambda t: 6), sport="Run")
    assert point["reserve_s"] == seconds
    assert point["reserve_revision"] == 1
    if seconds == 0:
        assert "estimated_speed_kmh" not in point
        assert "estimated_duration_s" not in point
    else:
        assert point["estimated_duration_s"] == 60-seconds
        assert point["estimated_speed_kmh"] == pytest.approx(22.7*60/(60-seconds))


def test_speed_snapshot_keeps_real_preparation_timestamp_when_updating(monkeypatch):
    monkeypatch.setattr(prepared_views, "model_key", lambda: "key")
    state = {"ready": False, "saved": True, "athlete_alias":"runner", "kind":"speed",
             "payload":{"points":[{"speed_kmh":22.7}]},
             "preparation":{"status":"UPDATING","prepared_at":"2026-12-04T19:00:00Z",
                            "evaluated_on":"2026-12-04","reason":"INPUTS_CHANGED"}}
    calls=[]
    def store(op, **kwargs):
        calls.append((op, kwargs))
        return state
    repo = SimpleNamespace(prepared_view=store)
    result = prepared_views.read(repo, "runner", "speed", {"sport":"Run"})
    assert result["points"] == state["payload"]["points"] and result["preparation"] == state["preparation"]
    assert calls == [("READ", {"alias":"runner","kind":"speed","parameters":{"sport":"Run"},"model_key":"key"})]
    state["saved"] = False
    with pytest.raises(HTTPException) as exc:
        prepared_views.read(repo, "runner", "speed")
    assert exc.value.status_code == 503
