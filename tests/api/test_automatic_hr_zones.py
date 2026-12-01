"""Expert HRmax fallback is explicit, scoped and cannot overwrite manual zones."""
import base64
from types import SimpleNamespace

import httpx
import pytest
from fastapi.testclient import TestClient

from apps.api import dependencies
from apps.api.cloud import AthleteModelSettings
from apps.api.main import app
from apps.api.oauth_store import PersistentStoreFailure, SupabasePilotRepository
from biathlon.hr_zones import bounds_from_hrmax

# Synthetic percentages for contract testing, not a recommended expert scheme.
PERCENTAGES = (45, 72, 79, 89, 94, 100)
BOUNDS = (90, 144, 158, 178, 188, 200)
PATH = "/api/v2/athlete/settings"


@pytest.fixture
def settings_client(monkeypatch):
    items = {}
    repository = SimpleNamespace(
        connection=lambda _: SimpleNamespace(status="CONNECTED"),
        athlete_settings=lambda alias: items.get(alias),
        save_athlete_settings=lambda alias, settings: items.__setitem__(alias, settings),
    )
    monkeypatch.delenv("ONFLOWS_HRMAX_ZONE_PERCENTAGES", raising=False)
    monkeypatch.setenv("ONFLOWS_SERVICE_TOKEN", "test-token")
    monkeypatch.setattr(dependencies, "repository", lambda: repository)
    client = TestClient(app)
    client.headers.update({"Authorization": "Bearer test-token", "X-OnFlows-Athlete-Alias": "ath-test"})
    yield client, items


def test_approved_scheme_is_available_without_deployment_configuration(settings_client):
    client, items = settings_client
    assert client.get(PATH).json()["automatic_hr_zone_percentages"] == list(PERCENTAGES)
    response = client.put(PATH, json={"timezone":"UTC", "hrmax_bpm":200})
    assert response.status_code == 200
    assert response.json()["hr_zone_bounds_bpm"] == list(BOUNDS)


@pytest.mark.parametrize("old", ["50,60,70,80,90,100", "invalid"])
def test_old_deployment_configuration_cannot_replace_approved_policy(settings_client, monkeypatch, old):
    client, _ = settings_client
    monkeypatch.setenv("ONFLOWS_HRMAX_ZONE_PERCENTAGES", old)
    assert client.get(PATH).json()["automatic_hr_zone_percentages"] == list(PERCENTAGES)


def test_hrmax_only_creates_estimated_zones_with_saved_provenance(settings_client, monkeypatch):
    client, items = settings_client
    monkeypatch.setenv("ONFLOWS_HRMAX_ZONE_PERCENTAGES", ",".join(map(str, PERCENTAGES)))
    assert client.get(PATH).json()["automatic_hr_zone_percentages"] == list(PERCENTAGES)
    response = client.put(PATH, json={"timezone": "Europe/Sofia", "hrmax_bpm": 200})
    assert response.status_code == 200
    result = response.json()
    assert result["hr_zone_bounds_bpm"] == list(BOUNDS)
    assert result["hr_zone_source"] == "AUTOMATIC_HRMAX"
    assert result["hr_zone_percentages"] == list(PERCENTAGES)
    assert list(items) == ["ath-test"]
    assert client.get(PATH).json() == result

    # A deployment changing/removing its default cannot silently change this athlete's scheme.
    monkeypatch.delenv("ONFLOWS_HRMAX_ZONE_PERCENTAGES")
    updated = client.put(PATH, json={"timezone": "Europe/Sofia", "hrmax_bpm": 190}).json()
    assert updated["hr_zone_bounds_bpm"] == [86, 137, 150, 169, 179, 190]
    assert updated["hr_zone_percentages"] == list(PERCENTAGES)
    assert updated["automatic_hr_zone_percentages"] == list(PERCENTAGES)


