"""Google sign-in, refresh, revoke, Health and Calendar pulls against a mocked Google."""

import json
import stat
from datetime import date
from urllib import error
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi.testclient import TestClient

from backend import main as main_mod
from backend.config import get_settings
from backend.connectors import google_health, google_oauth, token_store
from backend.health.store import HealthMetricsStore
from backend.sync import SourceId, SourceRegistry

CAL, HEALTH = google_oauth.SOURCE_CALENDAR, google_oauth.SOURCE_HEALTH


@pytest.fixture
def google(monkeypatch, tmp_path):
    """Credentials set, an empty data dir, and every HTTP call recorded."""
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.setenv("GOOGLE_CLIENT_ID", "test-client-id")
    monkeypatch.setenv("GOOGLE_CLIENT_SECRET", "test-client-secret")
    get_settings.cache_clear()
    calls = []

    class Google:
        replies = {}

        def __call__(self, method, url, *, data=None, headers=None):
            calls.append((method, url, data, headers or {}))
            reply = self.replies.get(url.split("?")[0], {})
            if isinstance(reply, Exception):
                raise reply
            return reply

    fake = Google()
    fake.calls = calls
    fake.data_dir = tmp_path
    monkeypatch.setattr(google_oauth, "_http_json", fake)
    yield fake
    monkeypatch.undo()
    get_settings.cache_clear()


def _http_error(code):
    return error.HTTPError("https://example.test", code, "refused", {}, None)


def test_sign_in_uses_a_single_use_state(google):
    google.replies[google_oauth.GOOGLE_TOKEN_URL] = {
        "access_token": "a1", "refresh_token": "r1", "expires_in": 3600,
    }
    client = TestClient(main_mod.app)
    url = client.get("/api/google/calendar/auth").json()["auth_url"]
    state = parse_qs(urlsplit(url).query)["state"][0]

    path = "/api/google/calendar/callback"
    assert client.get(path, params={"code": "c", "state": "forged"}).status_code == 400
    assert not google.calls  # a bad state never reaches Google
    wrong = client.get("/api/google/health/callback", params={"code": "c", "state": state})
    assert wrong.status_code == 400

    done = client.get(path, params={"code": "c", "state": state}, follow_redirects=False)
    assert done.status_code == 303
    assert token_store.get_token(CAL)["access_token"] == "a1"
    again = client.get(path, params={"code": "c", "state": state})
    assert again.status_code == 400


def test_sign_in_refused_by_the_user(google):
    res = TestClient(main_mod.app).get(
        "/api/google/health/callback", params={"error": "access_denied"}
    )
    assert res.status_code == 400
    assert "access_denied" in res.json()["detail"]


def test_expired_state_is_rejected(google, monkeypatch):
    state = token_store.new_state(CAL)
    monkeypatch.setattr(token_store, "STATE_TTL_S", -1)
    assert token_store.consume_state(CAL, state) is False


def test_expired_token_is_refreshed_and_keeps_its_refresh_token(google):
    token_store.store_token(CAL, "old", "r1", -10)
    google.replies[google_oauth.GOOGLE_TOKEN_URL] = {"access_token": "new", "expires_in": 3600}
    assert google_oauth.access_token(CAL) == "new"
    assert token_store.get_token(CAL)["refresh_token"] == "r1"
    assert len(google.calls) == 1
    google_oauth.access_token(CAL)
    assert len(google.calls) == 1  # still valid, no second refresh


def test_withdrawn_access_clears_the_token(google):
    token_store.store_token(CAL, "old", "r1", -10)
    google.replies[google_oauth.GOOGLE_TOKEN_URL] = _http_error(400)
    assert google_oauth.access_token(CAL) is None
    assert token_store.get_token(CAL) is None


