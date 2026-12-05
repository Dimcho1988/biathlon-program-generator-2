"""Persistent, server-only storage for OAuth grants and aggregate snapshots.

The Supabase secret key and the token-encryption key never cross this module's
server boundary.  Raw provider payloads are deliberately not persisted.
"""
from __future__ import annotations

import base64
from dataclasses import dataclass
from datetime import date, datetime, timezone
import hashlib
import json
import logging
import os
from time import perf_counter
import re
import secrets
from typing import Any, Mapping
from urllib.parse import quote

import httpx
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from .shadow_storage import decode_shadow_payload, encode_shadow_payload

from .cloud import (
    AthleteMesocycleAccentPreferences,
    AthleteModelSettings,
    AthletePlanningCalendar,
    AthletePlanningProfile,
    SnapshotRepository,
)


logger = logging.getLogger(__name__)


def _safe_store_error(response: httpx.Response) -> str:
    """Classify a PostgREST error without retaining its possibly private detail."""

    try:
        payload = response.json()
    except Exception:
        return "code=unknown category=request"
    if not isinstance(payload, Mapping):
        return "code=unknown category=request"
    raw_code = payload.get("code")
    code = (
        raw_code
        if isinstance(raw_code, str) and re.fullmatch(r"[A-Z0-9]{5,12}", raw_code)
        else "unknown"
    )
    message = payload.get("message")
    rendered = message if isinstance(message, str) else ""
    category = "request"
    if "cannot affect row a second time" in rendered:
        category = "duplicate_batch"
    elif "null value in column" in rendered:
        category = "not_null"
    elif "violates check constraint" in rendered:
        category = "check"
    elif "duplicate key value violates unique constraint" in rendered:
        category = "unique"
    elif "invalid input syntax" in rendered:
        category = "invalid_input"
    elif "schema cache" in rendered.lower():
        category = "schema_cache"
    target_match = re.search(
        r'(?:column|constraint) "([a-z][a-z0-9_]*)"', rendered
    )
    target = f" target={target_match.group(1)}" if target_match else ""
    return f"code={code} category={category}{target}"


def _retryable_store_auth_failure(response: httpx.Response) -> bool:
    """Recognize the bounded, safe-to-retry PostgREST auth failure."""

    if response.status_code != 401:
        return False
    try:
        payload = response.json()
    except Exception:
        return False
    return isinstance(payload, Mapping) and payload.get("code") == "PGRST303"


def _history_reference_write_conflict(response, method, resource, arguments):
    """Recognize only the dedicated conflict from a supported history writer."""
    if response.status_code != 409 or method.upper() != "POST" or resource not in {
        "/rpc/save_onflows_management_entry",
        "/rpc/save_onflows_management_plan",
        "/rpc/save_onflows_management_plan_compact",
        "/rpc/save_onflows_response_entry",
        "/rpc/save_onflows_model_entry",
    }:
        return False
    kinds = {
        "/rpc/save_onflows_management_entry": {"PROFILE", "DRAFT"},
        "/rpc/save_onflows_model_entry": {"RECOVERY", "SPEED_TEST"},
    }.get(resource)
    if kinds is not None:
        kind = arguments.get("p_kind") if isinstance(arguments, Mapping) else None
        if not isinstance(kind, str) or kind not in kinds:
            return False
    try:
        payload = response.json()
    except Exception:
        return False
    return (isinstance(payload, Mapping) and payload.get("code") == "PT409"
            and payload.get("hint") == "ONFLOWS_HISTORY_REFERENCE_CONFLICT")


class PersistentStoreConfigurationError(RuntimeError):
    """Safe configuration failure without credential values."""


class PersistentStoreFailure(RuntimeError):
    """Sanitized storage failure without database response bodies."""


class HistoricalGenerationReferenceConflict(PersistentStoreFailure):
    """A history write could not safely pin its immutable analysis sources."""

    reason = "ANALYSIS_CHANGED"


class PlanStorageCapacityExceeded(PersistentStoreFailure):
    """A deterministic plan size rejection must not repeat the calculation."""


class _PlanningSettingsBundle:
    """Parse one captured settings row lazily, preserving per-field validation."""

    def __init__(self, rows):
        self._rows = rows

    def athlete_settings(self) -> AthleteModelSettings | None:
        payload = self._rows
        if not isinstance(payload, list) or not payload:
            return None
        row = payload[0]
        bounds = row.get("hr_zone_bounds") if isinstance(row, Mapping) else None
        athlete_timezone = row.get("timezone") if isinstance(row, Mapping) else None
        hrmax_bpm = row.get("hrmax_bpm") if isinstance(row, Mapping) else None
        zone_source = row.get("hr_zone_source", "MANUAL") if isinstance(row, Mapping) else None
        percentages = row.get("hr_zone_percentages") if isinstance(row, Mapping) else None
        preferences = row.get("model_preferences") or {} if isinstance(row, Mapping) else {}
        if (
            not isinstance(preferences, Mapping)
            or ("manual_zone_reference_bpm" in preferences
                and not isinstance(preferences["manual_zone_reference_bpm"], list))
            or not isinstance(bounds, list)
            or len(bounds) != 6
            or not all(isinstance(value, int) and not isinstance(value, bool) for value in bounds)
            or not isinstance(athlete_timezone, str)
            or not isinstance(zone_source, str)
            or (hrmax_bpm is not None and (
                not isinstance(hrmax_bpm, int) or isinstance(hrmax_bpm, bool)
            ))
            or (percentages is not None and (
                not isinstance(percentages, list)
                or not all(isinstance(value, (int, float)) and not isinstance(value, bool) for value in percentages)
            ))
        ):
            raise PersistentStoreFailure("Stored athlete settings are invalid")
        try:
            return AthleteModelSettings(
                tuple(bounds), athlete_timezone, hrmax_bpm, zone_source,
                tuple(percentages) if percentages is not None else None,
                age_years=preferences.get("age_years"),
                leading_indicator=preferences.get("leading_indicator", "HEART_RATE"),
                hrmax_source=preferences.get("hrmax_source", "MANUAL"),
                hrmax_observation=preferences.get("hrmax_observation"),
                manual_zone_reference_bpm=(tuple(preferences["manual_zone_reference_bpm"])
                    if "manual_zone_reference_bpm" in preferences else None),
                hr_history=tuple(preferences.get("hr_history") or ()),
                hr_settings_revision=preferences.get("hr_settings_revision"),
                hr_recompute_from=preferences.get("hr_recompute_from"),
            ).validate()
        except ValueError as exc:
            raise PersistentStoreFailure("Stored athlete settings are invalid") from exc

    def athlete_planning_profile(self) -> AthletePlanningProfile | None:
        payload = self._rows
        if not isinstance(payload, list) or not payload:
            return None
        row = payload[0]
        profile = row.get("planning_profile") if isinstance(row, Mapping) else None
        if profile is None:
            return None
        if not isinstance(profile, Mapping):
            raise PersistentStoreFailure("Stored planning profile is invalid")
        try:
            return AthletePlanningProfile.from_mapping(profile)
        except ValueError as exc:
            raise PersistentStoreFailure("Stored planning profile is invalid") from exc

    def athlete_mesocycle_accent_preferences(self) -> AthleteMesocycleAccentPreferences | None:
        payload = self._rows
        if not isinstance(payload, list) or not payload:
            return None
        row = payload[0]
        preferences = (
            row.get("mesocycle_accent_preferences")
            if isinstance(row, Mapping)
            else None
        )
        if preferences is None:
            return None
        if not isinstance(preferences, Mapping):
            raise PersistentStoreFailure(
                "Stored mesocycle accent preferences are invalid"
            )
        try:
            return AthleteMesocycleAccentPreferences.from_mapping(preferences)
        except ValueError as exc:
            raise PersistentStoreFailure(
                "Stored mesocycle accent preferences are invalid"
            ) from exc

    def athlete_planning_calendar(self) -> AthletePlanningCalendar | None:
        payload = self._rows
        if not isinstance(payload, list) or not payload:
            return None
        row = payload[0]
        calendar = row.get("planning_calendar") if isinstance(row, Mapping) else None
        if calendar is None:
            return None
        if not isinstance(calendar, Mapping):
            raise PersistentStoreFailure("Stored planning calendar is invalid")
        try:
            return AthletePlanningCalendar.from_mapping(calendar)
        except ValueError as exc:
            raise PersistentStoreFailure("Stored planning calendar is invalid") from exc


@dataclass(frozen=True)
class OAuthConnection:
    athlete_alias: str
    provider_athlete_id: str
    access_token: str
    scopes: tuple[str, ...]
    status: str


@dataclass(frozen=True)
class PendingOAuthState:
    athlete_alias: str | None
    redirect_uri: str


class TokenCipher:
    """AES-256-GCM envelope for provider tokens stored in Postgres."""

    def __init__(self, encoded_key: str) -> None:
        try:
            padding = "=" * (-len(encoded_key) % 4)
            key = base64.urlsafe_b64decode(encoded_key + padding)
        except (ValueError, TypeError) as exc:
            raise PersistentStoreConfigurationError(
                "Token encryption key is invalid"
            ) from exc
        if len(key) != 32:
            raise PersistentStoreConfigurationError(
                "Token encryption key must encode exactly 32 bytes"
            )
        self._cipher = AESGCM(key)

    def encrypt(self, token: str, *, athlete_alias: str) -> str:
        if not token or not athlete_alias:
            raise ValueError("token and athlete alias are required")
        nonce = secrets.token_bytes(12)
        ciphertext = self._cipher.encrypt(
            nonce,
            token.encode("utf-8"),
            athlete_alias.encode("utf-8"),
        )
        return base64.urlsafe_b64encode(nonce + ciphertext).decode("ascii")

    def decrypt(self, envelope: str, *, athlete_alias: str) -> str:
        try:
            packed = base64.urlsafe_b64decode(envelope)
            rendered = self._cipher.decrypt(
                packed[:12], packed[12:], athlete_alias.encode("utf-8")
            ).decode("utf-8")
        except Exception as exc:
            raise PersistentStoreFailure(
                "Stored provider credential could not be decrypted"
            ) from exc
        if not rendered:
            raise PersistentStoreFailure("Stored provider credential is empty")
        return rendered


