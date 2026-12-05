"""Worker-owned activity display, fenced by catalog and recording identities."""
import logging
from uuid import uuid4

from . import preparation_identity, prepared_view_storage
from .memory_budget import MODEL_WORK
from .oauth_store import PersistentStoreFailure
from .prepared_views import pending

logger = logging.getLogger(__name__)
KIND = "activity-display"


def operation(repository, action, **values):
    return repository.prepared_view(action, kind=KIND,
        model_key=preparation_identity.source_fingerprint(KIND), **values)


def process_next(repository, *, requested=False):
    from .routes.activities import _activity_view_payload
    token = str(uuid4())
    with MODEL_WORK:
        claim = operation(repository, "CLAIM_REQUESTED" if requested else "CLAIM", token=token)
        if not claim:
            return False
        alias, ref = claim["athlete_alias"], claim["activity_ref"]
        scope = {"alias": alias, "parameters": {"activity_ref": ref}, "token": token}
        try:
            row = repository.active_activity_view(alias, ref)
            if not row or row.get("generation_id") != claim["generation_id"]:
                operation(repository, "RELEASE", **scope)
                return True
            view = _activity_view_payload(row, ref)
            # The scientific shadow is already pinned in the database. Store
            # only its display overrides, plus the plot and enriched laps.
            shadow = view["shadow"] or {}
            data = {"activity": view["activity"], "series": view["series"],
                    "shadow_fields": {k: shadow[k] for k in ("zone_summary", "hr_zone_time_method") if k in shadow}}
            operation(repository, "STORE", payload=prepared_view_storage.pack(KIND, data), **scope)
        except Exception as exc:
            operation(repository, "FAIL", **scope)
            logger.warning("activity_display_deferred error_type=%s", type(exc).__name__)
        return True


def read(repository, alias, ref):
    """None identifies a legacy/nonexistent generation for the original reader."""
    result = operation(repository, "READ", alias=alias, parameters={"activity_ref": ref})
    if result is None:
        return None
    if result.get("ready") is not True:
        raise pending()
    if result.get("athlete_alias") != alias or result.get("activity_ref") != ref:
        raise PersistentStoreFailure("Invalid activity display scope")
    data = prepared_view_storage.unpack(result["payload"])
    detail = data["activity"]
    if detail.get("activity_ref") != ref:
        raise PersistentStoreFailure("Invalid activity display identity")
    detail.update(previous_activity_ref=result["previous_activity_ref"], next_activity_ref=result["next_activity_ref"])
    shadow = result["shadow"]
    if isinstance(shadow, dict):
        shadow.update(data["shadow_fields"])
    return {"schema_version": "activity-view-v1", "generation_id": result["generation_id"],
            "revision": result["revision"], "analysis_as_of": result["analysis_as_of"],
            "activated_at": result["activated_at"], "activity": detail, "series": data["series"], "shadow": shadow}
