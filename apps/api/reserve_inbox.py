"""Read the owner-only, worker-maintained reserve notification history."""
from fastapi import HTTPException

from .model_service import ModelStore
from .oauth_store import PersistentStoreFailure
from .segment_reserve import key, skip_key

PAGE_SIZE = 30


def with_status(card, entries):
    ref, source = card["activity_ref"], card["source_run_key"]
    responses = [entries.get(key(ref, p), {}).get("payload") or {} for p in card["points"]]
    answered = sum(response.get("source_run_key") == source and type(response.get("reserve_s")) is int
                   for response in responses)
    skipped = (entries.get(skip_key(ref), {}).get("payload") or {}).get("skip_activity") is True
    if answered == len(card["points"]):
        status = "answered"
    elif skipped:
        status = "skipped"
    else:
        status = "pending" if card["editable"] else "closed"
    return {**card, "status": status, "answered_count": answered}


def read(repository, alias, actor, page):
    response = repository._json(repository._request("POST", "/rpc/onflows_segment_reserve_inbox", json={
        "p_alias": alias, "p_actor": str(actor), "p_page": page,
    }))
    if isinstance(response, dict) and response.get("forbidden") is True:
        raise HTTPException(403, "Only the athlete may see their notifications")
    if not isinstance(response, dict) or not isinstance(response.get("cards"), list):
        raise PersistentStoreFailure("Invalid reserve inbox response")
    cards = response["cards"]
    if not cards:
        return {"items": [], "more": False}
    entries = {entry["entry_key"]: entry for entry in ModelStore(repository).entries(alias)
               if entry["kind"] == "SEGMENT_RESERVE"}
    return {"items": [with_status(card, entries) for card in cards[:PAGE_SIZE]],
            "more": len(cards) > PAGE_SIZE}
