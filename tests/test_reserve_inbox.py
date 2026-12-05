from fastapi import HTTPException
import pytest

from apps.api import reserve_inbox, segment_reserve

REF = "act_" + "d" * 32
SRC = "f" * 64
A = dict(start_s=30, end_s=45, duration_s=15)
B = dict(start_s=60, end_s=100, duration_s=40)
CARD = dict(activity_ref=REF, day="2026-12-04", name="Run", sport="Run",
            source_run_key=SRC, points=[A,B], editable=True)


def answer(point, value, source=SRC):
    return {segment_reserve.key(REF, point): {"payload": {"source_run_key": source, "reserve_s": value}}}


def test_zero_answers_its_point_but_cleared_or_another_run_remains_pending():
    result = reserve_inbox.with_status(CARD, {**answer(A, 0), **answer(B, 1, "0" * 64)})
    assert result["status"] == "pending"
    assert result["answered_count"] == 1
    assert reserve_inbox.with_status(CARD, answer(A, None))["answered_count"] == 0


def test_skipped_item_remains_available_to_answer_and_then_becomes_answered():
    skipped = {segment_reserve.skip_key(REF): {"payload": {"skip_activity": True}}}
    result = reserve_inbox.with_status(CARD, {**skipped, **answer(A, 0)})
    assert result["status"] == "skipped"
    assert result["editable"] is True
    result = reserve_inbox.with_status(CARD, {**skipped, **answer(A, 0), **answer(B, 1)})
    assert result["status"] == "answered"


def test_expired_unanswered_item_stays_in_history():
    assert reserve_inbox.with_status({**CARD, "editable": False}, {})["status"] == "closed"


def test_forbidden_member_does_not_read_the_model_history():
    class Forbidden:
        def _request(self, method, endpoint, *, json):
            assert endpoint == "/rpc/onflows_segment_reserve_inbox"
            assert method == "POST"
            assert json == {"p_alias": "val", "p_actor": "wrong", "p_page": 1}
            return {"forbidden": True}

        def _json(self, result):
            return result

    with pytest.raises(HTTPException, match="403"):
        reserve_inbox.read(Forbidden(), "val", "wrong", 1)