def test_manual_boundaries_survive_hrmax_only_update_and_active_default(settings_client, monkeypatch):
    client, items = settings_client
    manual = (91, 123, 144, 166, 179, 199)
    items["ath-test"] = AthleteModelSettings(manual, "UTC", 200)
    monkeypatch.setenv("ONFLOWS_HRMAX_ZONE_PERCENTAGES", ",".join(map(str, PERCENTAGES)))
    result = client.put(PATH, json={"timezone": "UTC", "hrmax_bpm": 205}).json()
    assert result["hr_zone_bounds_bpm"] == [92, *manual[1:5], 205]
    assert result["hr_zone_source"] == "MANUAL"
    assert result["hr_zone_percentages"] is None
    # Changing source must be deliberate.
    result = client.put(PATH, json={"timezone": "UTC", "hrmax_bpm": 200, "hr_zone_source": "AUTOMATIC_HRMAX"}).json()
    assert result["hr_zone_bounds_bpm"] == list(BOUNDS)
    assert result["hr_zone_source"] == "AUTOMATIC_HRMAX"


def test_explicit_manual_edit_replaces_automatic_provenance(settings_client):
    client, items = settings_client
    items["ath-test"] = AthleteModelSettings(BOUNDS, "UTC", 200, "AUTOMATIC_HRMAX", PERCENTAGES)
    changed = (90, 142, 159, 180, 187, 200)
    result = client.put(PATH, json={"timezone": "UTC", "hrmax_bpm": 200, "hr_zone_bounds_bpm": changed}).json()
    assert result["hr_zone_bounds_bpm"] == [90, *changed[1:5], 200]
    assert result["hr_zone_source"] == "MANUAL"
    assert result["hr_zone_percentages"] is None


@pytest.mark.parametrize("maximum,edges,lower,upper", [
    (205, (144, 164, 180, 192), (140, 161, 178, 190), (148, 167, 182, 194)),
    (180, (137, 148, 160, 170), (134, 146, 158, 168), (140, 150, 162, 172)),
])
def test_existing_profile_allows_both_endpoints_without_accumulating_edits(
        settings_client, maximum, edges, lower, upper):
    client, items = settings_client
    floor = int(0.45 * maximum + 0.5)
    items["ath-test"] = AthleteModelSettings((floor, *edges, maximum), "UTC", maximum)

    def save(inside):
        return client.put(PATH, json={"timezone": "UTC", "hrmax_bpm": maximum,
                                      "hr_zone_bounds_bpm": (floor, *inside, maximum)})

    assert client.get(PATH).json()["hr_zone_edit_reference_bpm"] == list(edges)
    for allowed in (lower, upper):
        assert save(allowed).status_code == 200
        assert client.get(PATH).json()["hr_zone_bounds_bpm"][1:5] == list(allowed)
        assert items["ath-test"].model_preferences()["manual_zone_reference_bpm"] == list(edges)
    for i in range(4):
        for outside in (lower[i] - 1, upper[i] + 1):
            attempt = list(edges)
            attempt[i] = outside
            assert save(attempt).status_code == 422
    assert client.get(PATH).json()["hr_zone_bounds_bpm"][1:5] == list(upper)


def test_first_manual_entry_uses_model_and_reset_returns_to_model(settings_client):
    client, items = settings_client
    body = {"timezone": "UTC", "age_years": 40, "hr_zone_source": "MANUAL"}
    assert client.put(PATH, json={**body, "hr_zone_bounds_bpm": [81, 110, 125, 146, 162, 180]}).status_code == 422
    assert not items
    adjusted = [81, 132, 141, 161, 168, 180]
    result = client.put(PATH, json={**body, "hr_zone_bounds_bpm": adjusted})
    assert result.status_code == 200
    assert result.json()["hr_zone_edit_reference_bpm"] == [130, 142, 160, 169]
    restored = client.put(PATH, json={**body, "hr_zone_source": "AUTOMATIC_HRMAX"})
    assert restored.json()["hr_zone_bounds_bpm"] == [81, 130, 142, 160, 169, 180]
    assert items["ath-test"].manual_zone_reference_bpm is None