def test_revoke_tells_google_and_always_forgets_locally(google):
    token_store.store_token(CAL, "a", "r", 3600)
    assert google_oauth.revoke(CAL)["revoked_at_google"] is True
    assert google.calls[-1][1] == google_oauth.GOOGLE_REVOKE_URL

    token_store.store_token(CAL, "a", "r", 3600)
    google.replies[google_oauth.GOOGLE_REVOKE_URL] = error.URLError("offline")
    out = google_oauth.revoke(CAL)
    assert out["revoked_at_google"] is False
    assert "myaccount.google.com" in out["detail"]
    assert token_store.get_token(CAL) is None


def test_tokens_are_encrypted_with_a_private_random_key(google, monkeypatch):
    monkeypatch.delenv("AEGIS_TOKEN_KEY", raising=False)
    token_store.store_token(CAL, "visible-access", "visible-refresh", 3600)
    raw = (google.data_dir / "aegis_oauth.sqlite3").read_bytes()
    assert b"visible-access" not in raw and b"visible-refresh" not in raw
    key = google.data_dir / "aegis_token.key"
    assert stat.S_IMODE(key.stat().st_mode) == 0o600


def _day(d):
    return {"year": int(d[:4]), "month": int(d[5:7]), "day": int(d[8:])}


D = "2026-09-10"
ROLLUP = {
    "steps": {"steps": {"countSum": "8123"}},
    "distance": {"distance": {"millimetersSum": "5400000"}},
    "active-minutes": {
        "activeMinutes": {
            "activeMinutesRollupByActivityLevel": [
                {"activeMinutesSum": "20"}, {"activeMinutesSum": "15"},
            ]
        }
    },
    "total-calories": {"totalCalories": {"kcalSum": 2200.5}},
    "heart-rate": {
        "heartRate": {"beatsPerMinuteAvg": 72, "beatsPerMinuteMin": 48, "beatsPerMinuteMax": 171}
    },
    "weight": {"weight": {"weightGramsAvg": 78200}},
    "body-fat": {"bodyFat": {"bodyFatPercentageAvg": 18.5}},
}
LISTS = {
    "daily-resting-heart-rate": {
        "dailyRestingHeartRate": {"date": _day(D), "beatsPerMinute": "54"}
    },
    "daily-heart-rate-variability": {
        "dailyHeartRateVariability": {
            "date": _day(D), "averageHeartRateVariabilityMilliseconds": 61.5,
        }
    },
    "daily-oxygen-saturation": {
        "dailyOxygenSaturation": {
            "date": _day(D), "averagePercentage": 96.0, "lowerBoundPercentage": 92.0,
        }
    },
    "daily-respiratory-rate": {
        "dailyRespiratoryRate": {"date": _day(D), "breathsPerMinute": 14.2}
    },
    "sleep": {
        "sleep": {
            "interval": {"civilEndTime": {"date": _day(D)}},
            "summary": {"minutesAsleep": "450"},
        }
    },
    "exercise": {
        "exercise": {
            "interval": {"civilStartTime": {"date": _day(D)}},
            "displayName": "Run",
            "activeDuration": "1800s",
        }
    },
}


def _fetch(method, url, body):
    data_type = url.split("/dataTypes/")[1].split("/")[0]
    if method == "POST":
        assert body["windowSizeDays"] == 1
        start = date(**body["range"]["start"]["date"])
        end = date(**body["range"]["end"]["date"])
        assert (end - start).days <= (14 if data_type in google_health._SHORT_RANGE else 90)
        if not start <= date.fromisoformat(D) < end:
            return {}
        return {
            "rollupDataPoints": [{"civilStartTime": {"date": _day(D)}, **ROLLUP[data_type]}]
        }
    assert "filter=" in url
    return {"dataPoints": [LISTS[data_type]]}


def test_health_pull_maps_every_type_once(tmp_path):
    store = HealthMetricsStore(tmp_path / "m.sqlite3")
    today = date(2026, 9, 12)
    out = google_health.pull(_fetch, store, today=today)
    assert out["errors"] == {}
    expected = {
        "steps": 8123, "distance": 5.4, "active_minutes": 35, "calories": 2200.5,
        "heart_rate": 72, "weight_kg": 78.2, "body_fat_pct": 18.5, "resting_hr": 54,
        "hrv": 61.5, "spo2": 96, "breathing_rate": 14.2, "sleep_minutes": 450,
        "sleep_hours": 7.5, "activity_minutes": 30,
    }
    for metric, value in expected.items():
        point = store.latest(metric)
        assert (point.value, point.day) == (value, D), metric
        assert point.provenance.source.value == "google_health"
    assert store.latest("heart_rate").meta["max"] == 171

    before = store.count()
    google_health.pull(_fetch, store, today=today)
    assert store.count() == before  # pulling again updates, never duplicates


