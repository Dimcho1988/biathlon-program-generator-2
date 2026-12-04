from datetime import date
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from fastapi import HTTPException

from apps.api import model_service, segment_reserve, speed_candidates


def point(t):
    return {"start_s": 0, "end_s": t, "duration_s": t, "training_representative": True}


def card(ref="test-ref"):
    return {"activity_ref": ref, "source_run_key": "processed", "points": [point(120), point(360)]}


def test_prepared_card_ignores_zero_already_answered_and_persisted_skip():
    row = card()
    ref = row["activity_ref"]
    record = {"revision": 1, "payload": {"source_run_key": "processed", "reserve_s": 0}}
    saved = {segment_reserve.key(ref, row["points"][0]): record}
    pending = segment_reserve.unresolved([row], saved)
    assert [p["duration_s"] for p in pending[0]["points"]] == [360]
    saved[segment_reserve.skip_key(ref)] = {"payload": {"skip_activity": True}}
    assert segment_reserve.unresolved([row], saved) == []


def test_worker_limits_to_recent_matching_sports_and_representatives():
    def row(sport, day, ref):
        return {"sport": sport, "local_date": day, "activity_ref": ref, "latest_shadow_run_key": "processed",
                "speed_candidate_summary": {"sport": sport, "run_key": "processed", "version": speed_candidates.VERSION}}
    inputs = {"today": date(2026,12,4), "calendar": {"activities": [
        row("Run", "2026-12-03", "run"), row("RollerSki", "2026-12-04", "roller"),
        row("NordicSki", "2026-11-29", "old"), row("Ride", "2026-12-04", "ride")
    ]}, "segment_reserves": {}}
    def view(_repository, _alias, sport, **kwargs):
        assert kwargs["include_candidates"]
        refs = {"Run": ("run",), "RollerSki": ("roller",)}
        return {"candidate_activities": [
            {**card(ref), "day": "2026-12-04", "name": ref,
             "points": [point(120), {**point(360), "training_representative": False}]}
            for ref in refs[sport]
        ]}
    with patch.object(model_service, "speed_view_inputs", return_value=inputs), patch.object(model_service, "speed_view", side_effect=view):
        cards = segment_reserve.prepare_prompts(object(), "ath")
    assert {c["sport"] for c in cards} == {"Run", "RollerSki"}
    assert [p["duration_s"] for c in cards for p in c["points"]] == [120, 120]


def test_coach_cannot_read_private_prompt():
    repo = SimpleNamespace(_json=lambda result: result, _request=lambda *args: [])
    with pytest.raises(HTTPException) as exc:
        segment_reserve.dashboard_prompts(repo, "ath", "coach")
    assert exc.value.status_code == 403


@pytest.mark.parametrize("sport", ["Run", "RollerSki", "NordicSki"])
def test_save_for_same_sport_and_skip_uses_separate_key(sport):
    ref = "act_" + "a"*32
    run = "b"*64
    repo = SimpleNamespace(_json=lambda result: result)
    submitted = {}
    def request(method, url, json):
        submitted.update(json)
        return {"saved": True, "revision": 1}
    repo._request = request
    group = {"activity_ref": ref, "source_run_key": run, "points": [{**point(120), "speed_kmh": 20}]}
    body = segment_reserve.SegmentReserveInput(sport=sport, activity_ref=ref, start_s=0, end_s=120,
        duration_s=120, expected_source_run_key=run, expected_revision=0, reserve_s=None, skip_activity=True)
    with patch.object(model_service, "speed_view", return_value={"candidate_activities":[group]}) as view:
        segment_reserve.save(repo, "ath", body, "athlete")
    assert view.call_args.args[2] == sport
    assert submitted["p_payload"]["sport"] == sport
    assert submitted["p_key"] == segment_reserve.skip_key(ref)



def test_owner_reads_reserve_card_back_from_prepared_dashboard():
    from apps.api import prepared_models
    from apps.api.schemas import AthleteSnapshot

    alias = "ath-owner"
    expected = {**card(), "sport": "NordicSki", "day": "2026-12-04", "name": "Ski"}
    invalid = {**expected, "points": [point(30)] * 4}
    value = {"generation_id": "g1", "revision": 5, "snapshot_payload": {},
             "segment_reserve_prompts": [expected, invalid]}
    identity = SimpleNamespace(athlete_id=alias)
    repo = SimpleNamespace(_json=lambda result: result, _request=lambda *args: [{"is_owner": True}],
                           dashboard_preparation=lambda *args, **kwargs: {"ready": True, "envelope": value})
    with patch.object(AthleteSnapshot, "model_validate",
                      return_value=SimpleNamespace(training_status=identity, load_history=identity)), \
            patch.object(prepared_models, "model_key", return_value="staged-key"), \
            patch.object(model_service.ModelStore, "entries", return_value=[]):
        prompts = segment_reserve.dashboard_prompts(repo, alias, "owner")
    assert len(prompts) == 1
    assert prompts[0]["activity_ref"] == expected["activity_ref"]
    assert [p["duration_s"] for p in prompts[0]["points"]] == [120, 360]
