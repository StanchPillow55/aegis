"""Connector adapters: live Google when signed in, bundled fixtures otherwise."""

from __future__ import annotations

import time
from datetime import datetime
from typing import Any

from backend.connectors.status import (
    calendar_config_state,
    enrich_source_status,
    fitbit_config_state,
    takeout_config_state,
    weather_config_state,
)
from backend.connectors.takeout import ingest_takeout_bytes, ingest_takeout_zip
from backend.health.schema import DataQuality, DataSource, Provenance
from backend.health.store import HealthMetricsStore, _day_to_epoch, stable_point_id
from backend.sync.fixtures import load_fixture_bundle
from backend.sync.registry import SourceId, SourceRegistry, SyncError, SyncResult

__all__ = [
    "FITBIT_REQUIRED_METRICS",
    "calendar_config_state",
    "enrich_source_status",
    "expand_fitbit_fixture_metrics",
    "fitbit_config_state",
    "ingest_takeout_bytes",
    "ingest_takeout_zip",
    "register_connectors",
    "sync_calendar",
    "sync_calendar_fixture",
    "sync_fitbit_fixture",
    "sync_takeout_fixture",
    "takeout_config_state",
    "weather_config_state",
]


# Fitbit metric names required by PHC-FITBIT-01 (fixture coverage map)
FITBIT_REQUIRED_METRICS = [
    "heart_rate",
    "hrv",
    "resting_hr",
    "spo2",
    "sleep_hours",
    "sleep_minutes",
    "steps",
    "distance",
    "active_minutes",
    "calories",
    "weight_kg",
    "body_fat_pct",
    "stress",
    "breathing_rate",
    "activity_minutes",
]


def expand_fitbit_fixture_metrics(bundle: dict[str, Any]) -> dict[str, list[dict[str, Any]]]:
    """Ensure fixture bundle exposes the Fitbit-required metric set."""
    metrics = dict(bundle.get("metrics") or {})
    # aliases / derived
    if "resting_hr" in metrics and "heart_rate" not in metrics:
        metrics["heart_rate"] = metrics["resting_hr"]
    if "sleep_hours" in metrics and "sleep_minutes" not in metrics:
        metrics["sleep_minutes"] = [
            {"date": p["date"], "value": float(p["value"]) * 60} for p in metrics["sleep_hours"]
        ]
    if "steps" in metrics and "distance" not in metrics:
        metrics["distance"] = [
            {"date": p["date"], "value": round(float(p["value"]) * 0.0008, 3)} for p in metrics["steps"]
        ]
    if "active_minutes" not in metrics and bundle.get("activities"):
        metrics["active_minutes"] = [
            {"date": a["date"], "value": float(a.get("minutes") or 0)} for a in bundle["activities"]
        ]
    if "activity_minutes" not in metrics and "active_minutes" in metrics:
        metrics["activity_minutes"] = metrics["active_minutes"]
    return metrics


def sync_fitbit_fixture(registry: SourceRegistry, source_id: SourceId) -> SyncResult:
    """Fixture-mode Fitbit ingest (no OAuth)."""
    bundle = load_fixture_bundle()
    metrics = expand_fitbit_fixture_metrics(bundle)
    store = HealthMetricsStore()
    now = time.time()
    prov = Provenance(
        source=DataSource.FITBIT,
        recorded_at=now,
        observed_at=now,
        quality=DataQuality.MEDIUM,
        extractor="fitbit_fixture",
        notes="fixture-mode Fitbit adapter (OAuth not enabled)",
    )
    written = 0
    for metric, points in metrics.items():
        for p in points:
            day = p.get("date")
            observed = _day_to_epoch(day) if day else now
            store.upsert_point(
                metric=metric,
                value=float(p["value"]),
                day=day,
                observed_at=observed,
                provenance=prov.model_copy(update={"observed_at": observed}),
                point_id=stable_point_id("fitbit_fixture", metric, day or p["value"]),
            )
            written += 1
    status = registry._load(source_id.value)
    status.coverage = {
        "metrics": sorted(metrics.keys()),
        "mode": "fixture",
        **fitbit_config_state(),
    }
    return SyncResult(
        source_id=source_id,
        success=True,
        record_count=written,
        detail="Fitbit fixture sync complete (not live OAuth)",
        status=status,
    )