class SupabasePilotRepository(SnapshotRepository):
    """Minimal PostgREST client using a server-only Supabase secret key."""

    def planning_job(self, operation, **arguments):
        request_options = {}
        if operation == 'COMPLETE' and 'payload' in arguments:
            from .plan_storage import pack
            payload = arguments['payload']
            if isinstance(payload, dict) and 'day_plan' in payload:
                # Match the active plan writer's deadline on large weekly plans.
                request_options['timeout'] = httpx.Timeout(35.0, connect=5.0)
                payload = {**payload, 'day_plan': pack(payload['day_plan'])}
            elif isinstance(payload, dict) and 'draft' in payload:
                publication = payload.get('publication')
                payload = {**payload, 'draft': pack(payload['draft']),
                    'publication': ({**publication, 'payload': pack(publication['payload'])}
                                    if publication is not None else None)}
            else:
                payload = pack(payload)
            arguments = {**arguments, 'payload': payload}
        value = self._json(self._request('POST', '/rpc/onflows_planning_job',
            json={'p_operation': operation, **{'p_'+key: value for key, value in arguments.items()}}, **request_options))
        if value is not None and not isinstance(value, dict):
            raise PersistentStoreFailure('Invalid planning job response')
        return value

    def queue_unpublished_plans(self):
        # This discovery query scans configured profiles. Page preparation can
        # keep the shared worker busy at subsecond intervals; scan once a
        # minute, including after a transient failure, instead of per job.
        current = perf_counter()
        previous = getattr(self, '_last_unpublished_plan_queue', None)
        if previous is not None and current - previous < 60:
            return {'queued': 0, 'deferred': True}
        self._last_unpublished_plan_queue = current
        value = self._json(self._request('POST', '/rpc/queue_onflows_unpublished_plans', json={'p_limit': 10}))
        if not isinstance(value, dict):
            raise PersistentStoreFailure('Invalid program preparation receipt')
        return value

    def process_next_planning_job(self):
        from .planning_jobs import process_next
        return process_next(self)

    def read_load_projection(self, alias, key):
        value = self._json(self._request('POST', '/rpc/onflows_load_projection',
            json={'p_alias': alias, 'p_key': key}))
        if value is not None and not isinstance(value, dict):
            raise PersistentStoreFailure('Invalid stored load projection')
        return value

    def write_load_projection(self, alias, key, payload):
        return self._json(self._request('POST', '/rpc/onflows_load_projection',
            json={'p_alias': alias, 'p_key': key, 'p_payload': payload}))

    def warm_active_load_history(self, alias):
        from .prepared_models import process_dashboard
        return process_dashboard(self, alias)

    def dashboard_preparation(self, operation, **arguments):
        value = self._json(self._request('POST', '/rpc/onflows_dashboard_preparation',
            json={'p_operation': operation, **{'p_'+key: value for key, value in arguments.items()}}))
        if value is not None and not isinstance(value, dict):
            raise PersistentStoreFailure('Invalid dashboard preparation response')
        return value

    def read_activity_derivations(self, alias, kind, keys):
        value = self._json(self._request('POST', '/rpc/onflows_activity_derivations',
            json={'p_alias': alias, 'p_kind': kind, 'p_keys': keys}))
        if not isinstance(value, dict):
            raise PersistentStoreFailure('Invalid activity derivation cache')
        return value

    def write_activity_derivations(self, alias, kind, values):
        return self._json(self._request('POST', '/rpc/onflows_activity_derivations',
            json={'p_alias': alias, 'p_kind': kind, 'p_values': values}))

    def prepared_view(self, operation, **arguments):
        value = self._json(self._request('POST', '/rpc/onflows_prepared_view',
            json={'p_operation': operation, **{'p_'+key: value for key, value in arguments.items()}}))
        if value is not None and not isinstance(value, dict):
            raise PersistentStoreFailure('Invalid prepared view response')
        return value

    def management_preparation_status(self, alias, model_key, view):
        value = self._json(self._request('POST', '/rpc/onflows_management_preparation_status',
            json={'p_alias': alias, 'p_model_key': model_key, 'p_view': view}))
        if not isinstance(value, dict) or type(value.get('ready')) is not bool:
            raise PersistentStoreFailure('Invalid preparation status')
        return value

    def process_next_prepared_view(self):
        from .prepared_views import process_next
        return process_next(self)

    def process_next_prepared_dashboard(self):
        from .prepared_models import process_dashboard
        return process_dashboard(self)

    def learning_preparation(self, operation, **arguments):
        value = self._json(self._request('POST', '/rpc/onflows_learning_preparation',
            json={'p_operation': operation, **{'p_'+key: value for key, value in arguments.items()}}))
        if value is not None and not isinstance(value, dict):
            raise PersistentStoreFailure('Invalid learning preparation response')
        return value

    def process_next_prepared_learning(self):
        from .prepared_learning import process_learning
        return process_learning(self)

    def cleanup_prepared_data(self, alias):
        return self._json(self._request('POST', '/rpc/cleanup_onflows_prepared_data', json={'p_alias': alias}))

    def cleanup_assistant_conversations(self):
        return self._json(self._request('POST', '/rpc/cleanup_onflows_assistant_conversations', json={'p_limit': 200}))

    def queue_plan_refresh(self, alias, actor, expected_revision, record_unchanged_check=False):
        return self._json(self._request('POST', '/rpc/queue_onflows_plan_refresh', json={
            'p_alias':alias, 'p_actor':actor, 'p_expected_revision':expected_revision,
            'p_record_unchanged_check':record_unchanged_check}))

    def training_plan_status(self, alias):
        return self._json(self._request('POST', '/rpc/read_onflows_plan_preparation', json={'p_alias':alias}))

    def training_plan_update(self, operation, **arguments):
        rules_claim = operation == 'CLAIM' and 'rule_versions' in arguments
        checked_completion = operation == 'COMPLETE' and 'checked_plan_revision' in arguments
        path = ('/rpc/claim_onflows_training_plan_update' if rules_claim else
                '/rpc/complete_onflows_training_plan_update' if checked_completion else '/rpc/onflows_training_plan_update')
        value = self._json(self._request('POST', path,
            json={**({} if rules_claim or checked_completion else {'p_operation': operation}),
                  **{'p_'+key: value for key, value in arguments.items()}}))
        if value is not None and not isinstance(value, dict):
            raise PersistentStoreFailure('Invalid training plan update response')
        return value

    def planning_computation(self, alias, key, token, operation, result=None):
        value = self._json(self._request("POST", "/rpc/onflows_planning_computation", json={
            "p_alias": alias, "p_key": key, "p_token": token,
            "p_operation": operation, "p_result": result}))
        if not isinstance(value, dict):
            raise PersistentStoreFailure("Invalid computation response")
        return value

    def adapt_training_plan(self, athlete_alias):
        # Publication succeeded. Planning has its own bounded worker lane.
        self._request("POST", "/rpc/request_onflows_management_check", json={"p_alias": athlete_alias})

    def refresh_due_training_plans(self):
        from .prepared_models import process_training, queue_due_imports
        queue_due_imports(self)
        return process_training(self)

    def __init__(
        self,
        *,
        supabase_url: str,
        secret_key: str,
        encryption_key: str,
        client: httpx.Client | None = None,
        generation_reads: bool = False,
        planning_inputs_reads: bool = False,
    ) -> None:
        if not supabase_url.startswith("https://") or not secret_key:
            raise PersistentStoreConfigurationError(
                "Supabase server configuration is incomplete"
            )
        self._base_url = supabase_url.rstrip("/") + "/rest/v1"
        self._headers = {
            "apikey": secret_key,
            "Content-Type": "application/json",
        }
        # Supabase's current opaque server keys authenticate through `apikey`.
        # Legacy service-role keys are JWTs and still require Bearer auth.
        if not secret_key.startswith("sb_secret_"):
            self._headers["Authorization"] = f"Bearer {secret_key}"
        self._cipher = TokenCipher(encryption_key)
        self._client = client or httpx.Client(timeout=httpx.Timeout(15.0, connect=5.0))
        from .history_archive import HistoryArchive
        self._history_archive = HistoryArchive(supabase_url, self._headers, self._client)
        self._history_archive_cursors: dict[str, str] = {}
        self._generation_reads = generation_reads
        self._planning_inputs_reads = planning_inputs_reads

    @property
    def speed_load_cache_namespace(self) -> str | None:
        # Only generation-backed catalogs provide immutable source run keys.
        return self._base_url if self._generation_reads else None

    @classmethod
    def from_environment(
        cls,
        environ: Mapping[str, str] | None = None,
        *,
        client: httpx.Client | None = None,
    ) -> "SupabasePilotRepository":
        env = environ or os.environ
        return cls(
            supabase_url=env.get("SUPABASE_URL", "").strip(),
            secret_key=env.get("SUPABASE_SECRET_KEY", "").strip(),
            encryption_key=env.get("ONFLOWS_TOKEN_ENCRYPTION_KEY", "").strip(),
            client=client,
            generation_reads=True,
            planning_inputs_reads=True,
        )

    def _request(self, method: str, path: str, **kwargs: Any) -> httpx.Response:
        from .request_metrics import current_metrics
        headers = {**self._headers, **kwargs.pop("headers", {})}
        resource = path.split("?", 1)[0]
        response: httpx.Response | None = None
        attempts = 2 if method.upper() == "GET" else 1
        for attempt in range(attempts):
            started = perf_counter()
            response = None
            try:
                response = self._client.request(
                    method, self._base_url + path, headers=headers, **kwargs
                )
            except httpx.HTTPError as exc:
                logger.warning(
                    "persistent_store_request_failed method=%s resource=%s status=network",
                    method,
                    resource,
                )
                raise PersistentStoreFailure("Persistent store is unavailable") from exc
            finally:
                metrics = current_metrics.get()
                if metrics is not None:
                    metrics.record_store(method, path, perf_counter()-started,
                                         len(response.content) if response is not None else 0)
            if 200 <= response.status_code < 300:
                return response
            if attempt == 0 and _retryable_store_auth_failure(response):
                logger.warning(
                    "persistent_store_request_retry method=%s resource=%s "
                    "status=401 code=PGRST303",
                    method,
                    resource,
                )
                continue
            break
        assert response is not None
        if not 200 <= response.status_code < 300:
            diagnostic = _safe_store_error(response)
            logger.warning(
                "persistent_store_request_failed method=%s resource=%s status=%d %s",
                method,
                resource,
                response.status_code,
                diagnostic,
            )
            if _history_reference_write_conflict(response, method, resource, kwargs.get("json")):
                raise HistoricalGenerationReferenceConflict("Historical analysis references changed")
            if (method == "POST" and resource in {"/rpc/onflows_planning_job", "/rpc/save_onflows_management_entry"}
                    and diagnostic == "code=23514 category=check target=onflows_management_entries_check"):
                raise PlanStorageCapacityExceeded("Planning result exceeds its storage envelope")
            raise PersistentStoreFailure(
                "Persistent store request failed "
                f"for {method} {resource} ({response.status_code}; {diagnostic})"
            )
        return response

    @staticmethod
    def _json(response: httpx.Response) -> Any:
        from .request_metrics import current_metrics
        started = perf_counter()
        try:
            return response.json()
        except Exception as exc:
            raise PersistentStoreFailure(
                "Persistent store returned an invalid response"
            ) from exc
        finally:
            metrics = current_metrics.get()
            if metrics is not None:
                metrics.json_seconds += perf_counter() - started

    @staticmethod
    def _secret_hash(value: str) -> str:
        return hashlib.sha256(value.encode("utf-8")).hexdigest()

    def _rpc_rows(
        self, name: str, payload: Mapping[str, Any], *,
        timeout: httpx.Timeout | None = None,
    ) -> list[Mapping[str, Any]]:
        options = {"timeout": timeout} if timeout is not None else {}
        response = self._request("POST", f"/rpc/{name}", json=dict(payload), **options)
        value = self._json(response)
        if not isinstance(value, list) or not all(
            isinstance(row, Mapping) for row in value
        ):
            raise PersistentStoreFailure("Persistent RPC response is invalid")
        return value

    def _rpc_row(
        self, name: str, payload: Mapping[str, Any], *,
        timeout: httpx.Timeout | None = None,
    ) -> Mapping[str, Any] | None:
        rows = self._rpc_rows(name, payload, timeout=timeout)
        return dict(rows[0]) if rows else None

    @staticmethod
    def _canonical_payload_hash(payload: Mapping[str, Any]) -> str:
        try:
            rendered = json.dumps(
                dict(payload),
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
                allow_nan=False,
            )
        except (TypeError, ValueError) as exc:
            raise PersistentStoreFailure(
                "Generation activity payload is invalid"
            ) from exc
        return hashlib.sha256(rendered.encode("utf-8")).hexdigest()

    def create_oauth_state(
        self,
        *,
        nonce: str,
        athlete_alias: str | None,
        redirect_uri: str,
        expires_at: datetime,
    ) -> None:
        self._request(
            "POST",
            "/onflows_oauth_states",
            json={
                "nonce_hash": self._secret_hash(nonce),
                "athlete_alias": athlete_alias,
                "redirect_uri": redirect_uri,
                "expires_at": expires_at.astimezone(timezone.utc).isoformat(),
            },
            headers={"Prefer": "return=minimal"},
        )

    def consume_oauth_state(self, nonce: str) -> PendingOAuthState | None:
        response = self._request(
            "POST",
            "/rpc/consume_onflows_oauth_state",
            json={"p_nonce_hash": self._secret_hash(nonce)},
        )
        payload = self._json(response)
        if not isinstance(payload, list) or not payload:
            return None
        row = payload[0]
        if not isinstance(row, Mapping):
            raise PersistentStoreFailure("Persistent OAuth state is invalid")
        alias = row.get("athlete_alias")
        redirect_uri = row.get("redirect_uri")
        if alias is not None and not isinstance(alias, str):
            raise PersistentStoreFailure("Persistent OAuth state is invalid")
        if not isinstance(redirect_uri, str):
            raise PersistentStoreFailure("Persistent OAuth state is invalid")
        return PendingOAuthState(alias, redirect_uri)

    def alias_for_provider(self, provider_athlete_id: str) -> str | None:
        provider_id = quote(provider_athlete_id, safe="")
        response = self._request(
            "GET",
            "/onflows_intervals_connections?select=athlete_alias,status"
            f"&provider_athlete_id=eq.{provider_id}&limit=1",
        )
        payload = self._json(response)
        if not isinstance(payload, list) or not payload:
            return None
        row = payload[0]
        alias = row.get("athlete_alias") if isinstance(row, Mapping) else None
        status = row.get("status") if isinstance(row, Mapping) else None
        if not isinstance(alias, str) or not isinstance(status, str):
            raise PersistentStoreFailure("Persistent OAuth connection is invalid")
        return alias

    def provider_for_alias(self, athlete_alias: str) -> str | None:
        alias = quote(athlete_alias, safe="")
        response = self._request(
            "GET",
            "/onflows_intervals_connections?select=provider_athlete_id,status"
            f"&athlete_alias=eq.{alias}&limit=1",
        )
        payload = self._json(response)
        if not isinstance(payload, list) or not payload:
            return None
        row = payload[0]
        provider_id = (
            row.get("provider_athlete_id") if isinstance(row, Mapping) else None
        )
        status = row.get("status") if isinstance(row, Mapping) else None
        if not isinstance(provider_id, str) or not isinstance(status, str):
            raise PersistentStoreFailure("Persistent OAuth connection is invalid")
        return provider_id

    def create_login_ticket(
        self,
        *,
        ticket: str,
        athlete_alias: str,
        expires_at: datetime,
    ) -> None:
        self._request(
            "POST",
            "/onflows_login_tickets",
            json={
                "ticket_hash": self._secret_hash(ticket),
                "athlete_alias": athlete_alias,
                "expires_at": expires_at.astimezone(timezone.utc).isoformat(),
            },
            headers={"Prefer": "return=minimal"},
        )

    def consume_login_ticket(self, ticket: str) -> str | None:
        response = self._request(
            "POST",
            "/rpc/consume_onflows_login_ticket",
            json={"p_ticket_hash": self._secret_hash(ticket)},
        )
        payload = self._json(response)
        if not isinstance(payload, list) or not payload:
            return None
        row = payload[0]
        alias = row.get("athlete_alias") if isinstance(row, Mapping) else None
        if not isinstance(alias, str):
            raise PersistentStoreFailure("Persistent login ticket is invalid")
        return alias

    def save_connection(
        self,
        *,
        athlete_alias: str,
        provider_athlete_id: str,
        access_token: str,
        scopes: tuple[str, ...],
    ) -> None:
        encrypted = self._cipher.encrypt(access_token, athlete_alias=athlete_alias)
        self._request(
            "POST",
            "/onflows_intervals_connections?on_conflict=athlete_alias",
            json={
                "athlete_alias": athlete_alias,
                "provider_athlete_id": provider_athlete_id,
                "encrypted_access_token": encrypted,
                "scopes": list(scopes),
                "status": "CONNECTED",
                "updated_at": datetime.now(timezone.utc).isoformat(),
            },
            headers={"Prefer": "resolution=merge-duplicates,return=minimal"},
        )

    def connection(self, athlete_alias: str) -> OAuthConnection | None:
        selected = quote(
            "athlete_alias,provider_athlete_id,encrypted_access_token,scopes,status",
            safe=",",
        )
        alias = quote(athlete_alias, safe="")
        response = self._request(
            "GET",
            f"/onflows_intervals_connections?select={selected}&athlete_alias=eq.{alias}&limit=1",
        )
        payload = self._json(response)
        if not isinstance(payload, list) or not payload:
            return None
        row = payload[0]
        if not isinstance(row, Mapping):
            raise PersistentStoreFailure("Persistent OAuth connection is invalid")
        provider_id = row.get("provider_athlete_id")
        envelope = row.get("encrypted_access_token")
        scopes = row.get("scopes")
        status = row.get("status")
        if (
            not isinstance(provider_id, str)
            or not isinstance(envelope, str)
            or not isinstance(scopes, list)
            or not all(isinstance(scope, str) for scope in scopes)
            or not isinstance(status, str)
        ):
            raise PersistentStoreFailure("Persistent OAuth connection is invalid")
        return OAuthConnection(
            athlete_alias=athlete_alias,
            provider_athlete_id=provider_id,
            access_token=self._cipher.decrypt(envelope, athlete_alias=athlete_alias),
            scopes=tuple(scopes),
            status=status,
        )

    def activity_sport_rules(self, athlete_alias: str):
        from .activity_sport_rules import validate_rules
        rows = self._json(self._request(
            "GET", "/onflows_activity_sport_rules?select=id,source_sport,name_contains,target_sport"
            f"&athlete_alias=eq.{quote(athlete_alias, safe='')}&enabled=eq.true&order=id.asc&limit=101",
        ))
        try:
            return validate_rules(rows)
        except ValueError as exc:
            raise PersistentStoreFailure("Stored activity sport rules are invalid") from exc

    def athlete_planning_settings_bundle(self, athlete_alias: str) -> _PlanningSettingsBundle:
        """Share a settings row only inside an explicit management ReadSession."""
        response = self._request(
            "GET",
            "/onflows_athlete_settings?select=hr_zone_bounds,timezone,hrmax_bpm,"
            "hr_zone_source,hr_zone_percentages,model_preferences,planning_profile,"
            "mesocycle_accent_preferences,planning_calendar"
            f"&athlete_alias=eq.{quote(athlete_alias, safe='')}&limit=1",
        )
        return _PlanningSettingsBundle(self._json(response))

    def planning_inputs_bundle(self, athlete_alias, *, analysis_mode="FULL", analysis_hints=None):
        if not self._planning_inputs_reads:
            return None  # Explicit capability opt-in; no request/failure fallback.
        from .planning_input_bundle import PlanningInputBundle, valid_analysis_hints
        hints = valid_analysis_hints(analysis_hints)
        path = ("/rpc/read_onflows_planning_inputs?p_alias=" + quote(athlete_alias, safe="")
                + "&p_analysis_mode=" + quote(analysis_mode, safe="")
                + "&p_analysis_hints=" + quote(json.dumps(hints, separators=(",", ":")), safe=""))
        return PlanningInputBundle(self._json(self._request("GET", path)), athlete_alias, analysis_mode, hints)

    def athlete_settings(self, athlete_alias: str) -> AthleteModelSettings | None:
        alias = quote(athlete_alias, safe="")
        response = self._request(
            "GET",
            "/onflows_athlete_settings?select=hr_zone_bounds,timezone,hrmax_bpm,hr_zone_source,hr_zone_percentages,model_preferences"
            f"&athlete_alias=eq.{alias}&limit=1",
        )
        return _PlanningSettingsBundle(self._json(response)).athlete_settings()

    def save_athlete_settings(
        self, athlete_alias: str, settings: AthleteModelSettings
    ) -> None:
        validated = settings.validate()
        self._request(
            "POST",
            "/onflows_athlete_settings?on_conflict=athlete_alias",
            json={
                "athlete_alias": athlete_alias,
                "hr_zone_bounds": list(validated.zone_bounds_bpm),
                "timezone": validated.timezone,
                "hrmax_bpm": validated.hrmax_bpm,
                "hr_zone_source": validated.hr_zone_source,
                "hr_zone_percentages": list(validated.hr_zone_percentages) if validated.hr_zone_percentages is not None else None,
                "model_preferences": validated.model_preferences(),
                "updated_at": datetime.now(timezone.utc).isoformat(),
            },
            headers={"Prefer": "resolution=merge-duplicates,return=minimal"},
        )

    def increase_athlete_hrmax(self, athlete_alias, observation, *, expected_hrmax):
        """Conditional increase preserves simultaneous manual preference edits."""
        result = self._json(self._request("POST", "/rpc/increase_onflows_hrmax", json={
            "p_alias": athlete_alias, "p_candidate": observation["reference_hrmax_bpm"],
            "p_expected_hrmax": expected_hrmax, "p_observation": dict(observation)}))
        if type(result) is not bool:
            raise PersistentStoreFailure("Invalid observed HRmax update result")
        return result

    def latest_response_entries(self, athlete_alias: str):
        return self._json(self._request("POST", "/rpc/read_onflows_latest_response_entries",
            json={"p_alias": athlete_alias}))

    def latest_model_entries(self, athlete_alias: str):
        return self._json(self._request("POST", "/rpc/read_onflows_latest_model_entries",
            json={"p_alias": athlete_alias}))

    def athlete_planning_profile(
        self, athlete_alias: str
    ) -> AthletePlanningProfile | None:
        alias = quote(athlete_alias, safe="")
        response = self._request(
            "GET",
            "/onflows_athlete_settings?select=planning_profile"
            f"&athlete_alias=eq.{alias}&limit=1",
        )
        return _PlanningSettingsBundle(self._json(response)).athlete_planning_profile()

    def save_athlete_planning_profile(
        self, athlete_alias: str, profile: AthletePlanningProfile
    ) -> None:
        alias = quote(athlete_alias, safe="")
        self._request(
            "PATCH",
            f"/onflows_athlete_settings?athlete_alias=eq.{alias}",
            json={
                "planning_profile": profile.to_payload(),
                "updated_at": datetime.now(timezone.utc).isoformat(),
            },
            headers={"Prefer": "return=minimal"},
        )

    def athlete_mesocycle_accent_preferences(
        self, athlete_alias: str
    ) -> AthleteMesocycleAccentPreferences | None:
        alias = quote(athlete_alias, safe="")
        response = self._request(
            "GET",
            "/onflows_athlete_settings?select=mesocycle_accent_preferences"
            f"&athlete_alias=eq.{alias}&limit=1",
        )
        return _PlanningSettingsBundle(self._json(response)).athlete_mesocycle_accent_preferences()

    def save_athlete_mesocycle_accent_preferences(
        self,
        athlete_alias: str,
        preferences: AthleteMesocycleAccentPreferences,
    ) -> None:
        alias = quote(athlete_alias, safe="")
        self._request(
            "PATCH",
            f"/onflows_athlete_settings?athlete_alias=eq.{alias}",
            json={
                "mesocycle_accent_preferences": preferences.to_payload(),
                "updated_at": datetime.now(timezone.utc).isoformat(),
            },
            headers={"Prefer": "return=minimal"},
        )

    def athlete_planning_calendar(
        self, athlete_alias: str
    ) -> AthletePlanningCalendar | None:
        alias = quote(athlete_alias, safe="")
        response = self._request(
            "GET",
            "/onflows_athlete_settings?select=planning_calendar"
            f"&athlete_alias=eq.{alias}&limit=1",
        )
        return _PlanningSettingsBundle(self._json(response)).athlete_planning_calendar()

    def save_athlete_planning_calendar(
        self, athlete_alias: str, calendar: AthletePlanningCalendar
    ) -> None:
        alias = quote(athlete_alias, safe="")
        self._request(
            "PATCH",
            f"/onflows_athlete_settings?athlete_alias=eq.{alias}",
            json={
                "planning_calendar": calendar.to_payload(),
                "updated_at": datetime.now(timezone.utc).isoformat(),
            },
            headers={"Prefer": "return=minimal"},
        )

    def athlete_planning_calendar_revision(self, athlete_alias: str) -> int:
        rows = self._json(self._request(
            "GET", "/onflows_athlete_settings?select=calendar_revision"
            f"&athlete_alias=eq.{quote(athlete_alias, safe='')}&limit=1",
        ))
        if (not isinstance(rows, list) or len(rows) != 1
                or type(rows[0].get("calendar_revision")) is not int
                or rows[0]["calendar_revision"] < 0):
            raise PersistentStoreFailure("Planning calendar revision is unavailable")
        return rows[0]["calendar_revision"]

    def athlete_planning_calendar_snapshot(self, athlete_alias: str) -> dict:
        """Read calendar and its CAS revision from the same database row."""
        rows = self._json(self._request(
            "GET", "/onflows_athlete_settings?select=planning_calendar,calendar_revision"
            f"&athlete_alias=eq.{quote(athlete_alias, safe='')}&limit=1",
        ))
        if (not isinstance(rows, list) or len(rows) != 1 or not isinstance(rows[0], dict)
                or type(rows[0].get("calendar_revision")) is not int
                or rows[0]["calendar_revision"] < 0):
            raise PersistentStoreFailure("Planning calendar snapshot is unavailable")
        return {"calendar": _PlanningSettingsBundle(rows).athlete_planning_calendar(),
                "revision": rows[0]["calendar_revision"]}

    def latest(self, athlete_alias: str) -> Mapping[str, Any] | None:
        if self._generation_reads:
            analysis = self.active_analysis(athlete_alias)
            return (
                dict(analysis["snapshot_payload"])
                if analysis is not None
                else None
            )
        alias = quote(athlete_alias, safe="")
        response = self._request(
            "GET",
            "/onflows_training_snapshots?select=payload"
            f"&athlete_alias=eq.{alias}&limit=1",
        )
        payload = self._json(response)
        if not isinstance(payload, list) or not payload:
            return None
        row = payload[0]
        snapshot = row.get("payload") if isinstance(row, Mapping) else None
        if not isinstance(snapshot, Mapping):
            raise PersistentStoreFailure("Stored training snapshot is invalid")
        return dict(snapshot)

    def latest_envelope(self, athlete_alias: str) -> Mapping[str, Any] | None:
        analysis = self.active_analysis(athlete_alias)
        if analysis is None:
            return None
        return {
            "payload": dict(analysis["snapshot_payload"]),
            "generation_id": analysis["generation_id"],
            "revision": analysis["revision"],
            "activated_at": analysis["activated_at"],
        }

    def active_analysis_metadata(self, athlete_alias: str) -> Mapping[str, Any] | None:
        """Read the same coherent pointer without transferring its large snapshot."""
        rows = self._rpc_rows(
            "active_onflows_analysis?select=generation_id,revision,analysis_as_of,activated_at",
            {"p_athlete_alias": athlete_alias},
        )
        if not rows:
            return None
        if len(rows) != 1:
            raise PersistentStoreFailure("Stored active analysis metadata is invalid")
        from .planning_input_bundle import parse_analysis_metadata
        return parse_analysis_metadata(rows[0])

    def active_analysis(self, athlete_alias: str) -> Mapping[str, Any] | None:
        row = self._rpc_row(
            "active_onflows_analysis", {"p_athlete_alias": athlete_alias}
        )
        from .planning_input_bundle import parse_analysis
        return parse_analysis(row)

    def active_trainability_calendar(
        self, athlete_alias: str, period_start: date, period_end: date
    ) -> Mapping[str, Any] | None:
        """Pin one generation and read its small catalog without full HRmod runs.

        The ordinary calendar also includes HRmod zone summaries. TI only needs
        immutable run keys; its own compact summaries are fetched separately.
        Keep the captured generation even if a sync activates midway.
        """
        analysis = self.active_analysis(athlete_alias)
        return self.trainability_calendar_from_analysis(athlete_alias, period_start, period_end, analysis)

    def trainability_calendar_from_analysis(
        self, athlete_alias: str, period_start: date, period_end: date,
        analysis: Mapping[str, Any] | None,
    ) -> Mapping[str, Any] | None:
        """Read the original validated catalog for an already captured analysis.

        A read session may supply its own immutable generation capture. The
        ordinary reader above still captures a fresh analysis before delegating;
        legacy snapshots retain their original activity-calendar RPC fallback.
        """
        if analysis is None:
            return None
        generation_id = analysis.get("generation_id")
        if generation_id is None:
            return self.active_activity_calendar(athlete_alias, period_start, period_end)
        alias = quote(athlete_alias, safe="")
        generations = self._json(self._request(
            "GET", "/onflows_analysis_generations?select=activity_set_generation_id,activity_count"
            f"&athlete_alias=eq.{alias}&generation_id=eq.{quote(generation_id, safe='')}&limit=1",
        ))
        if not isinstance(generations, list) or len(generations) != 1 or not isinstance(generations[0], Mapping):
            raise PersistentStoreFailure("Pinned trainability generation is unavailable")
        generation = generations[0]
        source_id = generation.get("activity_set_generation_id") or generation_id
        expected = generation.get("activity_count")
        if not isinstance(source_id, str) or isinstance(expected, bool) or not isinstance(expected, int) or expected < 0:
            raise PersistentStoreFailure("Pinned trainability generation is invalid")
        records = []
        while len(records) < expected:
            page = self._json(self._request(
                "GET", "/onflows_analysis_generation_activities?select=activity_ref,catalog_payload,"
                "shadow_run_key,canonical_run_key,input_key,start_at_utc,local_date"
                f"&athlete_alias=eq.{alias}&generation_id=eq.{quote(source_id, safe='')}"
                f"&order=start_at_utc.asc.nullslast,activity_ref.asc&limit=200&offset={len(records)}",
            ))
            if not isinstance(page, list) or not page:
                raise PersistentStoreFailure("Pinned trainability catalog is incomplete")
            records.extend(page)
        if len(records) != expected:
            raise PersistentStoreFailure("Pinned trainability catalog count changed")
        activities = []
        seen = set()
        for row in records:
            if not isinstance(row, Mapping) or not isinstance(row.get("catalog_payload"), Mapping):
                raise PersistentStoreFailure("Pinned trainability activity is invalid")
            ref = row.get("activity_ref")
            if not isinstance(ref, str) or ref in seen or not isinstance(row.get("local_date"), str):
                raise PersistentStoreFailure("Pinned trainability activity identity is invalid")
            seen.add(ref)
            if period_start.isoformat() <= row["local_date"] <= period_end.isoformat():
                activities.append({**row["catalog_payload"], "activity_ref": ref,
                    "start_at_utc": row["start_at_utc"], "local_date": row["local_date"],
                    "latest_shadow_run_key": row.get("shadow_run_key"),
                    "latest_canonical_run_key": row.get("canonical_run_key"), "input_key": row.get("input_key")})
        return {**analysis, "activities": activities}

    def active_planning_calendar(
        self, athlete_alias: str, period_start: date, period_end: date
    ) -> Mapping[str, Any] | None:
        """Read the pinned load snapshot and session metadata, without HRmod JSON.

        Planning checks recorded sessions and immutable source identities. The
        generation-pinned TI reader already provides those fields and validates
        every page before returning. Detailed per-activity analyses are not input
        to this calendar read; speed/TI models load their own summaries separately.
        """
        return self.active_trainability_calendar(athlete_alias, period_start, period_end)

    def active_activity_calendar(
        self, athlete_alias: str, period_start: date, period_end: date
    ) -> Mapping[str, Any] | None:
        row = self._rpc_row(
            "active_onflows_activity_calendar",
            {
                "p_athlete_alias": athlete_alias,
                "p_period_start": period_start.isoformat(),
                "p_period_end": period_end.isoformat(),
            },
        )
        if row is None:
            return None
        activities = row.get("activities")
        snapshot = row.get("snapshot_payload")
        revision = row.get("revision")
        if (
            not isinstance(activities, list)
            or not all(isinstance(activity, Mapping) for activity in activities)
            or not isinstance(snapshot, Mapping)
            or isinstance(revision, bool)
            or not isinstance(revision, int)
            or revision < 0
        ):
            raise PersistentStoreFailure("Stored active activity calendar is invalid")
        return {
            "generation_id": row.get("generation_id"),
            "revision": revision,
            "analysis_as_of": row.get("analysis_as_of"),
            "activated_at": row.get("activated_at"),
            "snapshot_payload": dict(snapshot),
            "activities": [dict(activity) for activity in activities],
        }

    def active_activity_view(
        self, athlete_alias: str, activity_ref: str
    ) -> Mapping[str, Any] | None:
        row = self._rpc_row(
            "active_onflows_activity_view",
            {
                "p_athlete_alias": athlete_alias,
                "p_activity_ref": activity_ref,
            },
        )
        if row is None:
            return None
        catalog = row.get("catalog_payload")
        series = row.get("series_payload")
        shadow = row.get("shadow_payload")
        if not isinstance(catalog, Mapping):
            raise PersistentStoreFailure("Pinned activity view is invalid")
        for key, payload in (
            ("input_key", series),
            ("shadow_run_key", shadow),
        ):
            pointer = row.get(key)
            if pointer is not None and (
                not isinstance(pointer, str)
                or len(pointer) != 64
                or not isinstance(payload, Mapping)
            ):
                raise PersistentStoreFailure("Pinned activity view is incomplete")
            if pointer is None and payload is not None:
                raise PersistentStoreFailure("Pinned activity view is inconsistent")
        canonical_key = row.get("canonical_run_key")
        if canonical_key is not None and (
            not isinstance(canonical_key, str) or len(canonical_key) != 64
        ):
            raise PersistentStoreFailure("Pinned activity view is invalid")
        return {
            **dict(row),
            "catalog_payload": dict(catalog),
            "series_payload": self._hydrate_history(series, "input", str(row.get("input_key") or "")) if isinstance(series, Mapping) else None,
            "shadow_payload": self._decode_shadow(shadow, str(row.get("shadow_run_key") or "")) if isinstance(shadow, Mapping) else None,
        }

    def replace(self, athlete_alias: str, snapshot: Mapping[str, Any]) -> None:
        """Legacy revision-zero projection retained for rollout compatibility."""

        self._request(
            "POST",
            "/onflows_training_snapshots?on_conflict=athlete_alias",
            json={
                "athlete_alias": athlete_alias,
                "payload": dict(snapshot),
                "updated_at": datetime.now(timezone.utc).isoformat(),
            },
            headers={"Prefer": "resolution=merge-duplicates,return=minimal"},
        )

    def enqueue_sync_job(
        self,
        *,
        athlete_alias: str,
        job_kind: str,
        idempotency_key: str,
        request_payload: Mapping[str, Any],
    ) -> Mapping[str, Any]:
        row = self._rpc_row(
            "enqueue_onflows_sync_job",
            {
                "p_athlete_alias": athlete_alias,
                "p_job_kind": job_kind,
                "p_idempotency_key": idempotency_key,
                "p_request_payload": dict(request_payload),
            },
        )
        if row is None or not isinstance(row.get("job_id"), str):
            raise PersistentStoreFailure("Sync job could not be enqueued")
        return dict(row)

    def sync_state(self, athlete_alias: str) -> Mapping[str, Any]:
        row = self._rpc_row(
            "onflows_sync_state", {"p_athlete_alias": athlete_alias}
        )
        if row is None:
            raise PersistentStoreFailure("Sync state is unavailable")
        revision = row.get("active_revision")
        request_sequence = row.get("request_sequence")
        if (
            isinstance(revision, bool)
            or not isinstance(revision, int)
            or revision < 0
            or isinstance(request_sequence, bool)
            or not isinstance(request_sequence, int)
            or request_sequence < 0
        ):
            raise PersistentStoreFailure("Stored sync state is invalid")
        return dict(row)

    def claim_sync_job(
        self, *, worker_id: str, lease_seconds: int = 300
    ) -> Mapping[str, Any] | None:
        return self._rpc_row(
            "claim_onflows_sync_job",
            {
                "p_worker_id": worker_id,
                "p_lease_seconds": lease_seconds,
            },
        )

    def report_sync_progress(self, *, job_id, generation_id, lease_token, stage, percent):
        return self._json(self._request("POST", "/rpc/report_onflows_sync_progress", json={
            "p_job_id": job_id, "p_generation_id": generation_id,
            "p_lease_token": lease_token, "p_stage": stage, "p_percent": percent,
        }))

    def renew_sync_lease(
        self,
        *,
        job_id: str,
        generation_id: str,
        lease_token: str,
        lease_seconds: int = 300,
    ) -> bool:
        response = self._request(
            "POST",
            "/rpc/renew_onflows_sync_lease",
            json={
                "p_job_id": job_id,
                "p_generation_id": generation_id,
                "p_lease_token": lease_token,
                "p_lease_seconds": lease_seconds,
            },
        )
        value = self._json(response)
        if not isinstance(value, bool):
            raise PersistentStoreFailure("Sync lease response is invalid")
        return value

    def stage_analysis_generation(
        self,
        *,
        job_id: str,
        generation_id: str,
        lease_token: str,
        snapshot_payload: Mapping[str, Any],
        snapshot_hash: str,
        period_start: date,
        period_end: date,
        as_of: date,
        provenance: Mapping[str, Any],
        activities: list[Mapping[str, Any]],
        inherit_activities: bool = False,
    ) -> Mapping[str, Any]:
        normalized: list[dict[str, Any]] = []
        for activity in activities:
            source = activity.get("catalog_payload")
            catalog_payload = (
                dict(source) if isinstance(source, Mapping) else dict(activity)
            )
            activity_ref = activity.get("activity_ref") or catalog_payload.get(
                "activity_ref"
            )
            if not isinstance(activity_ref, str) or not activity_ref:
                raise PersistentStoreFailure(
                    "Generation activity identity is invalid"
                )
            normalized.append(
                {
                    "activity_ref": activity_ref,
                    "start_at_utc": activity.get(
                        "start_at_utc", catalog_payload.get("start_at_utc")
                    ),
                    "local_date": activity.get(
                        "local_date", catalog_payload.get("local_date")
                    ),
                    "catalog_payload": catalog_payload,
                    "payload_hash": activity.get("payload_hash")
                    or self._canonical_payload_hash(catalog_payload),
                    "input_key": activity.get("input_key"),
                    "canonical_run_key": activity.get("canonical_run_key")
                    or catalog_payload.get("latest_canonical_run_key"),
                    "shadow_run_key": activity.get("shadow_run_key")
                    or catalog_payload.get("latest_shadow_run_key"),
                }
            )
        row = self._rpc_row(
            "stage_onflows_analysis_generation",
            {
                "p_job_id": job_id,
                "p_generation_id": generation_id,
                "p_lease_token": lease_token,
                "p_snapshot_payload": dict(snapshot_payload),
                "p_snapshot_hash": snapshot_hash,
                "p_period_start": period_start.isoformat(),
                "p_period_end": period_end.isoformat(),
                "p_as_of": as_of.isoformat(),
                "p_provenance": dict(provenance),
                "p_activities": normalized,
                "p_inherit_activities": inherit_activities,
            },
        )
        if row is None or row.get("outcome") not in {"READY", "ALREADY_READY"}:
            raise PersistentStoreFailure("Analysis generation could not be staged")
        return dict(row)

    def complete_empty_initial_sync(self, *, job_id: str, generation_id: str, lease_token: str) -> str:
        row = self._rpc_row("complete_onflows_empty_initial_sync", {
            "p_job_id": job_id, "p_generation_id": generation_id, "p_lease_token": lease_token,
        })
        if not row or row.get("outcome") not in {"NO_ACTIVITIES", "LEASE_LOST"}:
            raise PersistentStoreFailure("Invalid empty initial sync response")
        return row["outcome"]

    def activate_analysis_generation(
        self, *, job_id: str, generation_id: str, lease_token: str
    ) -> Mapping[str, Any]:
        row = self._rpc_row(
            "activate_onflows_analysis_generation",
            {
                "p_job_id": job_id,
                "p_generation_id": generation_id,
                "p_lease_token": lease_token,
            },
        )
        if row is None or row.get("outcome") not in {
            "ACTIVATED",
            "STALE",
            "LEASE_LOST",
        }:
            raise PersistentStoreFailure("Analysis activation response is invalid")
        return dict(row)

    def fail_sync_job(
        self,
        *,
        job_id: str,
        generation_id: str,
        lease_token: str,
        error_code: str,
        retryable: bool,
        retry_after_seconds: int | None = None,
    ) -> Mapping[str, Any]:
        row = self._rpc_row(
            "fail_onflows_sync_job",
            {
                "p_job_id": job_id,
                "p_generation_id": generation_id,
                "p_lease_token": lease_token,
                "p_error_code": error_code,
                "p_retryable": retryable,
                "p_retry_after_seconds": retry_after_seconds,
            },
        )
        if row is None or row.get("status") not in {
            "RETRY_WAIT",
            "FAILED",
            "SUPERSEDED",
            "LEASE_LOST",
        }:
            raise PersistentStoreFailure("Sync failure response is invalid")
        return dict(row)

    def rollback_analysis_generation(
        self, *, athlete_alias: str, target_generation_id: str
    ) -> Mapping[str, Any]:
        row = self._rpc_row(
            "rollback_onflows_analysis_generation",
            {
                "p_athlete_alias": athlete_alias,
                "p_target_generation_id": target_generation_id,
            },
        )
        if row is None or row.get("outcome") != "ROLLED_BACK":
            raise PersistentStoreFailure("Analysis rollback response is invalid")
        return dict(row)

    def maintain_analysis_history(
        self, *, athlete_alias: str
    ) -> Mapping[str, int]:
        """Invoke the fixed server-owned retention policy once."""
        row = self._rpc_row(
            "maintain_onflows_analysis_history", {"p_alias": athlete_alias},
            # The live recovery/archival checks can exceed the normal 15 s read
            # timeout. Allow the RPC's 30 s SQL budget plus a network margin.
            # This POST still has exactly one attempt on ambiguous failures.
            timeout=httpx.Timeout(35.0, connect=5.0),
        )
        return self._analysis_retention_counts(row)

    def prune_analysis_generations(
        self,
        *,
        athlete_alias: str,
        keep_superseded: int = 5,
        terminal_older_than_days: int = 30,
        batch_limit: int = 100,
    ) -> Mapping[str, int]:
        if (
            not 1 <= keep_superseded <= 50
            or not 30 <= terminal_older_than_days <= 365
            or not 1 <= batch_limit <= 1000
        ):
            raise ValueError("invalid analysis retention policy")
        row = self._rpc_row(
            "prune_onflows_analysis_generations",
            {
                "p_athlete_alias": athlete_alias,
                "p_keep_superseded": keep_superseded,
                "p_terminal_older_than": f"{terminal_older_than_days} days",
                "p_batch_limit": batch_limit,
            },
        )
        return self._analysis_retention_counts(row)

    @staticmethod
    def _analysis_retention_counts(
        row: Mapping[str, Any] | None,
    ) -> Mapping[str, int]:
        count_keys = (
            "deleted_generations",
            "deleted_activity_rows",
            "deleted_jobs",
            "deleted_shadow_runs",
            "deleted_canonical_runs",
            "deleted_model_inputs",
            "deleted_catalog_rows",
        )
        if row is None or any(
            isinstance(row.get(key), bool)
            or not isinstance(row.get(key), int)
            or int(row[key]) < 0
            for key in count_keys
        ):
            raise PersistentStoreFailure("Analysis retention response is invalid")
        return {key: int(row[key]) for key in count_keys}

    def publish_activity_shadow(
        self,
        *,
        athlete_alias: str,
        activity_ref: str,
        input_payload: Mapping[str, Any],
        derived_payload: Mapping[str, Any],
    ) -> str:
        """Atomically publish immutable input plus one append-only derived run."""
        input_hash = str(input_payload.get("input_hash") or "")
        result_hash = str(derived_payload.get("result_hash") or "")
        if len(input_hash) != 64 or len(result_hash) != 64:
            raise PersistentStoreFailure("Activity shadow hashes are invalid")
        input_key = hashlib.sha256(
            f"{athlete_alias}|{activity_ref}|{input_hash}".encode("utf-8")
        ).hexdigest()
        versions = "|".join(
            str(derived_payload.get(name) or "")
            for name in (
                "vflat_model_version",
                "vflat_config_version",
                "hrmod_model_version",
                "hrmod_config_version",
                "terrain_model_version",
            )
        )
        run_key = hashlib.sha256(
            f"{input_key}|{versions}|{result_hash}".encode("utf-8")
        ).hexdigest()
        self._request(
            "POST",
            "/rpc/publish_onflows_activity_shadow",
            json={
                "p_input_key": input_key,
                "p_athlete_alias": athlete_alias,
                "p_activity_ref": activity_ref,
                "p_input_hash": input_hash,
                "p_input_schema_version": str(input_payload.get("schema_version") or ""),
                "p_input_payload": dict(input_payload),
                "p_run_key": run_key,
                "p_result_hash": result_hash,
                "p_derived_schema_version": str(derived_payload.get("schema_version") or ""),
                "p_vflat_model_version": derived_payload.get("vflat_model_version"),
                "p_vflat_config_version": derived_payload.get("vflat_config_version"),
                "p_hrmod_model_version": derived_payload.get("hrmod_model_version"),
                "p_hrmod_config_version": derived_payload.get("hrmod_config_version"),
                "p_terrain_model_version": derived_payload.get("terrain_model_version"),
                "p_result_payload": encode_shadow_payload(derived_payload),
            },
            headers={"Prefer": "return=minimal"},
            timeout=httpx.Timeout(60.0, connect=5.0),
        )
        return run_key

    def publish_canonical_activity_result(
        self,
        *,
        athlete_alias: str,
        activity_ref: str,
        scientific_input_hash: str,
        result_payload: Mapping[str, Any],
    ) -> str:
        """Publish one immutable canonical result and advance its catalog pointer."""

        if len(scientific_input_hash) != 64:
            raise PersistentStoreFailure(
                "Canonical scientific input hash is invalid"
            )
        rendered = json.dumps(
            dict(result_payload),
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        )
        result_hash = hashlib.sha256(rendered.encode("utf-8")).hexdigest()
        run_key = hashlib.sha256(
            (
                f"{athlete_alias}|{activity_ref}|{scientific_input_hash}|"
                f"{result_hash}"
            ).encode("utf-8")
        ).hexdigest()
        self._request(
            "POST",
            "/rpc/publish_onflows_canonical_activity_result",
            json={
                "p_run_key": run_key,
                "p_athlete_alias": athlete_alias,
                "p_activity_ref": activity_ref,
                "p_scientific_input_hash": scientific_input_hash,
                "p_result_hash": result_hash,
                "p_schema_version": str(
                    result_payload.get("schema_version") or ""
                ),
                "p_model_version": str(
                    result_payload.get("model_version") or ""
                ),
                "p_result_payload": dict(result_payload),
            },
            headers={"Prefer": "return=minimal"},
        )
        return run_key

    def store_canonical_activity_result(
        self,
        *,
        athlete_alias: str,
        activity_ref: str,
        scientific_input_hash: str,
        result_payload: Mapping[str, Any],
    ) -> str:
        """Insert one immutable run without advancing the legacy catalog."""

        if len(scientific_input_hash) != 64:
            raise PersistentStoreFailure(
                "Canonical scientific input hash is invalid"
            )
        rendered = json.dumps(
            dict(result_payload),
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        )
        result_hash = hashlib.sha256(rendered.encode("utf-8")).hexdigest()
        run_key = hashlib.sha256(
            (
                f"{athlete_alias}|{activity_ref}|{scientific_input_hash}|"
                f"{result_hash}"
            ).encode("utf-8")
        ).hexdigest()
        self._request(
            "POST",
            "/rpc/store_onflows_canonical_activity_result",
            json={
                "p_run_key": run_key,
                "p_athlete_alias": athlete_alias,
                "p_activity_ref": activity_ref,
                "p_scientific_input_hash": scientific_input_hash,
                "p_result_hash": result_hash,
                "p_schema_version": str(
                    result_payload.get("schema_version") or ""
                ),
                "p_model_version": str(result_payload.get("model_version") or ""),
                "p_result_payload": dict(result_payload),
            },
            headers={"Prefer": "return=minimal"},
        )
        return run_key

    def activity_shadow(
        self, athlete_alias: str, activity_ref: str
    ) -> Mapping[str, Any] | None:
        if self._generation_reads:
            pointer = self._active_activity_pointer(athlete_alias, activity_ref)
            if pointer is None or not pointer.get("shadow_run_key"):
                return None
            alias = quote(athlete_alias, safe="")
            reference = quote(activity_ref, safe="")
            run_key = quote(str(pointer["shadow_run_key"]), safe="")
            response = self._request(
                "GET",
                "/onflows_activity_derived_runs?select=result_payload"
                f"&run_key=eq.{run_key}&athlete_alias=eq.{alias}"
                f"&activity_ref=eq.{reference}&limit=1",
            )
            payload = self._json(response)
            if not isinstance(payload, list) or not payload:
                raise PersistentStoreFailure(
                    "Pinned activity shadow result is unavailable"
                )
            result = (
                payload[0].get("result_payload")
                if isinstance(payload[0], Mapping)
                else None
            )
            if not isinstance(result, Mapping):
                raise PersistentStoreFailure(
                    "Pinned activity shadow result is invalid"
                )
            return self._decode_shadow(result, str(pointer["shadow_run_key"]))
        alias = quote(athlete_alias, safe="")
        reference = quote(activity_ref, safe="")
        response = self._request(
            "GET",
            "/onflows_activity_derived_runs?select=run_key,result_payload,created_at"
            f"&athlete_alias=eq.{alias}&activity_ref=eq.{reference}"
            "&order=created_at.desc&limit=1",
        )
        payload = self._json(response)
        if not isinstance(payload, list) or not payload:
            return None
        row = payload[0]
        result = row.get("result_payload") if isinstance(row, Mapping) else None
        if not isinstance(result, Mapping):
            raise PersistentStoreFailure("Stored activity shadow result is invalid")
        return self._decode_shadow(result, str(row.get("run_key") or ""))

    def _hydrate_history(self, payload, kind, key):
        try:
            return self._history_archive.hydrate(payload, kind, key)
        except ValueError as exc:
            raise PersistentStoreFailure("Stored history archive is unavailable or invalid") from exc

    def history_window(self, operation, *, alias=None, token=None, model_key=None, payload=None):
        return self._json(self._request("POST", "/rpc/onflows_history_window", json={
            "p_operation": operation, "p_alias": alias, "p_token": token,
            "p_model_key": model_key, "p_payload": payload}))

    def history_day_inputs(self, alias, first, last):
        return self._json(self._request("POST", "/rpc/read_onflows_history_day_inputs", json={
            "p_alias": alias, "p_first": first.isoformat(), "p_last": last.isoformat()}))

    def learning_history_view(self, alias, *, days, end, model_key):
        return self._json(self._request("POST", "/rpc/read_onflows_learning_history", json={
            "p_alias": alias, "p_days": days, "p_end": end.isoformat() if end else None,
            "p_model_key": model_key}))

    def archive_due_history(self):
        from .history_archive import run
        policy = self._json(self._request("GET", "/onflows_history_archive_policy?select=enabled,batch_rows&id=eq.true&limit=1"))
        if not isinstance(policy, list) or len(policy) != 1:
            raise PersistentStoreFailure("History archive policy is unavailable")
        if policy[0].get("enabled") is not True:
            return {"scanned": 0, "mode": "disabled"}
        return run(self, apply=True, max_rows=policy[0]["batch_rows"], cursors=self._history_archive_cursors)

    def expire_analysis_cleanup_recovery(self, *, batch_limit: int = 10) -> int:
        """Expire bounded technical recovery payloads globally, preserving history."""
        if type(batch_limit) is not int or not 1 <= batch_limit <= 50:
            raise ValueError("Cleanup recovery expiry batch limit must be between 1 and 50")
        result = self._json(self._request(
            "POST", "/rpc/expire_onflows_analysis_cleanup_recovery",
            json={"p_limit": batch_limit},
        ))
        if type(result) is not int or not 0 <= result <= batch_limit:
            raise PersistentStoreFailure("Cleanup recovery expiry result is invalid")
        return result

    def _decode_shadow(self, payload: Mapping[str, Any], run_key: str = "") -> dict[str, Any]:
        from .request_metrics import current_metrics
        hydrated = self._hydrate_history(payload, "shadow", run_key)
        started = perf_counter()
        try:
            return decode_shadow_payload(hydrated)
        except ValueError as exc:
            raise PersistentStoreFailure("Stored activity shadow encoding is invalid") from exc
        finally:
            metrics = current_metrics.get()
            if metrics is not None:
                metrics.shadow_decode_seconds += perf_counter() - started

    def activity_speed_history_samples(
        self, athlete_alias: str, run_keys: tuple[str, ...]
    ) -> Mapping[str, Mapping[str, Any]]:
        """Batch immutable speed/HR masks for planning; never follow latest runs."""
        return self._activity_speed_samples(athlete_alias,run_keys,hr_mask=True)

    def iter_hr_calibration_recordings(self, athlete_alias, activities):
        """Read only affected, generation-pinned inputs, decoding one at a time."""
        alias = quote(athlete_alias, safe="")
        for offset in range(0, len(activities), 4):
            batch = activities[offset:offset+4]
            keys = [r["latest_shadow_run_key"] for r in batch]
            if any(not isinstance(k, str) or not re.fullmatch(r"[a-f0-9]{64}", k) for k in keys):
                raise PersistentStoreFailure("Invalid pinned HR calibration key")
            runs = self._json(self._request("GET", "/onflows_activity_derived_runs"
                "?select=run_key,activity_ref,input_key,result_payload"
                f"&athlete_alias=eq.{alias}&run_key=in.({','.join(keys)})&limit=4"))
            runs = {r["run_key"]: r for r in runs}
            if set(runs) != set(keys):
                raise PersistentStoreFailure("Pinned HR calibration recordings are unavailable")
            inputs = self._json(self._request("GET", "/onflows_activity_model_inputs"
                "?select=input_key,activity_ref,input_payload"
                f"&athlete_alias=eq.{alias}&input_key=in.({','.join(r['input_key'] for r in runs.values())})&limit=4"))
            inputs = {r["input_key"]: r for r in inputs}
            for activity in batch:
                run = runs[activity["latest_shadow_run_key"]]
                original = inputs.get(run["input_key"])
                if (not original or original["activity_ref"] != activity["activity_ref"]
                        or run["activity_ref"] != activity["activity_ref"]
                        or activity.get("input_key") != run["input_key"]):
                    raise PersistentStoreFailure("Pinned HR calibration input mismatch")
                yield activity, self._hydrate_history(original["input_payload"], "input", run["input_key"]), \
                    self._decode_shadow(run["result_payload"], run["run_key"])

    def publish_recalibrated_shadow(self, *, athlete_alias, activity_ref, input_key, derived_payload):
        """Append a derived result referencing the existing immutable raw input."""
        versions = "|".join(str(derived_payload.get(name) or "") for name in (
            "vflat_model_version", "vflat_config_version", "hrmod_model_version",
            "hrmod_config_version", "terrain_model_version"))
        result_hash = derived_payload["result_hash"]
        run_key = hashlib.sha256(f"{input_key}|{versions}|{result_hash}".encode()).hexdigest()
        self._request("POST", "/onflows_activity_derived_runs?on_conflict=run_key", json={
            "run_key": run_key, "input_key": input_key, "athlete_alias": athlete_alias,
            "activity_ref": activity_ref, "result_hash": result_hash,
            "schema_version": derived_payload["schema_version"],
            **{name: derived_payload.get(name) for name in ("vflat_model_version", "vflat_config_version",
                "hrmod_model_version", "hrmod_config_version", "terrain_model_version")},
            "result_payload": encode_shadow_payload(derived_payload, fast=True)},
            headers={"Prefer": "resolution=ignore-duplicates,return=minimal"},
            timeout=httpx.Timeout(60.0, connect=5.0))
        return run_key

    def activity_speed_exposure_samples(self, athlete_alias, run_keys):
        """On-demand speed exposure does not download the full HR time series."""
        return self._activity_speed_samples(athlete_alias,run_keys,hr_mask=False)

    def iter_activity_speed_history_samples(self, athlete_alias, run_keys):
        """Keep a compressed ten-run batch, decoding only the current recording."""
        return self._iter_activity_speed_samples(athlete_alias, run_keys, hr_mask=True)

    def iter_activity_speed_exposure_samples(self, athlete_alias, run_keys):
        return self._iter_activity_speed_samples(athlete_alias, run_keys, hr_mask=False)

    def _activity_speed_samples(self, athlete_alias, run_keys, *, hr_mask):
        if any(not isinstance(key, str) or not re.fullmatch(r"[a-f0-9]{64}", key) for key in run_keys):
            raise PersistentStoreFailure("Invalid speed history run key")
        return dict(self._iter_activity_speed_samples(athlete_alias, tuple(sorted(set(run_keys))), hr_mask=hr_mask))

    def _iter_activity_speed_samples(self, athlete_alias, run_keys, *, hr_mask):
        if any(not isinstance(key, str) or not re.fullmatch(r"[a-f0-9]{64}", key) for key in run_keys):
            raise PersistentStoreFailure("Invalid speed history run key")
        keys = list(run_keys)
        fields = ("configuration_fingerprint", "vflat_model_version", "vflat_config_version", "trainability_index",
                  "speed_test_series", "speed_load_summary") + (("timeseries",) if hr_mask else ())
        selection = "run_key,activity_ref," + ",".join(f"{name}:result_payload->{name}" for name in fields)
        for offset in range(0, len(keys), 10):
            batch = keys[offset:offset+10]
            rows = self._json(self._request("GET",
                f"/onflows_activity_derived_runs?select={selection}"
                f"&athlete_alias=eq.{quote(athlete_alias, safe='')}&run_key=in.({','.join(batch)})&limit=10"))
            if not isinstance(rows, list):
                raise PersistentStoreFailure("Stored speed history samples are invalid")
            indexed = {}
            for row in rows:
                if (not isinstance(row, Mapping) or row.get("run_key") not in batch
                        or not isinstance(row.get("activity_ref"), str) or row["run_key"] in indexed):
                    raise PersistentStoreFailure("Stored speed history identity is invalid")
                indexed[row["run_key"]] = row
            if set(indexed) != set(batch):
                raise PersistentStoreFailure("Pinned speed history samples are unavailable")
            for key in batch:
                row = indexed[key]
                yield key, {"run_key": key, "activity_ref": row["activity_ref"],
                    "shadow_payload": self._decode_shadow({name: row.get(name) for name in fields}, key)}

    def trainability_summaries(
        self, athlete_alias: str, run_keys: tuple[str, ...]
    ) -> Mapping[str, Mapping[str, Any]]:
        """Read only small summaries for immutable keys from one pinned calendar."""
        if any(not re.fullmatch(r"[a-f0-9]{64}", key) for key in run_keys):
            raise PersistentStoreFailure("Invalid trainability run key")
        result: dict[str, Mapping[str, Any]] = {}
        unique_keys = sorted(set(run_keys))
        for offset in range(0, len(unique_keys), 50):
            batch = unique_keys[offset:offset + 50]
            response = self._request(
                "GET", "/onflows_activity_run_summaries?select=run_key,activity_ref,trainability_index"
                f"&athlete_alias=eq.{quote(athlete_alias, safe='') }"
                f"&run_key=in.({','.join(batch)})&limit=50",
            )
            rows = self._json(response)
            if not isinstance(rows, list):
                raise PersistentStoreFailure("Stored trainability summaries are invalid")
            for row in rows:
                if not isinstance(row, Mapping) or row.get("run_key") not in batch:
                    raise PersistentStoreFailure("Stored trainability summary is invalid")
                result[str(row["run_key"])] = dict(row)
        if set(result) != set(unique_keys):
            raise PersistentStoreFailure("Pinned trainability results are unavailable")
        return result

    def activity_shadow_index(
        self, athlete_alias: str
    ) -> tuple[Mapping[str, Any], ...]:
        if self._generation_reads:
            return tuple(
                {
                    key: value
                    for key, value in row.items()
                    if key != "zone_summary"
                }
                for row in self._active_activity_shadow_rows(athlete_alias)
            )
        alias = quote(athlete_alias, safe="")
        selected = quote(
            "activity_ref,run_key,created_at,vflat_model_version,hrmod_model_version,terrain_model_version",
            safe=",",
        )
        response = self._request(
            "GET",
            f"/onflows_activity_derived_runs?select={selected}&athlete_alias=eq.{alias}"
            "&order=created_at.desc&limit=1000",
        )
        payload = self._json(response)
        if not isinstance(payload, list):
            raise PersistentStoreFailure("Stored activity shadow index is invalid")
        latest: dict[str, dict[str, Any]] = {}
        for row in payload:
            if not isinstance(row, Mapping) or not isinstance(row.get("activity_ref"), str):
                raise PersistentStoreFailure("Stored activity shadow index is invalid")
            latest.setdefault(str(row["activity_ref"]), dict(row))
        return tuple(latest.values())

    def activity_shadow_zone_summaries(
        self, athlete_alias: str, activity_refs: tuple[str, ...]
    ) -> Mapping[str, list[Mapping[str, Any]]]:
        if not activity_refs:
            return {}
        if self._generation_reads:
            requested = set(activity_refs)
            result: dict[str, list[Mapping[str, Any]]] = {}
            for row in self._active_activity_shadow_rows(athlete_alias):
                activity_ref = row.get("activity_ref")
                zones = row.get("zone_summary")
                if activity_ref not in requested:
                    continue
                if not isinstance(zones, list) or not all(
                    isinstance(zone, Mapping) for zone in zones
                ):
                    raise PersistentStoreFailure(
                        "Pinned HRmod zone summaries are invalid"
                    )
                result[str(activity_ref)] = [dict(zone) for zone in zones]
            return result
        alias = quote(athlete_alias, safe="")
        response = self._request(
            "GET",
            "/onflows_activity_derived_runs?select=activity_ref,"
            "zone_summary:result_payload->zone_summary,created_at"
            f"&athlete_alias=eq.{alias}&order=created_at.desc&limit=1000",
        )
        payload = self._json(response)
        if not isinstance(payload, list):
            raise PersistentStoreFailure("Stored HRmod zone summaries are invalid")
        requested = set(activity_refs)
        latest: dict[str, list[Mapping[str, Any]]] = {}
        for row in payload:
            if not isinstance(row, Mapping):
                raise PersistentStoreFailure("Stored HRmod zone summaries are invalid")
            activity_ref = row.get("activity_ref")
            zones = row.get("zone_summary")
            if (
                not isinstance(activity_ref, str)
                or activity_ref not in requested
                or activity_ref in latest
            ):
                continue
            if zones is not None and not (
                isinstance(zones, list)
                and all(isinstance(zone, Mapping) for zone in zones)
            ):
                raise PersistentStoreFailure("Stored HRmod zone summaries are invalid")
            latest[activity_ref] = list(zones or [])
        return latest

    def resolve_activity_ref(
        self, athlete_alias: str, provider_activity_key: str
    ) -> str:
        response = self._request(
            "POST",
            "/rpc/resolve_onflows_activity_ref",
            json={
                "p_athlete_alias": athlete_alias,
                "p_provider_activity_key": provider_activity_key,
            },
        )
        payload = self._json(response)
        if not isinstance(payload, str) or not payload.startswith("act_"):
            raise PersistentStoreFailure("Stable activity identity could not be resolved")
        return payload

    def upsert_activity_catalog(
        self, athlete_alias: str, activities: list[Mapping[str, Any]]
    ) -> None:
        if not activities:
            return
        if any(
            len(str(activity.get("provider_activity_key") or "")) != 64
            for activity in activities
        ):
            raise PersistentStoreFailure(
                "Activity catalog provider identity is incomplete"
            )
        payload = [
            {
                **{k: v for k, v in activity.items() if k not in {"refresh_checkpoint", "speed_candidate_summary"}},
                "athlete_alias": athlete_alias,
                "metadata_synced_at": datetime.now(timezone.utc).isoformat(),
                "last_seen_at": datetime.now(timezone.utc).isoformat(),
            }
            for activity in activities
        ]
        self._request(
            "POST",
            "/onflows_activity_catalog?on_conflict=activity_ref",
            json=payload,
            headers={"Prefer": "resolution=merge-duplicates,return=minimal"},
        )

    def activity_calendar(
        self, athlete_alias: str, period_start: Any, period_end: Any
    ) -> tuple[Mapping[str, Any], ...]:
        if self._generation_reads:
            calendar = self.active_activity_calendar(
                athlete_alias, period_start, period_end
            )
            if calendar is None:
                return ()
            return tuple(dict(row) for row in calendar["activities"])
        alias = quote(athlete_alias, safe="")
        selected = quote(
            "activity_ref,start_at_utc,start_local,local_date,timezone,utc_offset_minutes,"
            "sport,activity_type,activity_sub_type,name,moving_time_s,elapsed_time_s,"
            "recording_time_s,distance_m,elevation_gain_m,average_hr_bpm,max_hr_bpm,provider_rpe,provider_feel,"
            "average_speed_mps,max_speed_mps,canonical_training_load,quality_status,"
            "quality_reason,hr_coverage_percent,canonical_summary,latest_shadow_run_key,intervals",
            safe=",",
        )
        response = self._request(
            "GET",
            f"/onflows_activity_catalog?select={selected}&athlete_alias=eq.{alias}"
            f"&local_date=gte.{period_start.isoformat()}&local_date=lte.{period_end.isoformat()}"
            "&order=start_at_utc.asc,activity_ref.asc&limit=1000",
        )
        payload = self._json(response)
        if not isinstance(payload, list) or not all(isinstance(row, Mapping) for row in payload):
            raise PersistentStoreFailure("Stored activity calendar is invalid")
        rows = [dict(row) for row in payload]
        if any(not row.get("latest_shadow_run_key") for row in rows):
            existing_runs = {
                str(run["activity_ref"]): str(run["run_key"])
                for run in self.activity_shadow_index(athlete_alias)
                if run.get("activity_ref") and run.get("run_key")
            }
            for row in rows:
                row["latest_shadow_run_key"] = row.get(
                    "latest_shadow_run_key"
                ) or existing_runs.get(str(row.get("activity_ref") or ""))
        return tuple(rows)

    def activity_detail(
        self, athlete_alias: str, activity_ref: str
    ) -> Mapping[str, Any] | None:
        if self._generation_reads:
            pointer = self._active_activity_pointer(athlete_alias, activity_ref)
            if pointer is None:
                return None
            catalog = pointer.get("catalog_payload")
            if not isinstance(catalog, Mapping):
                raise PersistentStoreFailure(
                    "Pinned activity catalog payload is invalid"
                )
            return {
                **dict(catalog),
                "activity_ref": activity_ref,
                "latest_canonical_run_key": pointer.get("canonical_run_key"),
                "latest_shadow_run_key": pointer.get("shadow_run_key"),
                "previous_activity_ref": pointer.get("previous_activity_ref"),
                "next_activity_ref": pointer.get("next_activity_ref"),
                "shadow_available": bool(pointer.get("shadow_run_key")),
            }
        alias = quote(athlete_alias, safe="")
        reference = quote(activity_ref, safe="")
        response = self._request(
            "GET",
            "/onflows_activity_catalog?select=*"
            f"&athlete_alias=eq.{alias}&activity_ref=eq.{reference}&limit=1",
        )
        payload = self._json(response)
        if not isinstance(payload, list) or not payload:
            return None
        row = payload[0]
        if not isinstance(row, Mapping):
            raise PersistentStoreFailure("Stored activity detail is invalid")
        start = str(row.get("start_at_utc") or "")
        previous = self._request(
            "GET",
            "/onflows_activity_catalog?select=activity_ref"
            f"&athlete_alias=eq.{alias}&start_at_utc=lt.{quote(start, safe=':-.TZ')}"
            "&order=start_at_utc.desc,activity_ref.desc&limit=1",
        ) if start else None
        following = self._request(
            "GET",
            "/onflows_activity_catalog?select=activity_ref"
            f"&athlete_alias=eq.{alias}&start_at_utc=gt.{quote(start, safe=':-.TZ')}"
            "&order=start_at_utc.asc,activity_ref.asc&limit=1",
        ) if start else None
        previous_payload = self._json(previous) if previous is not None else []
        following_payload = self._json(following) if following is not None else []
        shadow_run_key = (
            row.get("latest_shadow_run_key")
            or self.latest_activity_shadow_run_key(athlete_alias, activity_ref)
        )
        return {
            **dict(row),
            "latest_shadow_run_key": shadow_run_key,
            "previous_activity_ref": (
                previous_payload[0].get("activity_ref")
                if isinstance(previous_payload, list) and previous_payload and isinstance(previous_payload[0], Mapping)
                else None
            ),
            "next_activity_ref": (
                following_payload[0].get("activity_ref")
                if isinstance(following_payload, list) and following_payload and isinstance(following_payload[0], Mapping)
                else None
            ),
            "shadow_available": bool(shadow_run_key),
        }

    def activity_series(
        self, athlete_alias: str, activity_ref: str
    ) -> Mapping[str, Any] | None:
        from .activity_catalog import downsample_model_input

        if self._generation_reads:
            pointer = self._active_activity_pointer(athlete_alias, activity_ref)
            if pointer is None or not pointer.get("input_key"):
                return None
            alias = quote(athlete_alias, safe="")
            reference = quote(activity_ref, safe="")
            input_key = quote(str(pointer["input_key"]), safe="")
            response = self._request(
                "GET",
                "/onflows_activity_model_inputs?select=input_payload"
                f"&input_key=eq.{input_key}&athlete_alias=eq.{alias}"
                f"&activity_ref=eq.{reference}&limit=1",
            )
            payload = self._json(response)
            if not isinstance(payload, list) or not payload:
                raise PersistentStoreFailure(
                    "Pinned activity series is unavailable"
                )
            source = (
                payload[0].get("input_payload")
                if isinstance(payload[0], Mapping)
                else None
            )
            if not isinstance(source, Mapping):
                raise PersistentStoreFailure("Pinned activity series is invalid")
            return downsample_model_input(self._hydrate_history(source, "input", str(pointer["input_key"])))
        alias = quote(athlete_alias, safe="")
        reference = quote(activity_ref, safe="")
        response = self._request(
            "GET",
            "/onflows_activity_model_inputs?select=input_key,input_payload,created_at"
            f"&athlete_alias=eq.{alias}&activity_ref=eq.{reference}"
            "&order=created_at.desc&limit=1",
        )
        payload = self._json(response)
        if not isinstance(payload, list) or not payload:
            return None
        row = payload[0]
        source = row.get("input_payload") if isinstance(row, Mapping) else None
        if not isinstance(source, Mapping):
            raise PersistentStoreFailure("Stored activity series is invalid")
        return downsample_model_input(self._hydrate_history(source, "input", str(row.get("input_key") or "")))

    def latest_activity_input_hash(
        self, athlete_alias: str, activity_ref: str
    ) -> str | None:
        alias = quote(athlete_alias, safe="")
        reference = quote(activity_ref, safe="")
        response = self._request(
            "GET",
            "/onflows_activity_model_inputs?select=input_hash,created_at"
            f"&athlete_alias=eq.{alias}&activity_ref=eq.{reference}"
            "&order=created_at.desc&limit=1",
        )
        payload = self._json(response)
        if not isinstance(payload, list) or not payload:
            return None
        value = payload[0].get("input_hash") if isinstance(payload[0], Mapping) else None
        if not isinstance(value, str) or len(value) != 64:
            raise PersistentStoreFailure("Stored activity input hash is invalid")
        return value

    def latest_activity_shadow_run_metadata(
        self, athlete_alias: str, activity_ref: str
    ) -> Mapping[str, Any] | None:
        alias = quote(athlete_alias, safe="")
        reference = quote(activity_ref, safe="")
        response = self._request(
            "GET",
            "/onflows_activity_run_summaries?select=run_key,configuration_fingerprint,created_at"
            f"&athlete_alias=eq.{alias}&activity_ref=eq.{reference}"
            "&order=created_at.desc&limit=1",
        )
        payload = self._json(response)
        if not isinstance(payload, list) or not payload:
            return None
        row = payload[0]
        if not isinstance(row, Mapping):
            raise PersistentStoreFailure("Stored activity shadow metadata is invalid")
        run_key = row.get("run_key")
        fingerprint = row.get("configuration_fingerprint")
        if not isinstance(run_key, str) or len(run_key) != 64:
            raise PersistentStoreFailure("Stored activity shadow run key is invalid")
        if fingerprint is not None and (
            not isinstance(fingerprint, str) or len(fingerprint) != 64
        ):
            raise PersistentStoreFailure(
                "Stored activity shadow configuration fingerprint is invalid"
            )
        return {
            "run_key": run_key,
            "configuration_fingerprint": fingerprint,
        }

    def latest_activity_shadow_run_key(
        self, athlete_alias: str, activity_ref: str
    ) -> str | None:
        if self._generation_reads:
            pointer = self._active_activity_pointer(athlete_alias, activity_ref)
            value = pointer.get("shadow_run_key") if pointer is not None else None
            return str(value) if value else None
        alias = quote(athlete_alias, safe="")
        reference = quote(activity_ref, safe="")
        response = self._request(
            "GET",
            "/onflows_activity_derived_runs?select=run_key,created_at"
            f"&athlete_alias=eq.{alias}&activity_ref=eq.{reference}"
            "&order=created_at.desc&limit=1",
        )
        payload = self._json(response)
        if not isinstance(payload, list) or not payload:
            return None
        value = payload[0].get("run_key") if isinstance(payload[0], Mapping) else None
        if not isinstance(value, str) or len(value) != 64:
            raise PersistentStoreFailure("Stored activity shadow run key is invalid")
        return value

    def _active_activity_pointer(
        self, athlete_alias: str, activity_ref: str
    ) -> Mapping[str, Any] | None:
        row = self._rpc_row(
            "active_onflows_activity",
            {
                "p_athlete_alias": athlete_alias,
                "p_activity_ref": activity_ref,
            },
        )
        if row is None:
            return None
        catalog = row.get("catalog_payload")
        if not isinstance(catalog, Mapping):
            raise PersistentStoreFailure("Pinned activity pointer is invalid")
        for key in ("input_key", "canonical_run_key", "shadow_run_key"):
            value = row.get(key)
            if value is not None and (
                not isinstance(value, str) or len(value) != 64
            ):
                raise PersistentStoreFailure("Pinned activity pointer is invalid")
        return dict(row)

    def _active_activity_shadow_rows(
        self, athlete_alias: str
    ) -> list[Mapping[str, Any]]:
        rows = self._rpc_rows(
            "active_onflows_activity_shadow_index",
            {"p_athlete_alias": athlete_alias},
        )
        rendered: list[Mapping[str, Any]] = []
        for row in rows:
            activity_ref = row.get("activity_ref")
            run_key = row.get("run_key")
            if (
                not isinstance(activity_ref, str)
                or not isinstance(run_key, str)
                or len(run_key) != 64
            ):
                raise PersistentStoreFailure(
                    "Pinned activity shadow index is invalid"
                )
            rendered.append(dict(row))
        return rendered


__all__ = [
    "OAuthConnection",
    "PendingOAuthState",
    "PersistentStoreConfigurationError",
    "PersistentStoreFailure",
    "SupabasePilotRepository",
    "TokenCipher",
]
