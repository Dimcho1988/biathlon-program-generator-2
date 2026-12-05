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


def test_confirmation_is_explicit_revisioned_and_separate_from_reserve():
    ref, source = "act_" + "ab" * 16, "bc" * 32
    point = dict(start_s=0, end_s=60, duration_s=60, speed_kmh=22.7, training_representative=True)
    row = dict(activity_ref=ref, source_run_key=source, points=[point])
    args = dict(sport="Run", activity_ref=ref, expected_source_run_key=source, start_s=0,
                end_s=60, duration_s=60, expected_revision=2)
    writes = []
    def rpc(method, path, *, json):
        writes.append(json)
        return {"saved": True, "revision": 3}
    repo = SimpleNamespace(_json=lambda x:x, _request=rpc)
    with patch.object(model_service, "speed_view", return_value={"candidate_activities":[row]}):
        body = segment_reserve.SegmentReserveInput(**args, reserve_s=None, regression_confirmed=True)
        assert segment_reserve.save(repo, "alias", body, "owner")["saved"]
        assert writes[-1]["p_expected_revision"] == 2
        assert writes[-1]["p_payload"]["regression_confirmed"] is True and writes[-1]["p_payload"]["reserve_s"] is None
        base = SimpleNamespace(times=[10,1000], speed=lambda t:6)
        key = segment_reserve.key(ref, point)
        response = {"revision":3, "payload":writes[-1]["p_payload"]}
        segment_reserve.attach([row], {key:response}, base, sport="Run")
        assert point.get("regression_confirmed") is True and "estimated_speed_kmh" not in point
        assert segment_reserve.is_answered(response["payload"], source)
        assert not segment_reserve.is_answered(response["payload"], "stale")
        old_client = segment_reserve.SegmentReserveInput(**args, reserve_s=2)
        segment_reserve.save(repo, "alias", old_client, "owner")
        assert writes[-1]["p_payload"]["regression_confirmed"] is True
        clear = segment_reserve.SegmentReserveInput(**args, reserve_s=2, regression_confirmed=False)
        segment_reserve.save(repo, "alias", clear, "owner")
        assert writes[-1]["p_payload"]["regression_confirmed"] is False
        for saved in [writes[-1]["p_payload"],
                      {"source_run_key":source, "sport":"Run", "reserve_s":0},
                      {**response["payload"], "source_run_key":"stale"},
                      {**response["payload"], "sport":"NordicSki"}]:
            fresh = {k:v for k,v in point.items() if k != "regression_confirmed"}
            segment_reserve.attach([{**row, "points":[fresh]}], {key:{"revision":3,"payload":saved}}, base, sport="Run")
            assert "regression_confirmed" not in fresh
    with pytest.raises(ValueError):
        segment_reserve.SegmentReserveInput(**args,reserve_s=None,skip_activity=True,regression_confirmed=True)


def test_regression_rejection_is_reversible_preserves_response_and_is_source_bound():
    ref, source = "act_" + "ab" * 16, "bc" * 32
    point = dict(start_s=0, end_s=60, duration_s=60, speed_kmh=22.7, training_representative=True,
                 reserve_s=2, regression_confirmed=True)
    row = dict(activity_ref=ref, source_run_key=source, points=[point])
    args = dict(sport="Run", activity_ref=ref, expected_source_run_key=source, start_s=0,
                end_s=60, duration_s=60, expected_revision=2, reserve_s=None)
    writes = []
    def rpc(method, path, *, json):
        writes.append(json)
        return {"saved": True, "revision": len(writes)+2}
    repo = SimpleNamespace(_json=lambda x:x, _request=rpc)
    base = SimpleNamespace(times=[10,1000], speed=lambda t:6)
    with patch.object(model_service, "speed_view", return_value={"candidate_activities":[row]}):
        body = segment_reserve.SegmentReserveInput(**args, regression_rejected=True)
        assert segment_reserve.save(repo, "alias", body, "owner")["revision"] == 3
        saved = writes[-1]["p_payload"]
        assert saved["regression_rejected"] is True and saved["reserve_s"]==2 and saved["regression_confirmed"]
        assert segment_reserve.is_answered({"source_run_key":source,"regression_rejected":True},source)
        del point["training_representative"]
        key = segment_reserve.key(ref, point)
        for run_key in ["old", source]:
            segment_reserve.attach([row], {key:{"revision":3,"payload":{**saved,"source_run_key":run_key}}}, base, sport="Run")
            assert bool(point.get("regression_rejected")) == (run_key==source)
        undo = body.model_copy(update={"expected_revision":3,"regression_rejected":False})
        assert segment_reserve.save(repo, "alias", undo, "owner")["revision"] == 4
        assert writes[-1]["p_payload"] == {**saved,"regression_rejected":False}
        assert writes[-1]["p_expected_revision"] == 3
    assert not segment_reserve.is_answered(saved,"new-run")
    with pytest.raises(ValueError):
        segment_reserve.SegmentReserveInput(**args, skip_activity=True, regression_rejected=True)