def _event_epoch(start: str | None, fallback: float) -> float:
    try:
        parsed = datetime.fromisoformat(str(start).replace("Z", "+00:00"))
    except ValueError:
        return fallback
    return parsed.timestamp()


def sync_calendar(registry: SourceRegistry, source_id: SourceId) -> SyncResult:
    """Live events once signed in; sample events until Google is configured."""
    from backend.connectors import google_oauth

    state = google_oauth.status(google_oauth.SOURCE_CALENDAR)["integration_state"]
    if state == "needs_credentials":
        return sync_calendar_fixture(registry, source_id)
    pull = google_oauth.calendar_events_live(max_results=100)
    status = registry._load(source_id.value)
    if not pull["ok"]:
        code = "sync_failed" if pull["mode"] == "error" else "needs_token"
        err = SyncError(code=code, message=pull["detail"], at=time.time())
        return SyncResult(
            source_id=source_id, success=False, detail=pull["detail"], error=err, status=status
        )
    store = HealthMetricsStore()
    # Upcoming events change and get cancelled, so the local copy is replaced.
    store.delete_by_extractor("calendar_fixture")
    store.delete_by_extractor("google_calendar")
    now = time.time()
    for i, ev in enumerate(pull["events"]):
        observed = _event_epoch(ev["start"], now)
        store.upsert_point(
            metric="calendar_event",
            value=float(i + 1),
            observed_at=observed,
            provenance=Provenance(
                source=DataSource.CALENDAR,
                recorded_at=now,
                observed_at=observed,
                quality=DataQuality.HIGH,
                extractor="google_calendar",
            ),
            meta=ev,
            point_id=stable_point_id("google_calendar", ev["id"] or i, ev["start"]),
        )
    status.coverage = {
        "fields": ["name", "location", "description", "start", "end"],
        "events": pull["count"],
        "mode": "live",
        "write_access": False,
    }
    return SyncResult(
        source_id=source_id,
        success=True,
        record_count=pull["count"],
        detail=pull["detail"],
        status=status,
    )


def sync_calendar_fixture(registry: SourceRegistry, source_id: SourceId) -> SyncResult:
    """Read-only calendar fixture events."""
    events = [
        {
            "name": "Gym — strength",
            "location": "Home gym",
            "description": "Squat focus",
            "start": "2026-09-07T17:00:00Z",
            "end": "2026-09-07T18:00:00Z",
        },
        {
            "name": "Team standup",
            "location": "Remote",
            "description": "",
            "start": "2026-09-07T14:00:00Z",
            "end": "2026-09-07T14:15:00Z",
        },
    ]
    store = HealthMetricsStore()
    now = time.time()
    prov = Provenance(
        source=DataSource.CALENDAR,
        recorded_at=now,
        observed_at=now,
        quality=DataQuality.MEDIUM,
        extractor="calendar_fixture",
        notes="read-only calendar fixture",
    )
    # Store as metric points with event metadata (countable coverage)
    for i, ev in enumerate(events):
        store.upsert_point(
            metric="calendar_event",
            value=float(i + 1),
            observed_at=now + i,
            provenance=prov,
            meta=ev,
            point_id=stable_point_id("calendar_fixture", i),
        )
    status = registry._load(source_id.value)
    status.coverage = {
        "fields": ["name", "location", "description", "start", "end"],
        "events": len(events),
        "mode": "fixture",
        "write_access": False,
        **calendar_config_state(),
    }
    return SyncResult(
        source_id=source_id,
        success=True,
        record_count=len(events),
        detail="Calendar fixture sync (read-only; not live OAuth)",
        status=status,
    )