@pytest.mark.parametrize("hrmax", [None, 0, 241])
def test_automatic_mode_requires_known_valid_hrmax(settings_client, monkeypatch, hrmax):
    client, items = settings_client
    monkeypatch.setenv("ONFLOWS_HRMAX_ZONE_PERCENTAGES", ",".join(map(str, PERCENTAGES)))
    assert client.put(PATH, json={"timezone": "UTC", "hrmax_bpm": hrmax}).status_code == 422
    assert not items


def test_rounding_and_unusable_rounded_scheme():
    assert bounds_from_hrmax(195, PERCENTAGES) == (88, 140, 154, 174, 183, 195)
    with pytest.raises(ValueError, match="increasing boundaries"):
        bounds_from_hrmax(200, (97.5, 97.6, 97.7, 97.8, 97.9, 100))


def test_repository_roundtrips_provenance_and_rejects_inconsistent_estimates():
    saved = {}

    def transport(request):
        import json
        if request.method == "POST":
            saved.update(json.loads(request.content))
            return httpx.Response(204)
        return httpx.Response(200, json=[saved])

    repository = SupabasePilotRepository(
        supabase_url="https://project.supabase.co", secret_key="sb_secret_test",
        encryption_key=base64.urlsafe_b64encode(bytes(range(32))).decode(),
        client=httpx.Client(transport=httpx.MockTransport(transport)),
    )
    settings = AthleteModelSettings(BOUNDS, "Europe/Sofia", 200, "AUTOMATIC_HRMAX", PERCENTAGES)
    repository.save_athlete_settings("ath-test", settings)
    assert saved["hr_zone_source"] == "AUTOMATIC_HRMAX"
    assert saved["hr_zone_percentages"] == list(PERCENTAGES)
    assert repository.athlete_settings("ath-test") == settings
    saved["hr_zone_bounds"][0] = 99
    with pytest.raises(PersistentStoreFailure, match="invalid"):
        repository.athlete_settings("ath-test")


def test_edit_reference_survives_repository_serialization():
    import json
    from dataclasses import replace
    saved = {}

    def transport(request):
        if request.method == "POST":
            saved.update(json.loads(request.content))
            return httpx.Response(204)
        return httpx.Response(200, json=[saved])

    repo = SupabasePilotRepository(supabase_url="https://project.supabase.co", secret_key="test-key",
        encryption_key=base64.urlsafe_b64encode(bytes(range(32))).decode(),
        client=httpx.Client(transport=httpx.MockTransport(transport)))
    original = AthleteModelSettings((92, 144, 164, 180, 192, 205), "UTC", 205)
    adjusted = replace(original, zone_bounds_bpm=(92, 148, 164, 182, 192, 205),
                       manual_zone_reference_bpm=original.zone_edit_reference)
    repo.save_athlete_settings("ath-test", adjusted)
    assert repo.athlete_settings("ath-test") == adjusted


def test_age_only_uses_tanaka_and_indicator_change_preserves_individual_maximum(settings_client):
    client, items = settings_client
    response=client.put(PATH,json={"timezone":"UTC","age_years":40,"leading_indicator":"SPEED"})
    assert response.status_code == 200
    assert response.json()["hrmax_bpm"] == 180
    assert response.json()["hrmax_source"] == "TANAKA"
    assert response.json()["leading_indicator"] == "SPEED"
    assert client.put(PATH,json={"timezone":"UTC","hrmax_bpm":195}).json()["hrmax_source"] == "MANUAL"
    changed=client.put(PATH,json={"timezone":"UTC","age_years":50,"leading_indicator":"HEART_RATE"}).json()
    assert changed["hrmax_bpm"] == 195
    assert changed["hrmax_source"] == "MANUAL"
    assert changed["leading_indicator"] == "HEART_RATE"