def test_health_pull_reads_every_page(tmp_path):
    def paged(method, url, body):
        if "/sleep/" not in url:
            return {}
        if "pageToken=next" in url:
            return {"dataPoints": [LISTS["sleep"]]}
        return {"dataPoints": [LISTS["sleep"]], "nextPageToken": "next"}

    store = HealthMetricsStore(tmp_path / "m.sqlite3")
    google_health.pull(paged, store, today=date(2026, 9, 12))
    assert store.latest("sleep_minutes").value == 900


def test_one_failing_type_is_reported_and_the_rest_kept(tmp_path):
    def flaky(method, url, body):
        if "/steps/" in url:
            raise _http_error(403)
        return _fetch(method, url, body)

    store = HealthMetricsStore(tmp_path / "m.sqlite3")
    out = google_health.pull(flaky, store, today=date(2026, 9, 12))
    assert list(out["errors"]) == ["steps"] and not out["all_failed"]
    assert store.latest("steps") is None and store.latest("resting_hr").value == 54


def test_health_sync_goes_through_the_registry(google):
    registry = SourceRegistry(google.data_dir / "sync.sqlite3")
    registry.set_enabled(SourceId.GOOGLE_HEALTH, True)
    signed_out = registry.sync_one(SourceId.GOOGLE_HEALTH)
    assert not signed_out.success and signed_out.error.code == "needs_token"

    token_store.store_token(HEALTH, "a", "r", 3600)
    result = registry.sync_one(SourceId.GOOGLE_HEALTH)
    assert result.success
    assert google.calls[-1][3]["Authorization"] == "Bearer a"


def test_calendar_sync_replaces_samples_with_live_events(google):
    registry = SourceRegistry(google.data_dir / "sync.sqlite3")
    registry.set_enabled(SourceId.CALENDAR, True)
    token_store.store_token(CAL, "a", "r", 3600)
    events_url = "https://www.googleapis.com/calendar/v3/calendars/primary/events"
    google.replies[events_url] = {
        "items": [
            {
                "id": "e1", "summary": "Flight", "location": "SFO", "description": "Gate 4",
                "start": {"dateTime": "2026-09-20T08:00:00-07:00"},
                "end": {"dateTime": "2026-09-20T10:00:00-07:00"},
            },
            {"id": "e2", "summary": "Rest", "start": {"date": "2026-09-21"},
             "end": {"date": "2026-09-22"}},
        ]
    }
    assert registry.sync_one(SourceId.CALENDAR).record_count == 2
    store = HealthMetricsStore()
    events = [p.meta for p in store.series("calendar_event")]
    assert [e["name"] for e in events] == ["Flight", "Rest"]
    assert events[0]["location"] == "SFO" and events[0]["description"] == "Gate 4"

    google.replies[events_url] = {"items": []}  # everything cancelled
    registry.sync_one(SourceId.CALENDAR)
    assert store.series("calendar_event") == []
    assert all(method == "GET" for method, *_ in google.calls)  # read-only


def test_calendar_failure_is_not_a_success(google):
    registry = SourceRegistry(google.data_dir / "sync.sqlite3")
    registry.set_enabled(SourceId.CALENDAR, True)
    token_store.store_token(CAL, "a", "r", 3600)
    google.replies["https://www.googleapis.com/calendar/v3/calendars/primary/events"] = (
        _http_error(500)
    )
    result = registry.sync_one(SourceId.CALENDAR)
    assert not result.success
    assert "test-client-secret" not in json.dumps(result.model_dump(mode="json"))