def sync_takeout_fixture(registry: SourceRegistry, source_id: SourceId) -> SyncResult:
    """Sample points until a real Takeout ZIP is imported, then never again."""
    store = HealthMetricsStore()
    imported = store.count_by_extractor("takeout_zip") + store.count_by_extractor("takeout_json")
    if imported:
        return SyncResult(
            source_id=source_id,
            success=True,
            record_count=imported,
            detail="Takeout data is already imported. Upload a new ZIP to update it.",
        )
    now = time.time()
    observed = _day_to_epoch("2026-09-07")
    prov = Provenance(
        source=DataSource.TAKEOUT,
        recorded_at=now,
        observed_at=observed,
        quality=DataQuality.LOW,
        extractor="takeout_fixture",
        notes="future-compatible Takeout fallback fixture",
    )
    store.upsert_point(
        metric="steps", value=9000, day="2026-09-07", observed_at=observed, provenance=prov,
        point_id=stable_point_id("takeout_fixture", "steps"),
    )
    store.upsert_point(
        metric="resting_hr", value=60, day="2026-09-07", observed_at=observed, provenance=prov,
        point_id=stable_point_id("takeout_fixture", "resting_hr"),
    )
    status = registry._load(source_id.value)
    status.coverage = {
        "mode": "fixture_fallback",
        "formats": ["zip/csv"],
        **takeout_config_state(),
    }
    return SyncResult(
        source_id=source_id,
        success=True,
        record_count=2,
        detail="Takeout fixture fallback (not a live Google account)",
        status=status,
    )


def sync_google_health(registry: SourceRegistry, source_id: SourceId) -> SyncResult:
    """Pull recent days from the Google Health API; fails softly until signed in."""
    from backend.connectors import google_oauth

    pull = google_oauth.health_pull()
    status = registry._load(source_id.value)
    status.coverage = {
        **dict(status.coverage or {}),
        **{k: pull[k] for k in ("mode", "metrics", "errors", "from", "to") if k in pull},
    }
    err = None
    if not pull["ok"]:
        code = "sync_failed" if pull["mode"] == "error" else pull["mode"]
        err = SyncError(code=code, message=pull["detail"], at=time.time())
    return SyncResult(
        source_id=source_id,
        success=pull["ok"],
        record_count=pull["written"],
        detail=pull["detail"],
        error=err,
        status=status,
    )


def sync_weather(registry: SourceRegistry, source_id: SourceId) -> SyncResult:
    """Refresh the cached weather and store today's air quality and temperature."""
    from backend.environment import fetch_environment

    env = fetch_environment(refresh=True)
    status = registry._load(source_id.value)
    if env["mode"] != "live":
        # Switched off by AEGIS_WEATHER is a setting; anything else may recover.
        code = "sync_failed" if env.get("error") else "not_configured"
        err = SyncError(code=code, message=env["detail"], at=time.time())
        return SyncResult(
            source_id=source_id, success=False, detail=env["detail"], error=err, status=status
        )
    store = HealthMetricsStore()
    now = time.time()
    day = datetime.now().date().isoformat()
    written = 0
    for metric, value, unit in (
        ("us_aqi", env["aqi"]["us_aqi"], "US AQI"),
        ("outdoor_temp_c", env["weather"]["temp_c"], "C"),
    ):
        if value is None:
            continue
        store.upsert_point(
            metric=metric,
            value=float(value),
            unit=unit,
            day=day,
            observed_at=now,
            provenance=Provenance(
                source=DataSource.WEATHER,
                recorded_at=now,
                observed_at=now,
                quality=DataQuality.MEDIUM,
                extractor="open_meteo",
            ),
            point_id=stable_point_id("open_meteo", metric, day),
        )
        written += 1
    status.coverage = {"mode": "live", "metrics": ["us_aqi", "outdoor_temp_c"]}
    return SyncResult(
        source_id=source_id,
        success=True,
        record_count=written,
        detail=env["detail"],
        status=status,
    )


def register_connectors(registry: SourceRegistry) -> None:
    registry.register_handler(SourceId.FITBIT, sync_fitbit_fixture)
    registry.register_handler(SourceId.CALENDAR, sync_calendar)
    registry.register_handler(SourceId.TAKEOUT, sync_takeout_fixture)
    registry.register_handler(SourceId.GOOGLE_HEALTH, sync_google_health)
    registry.register_handler(SourceId.WEATHER, sync_weather)
