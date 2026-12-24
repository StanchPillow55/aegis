"""Google Health API v4 -> local metrics (read-only, one point per day).

Field names follow Google's published discovery document for
health.googleapis.com v4. Google Fit's REST API is not used: it has been closed
to new developers since May 2024. There is no stress data type in this API.
"""

from __future__ import annotations

import time
from datetime import date, timedelta
from typing import Any, Callable
from urllib import parse

from backend.health.schema import DataQuality, DataSource, Provenance
from backend.health.store import HealthMetricsStore, _day_to_epoch, stable_point_id

BASE_URL = "https://health.googleapis.com/v4/users/me/dataTypes"
EXTRACTOR = "google_health_api"

# (method, url, json body or None) -> decoded JSON
Fetch = Callable[[str, str, dict[str, Any] | None], dict[str, Any]]
Point = tuple[str, str, float, str, dict[str, Any]]  # metric, day, value, unit, meta

_ROLLUPS = {
    "steps": "steps",
    "distance": "distance",
    "active-minutes": "activeMinutes",
    "total-calories": "totalCalories",
    "heart-rate": "heartRate",
    "weight": "weight",
    "body-fat": "bodyFat",
}
# Google caps these at 14 days per request and the others at 90.
_SHORT_RANGE = {"heart-rate", "active-minutes", "total-calories"}

# data type -> (response field, value field, metric, unit)
_DAILY = {
    "daily-resting-heart-rate": (
        "dailyRestingHeartRate", "beatsPerMinute", "resting_hr", "bpm",
    ),
    "daily-heart-rate-variability": (
        "dailyHeartRateVariability", "averageHeartRateVariabilityMilliseconds", "hrv", "ms",
    ),
    "daily-oxygen-saturation": (
        "dailyOxygenSaturation", "averagePercentage", "spo2", "%",
    ),
    "daily-respiratory-rate": (
        "dailyRespiratoryRate", "breathsPerMinute", "breathing_rate", "breaths/min",
    ),
}


def _iso(d: dict[str, Any]) -> str:
    return date(int(d["year"]), int(d["month"]), int(d["day"])).isoformat()


def _civil(d: date) -> dict[str, Any]:
    return {"date": {"year": d.year, "month": d.month, "day": d.day}}


def _rollup_points(data_type: str, value: dict[str, Any], day: str) -> list[Point]:
    if data_type == "steps":
        return [("steps", day, float(value["countSum"]), "steps", {})]
    if data_type == "distance":
        return [("distance", day, round(float(value["millimetersSum"]) / 1e6, 3), "km", {})]
    if data_type == "active-minutes":
        levels = value["activeMinutesRollupByActivityLevel"]
        total = sum(float(x.get("activeMinutesSum") or 0) for x in levels)
        return [("active_minutes", day, total, "min", {})]
    if data_type == "total-calories":
        return [("calories", day, float(value["kcalSum"]), "kcal", {})]
    if data_type == "heart-rate":
        # Alerts compare against the day's extremes, not its average.
        meta = {
            key: float(value[field])
            for key, field in (("min", "beatsPerMinuteMin"), ("max", "beatsPerMinuteMax"))
            if value.get(field) is not None
        }
        return [("heart_rate", day, float(value["beatsPerMinuteAvg"]), "bpm", meta)]
    if data_type == "weight":
        return [("weight_kg", day, round(float(value["weightGramsAvg"]) / 1000, 2), "kg", {})]
    return [("body_fat_pct", day, float(value["bodyFatPercentageAvg"]), "%", {})]


def _pull_rollup(fetch: Fetch, data_type: str, start: date, end: date) -> list[Point]:
    field = _ROLLUPS[data_type]
    span = timedelta(days=14 if data_type in _SHORT_RANGE else 90)
    points: list[Point] = []
    while start < end:
        stop = min(start + span, end)
        body: dict[str, Any] = {
            "range": {"start": _civil(start), "end": _civil(stop)},
            "windowSizeDays": 1,
        }
        while True:
            page = fetch("POST", f"{BASE_URL}/{data_type}/dataPoints:dailyRollUp", body)
            for item in page.get("rollupDataPoints") or []:
                if item.get(field):
                    points += _rollup_points(
                        data_type, item[field], _iso(item["civilStartTime"]["date"])
                    )
            if not page.get("nextPageToken"):
                break
            body = {**body, "pageToken": page["nextPageToken"]}
        start = stop
    return points


def _list(fetch: Fetch, data_type: str, filter_field: str, start: date, end: date):
    params = {"filter": f'{filter_field} >= "{start}" AND {filter_field} < "{end}"'}
    while True:
        page = fetch("GET", f"{BASE_URL}/{data_type}/dataPoints?{parse.urlencode(params)}", None)
        yield from page.get("dataPoints") or []
        if not page.get("nextPageToken"):
            return
        params["pageToken"] = page["nextPageToken"]


def _pull_daily(fetch: Fetch, data_type: str, start: date, end: date) -> list[Point]:
    field, value_field, metric, unit = _DAILY[data_type]
    out: list[Point] = []
    for item in _list(fetch, data_type, f"{data_type.replace('-', '_')}.date", start, end):
        value = item.get(field) or {}
        if value.get(value_field) is None:
            continue
        meta = {}
        if value.get("lowerBoundPercentage") is not None:
            meta["min"] = float(value["lowerBoundPercentage"])
        out.append((metric, _iso(value["date"]), float(value[value_field]), unit, meta))
    return out


def _pull_sleep(fetch: Fetch, start: date, end: date) -> list[Point]:
    """Sleep belongs to the day it ended; naps are added to the night."""
    minutes: dict[str, float] = {}
    for item in _list(fetch, "sleep", "sleep.interval.civil_end_time", start, end):
        sleep = item.get("sleep") or {}
        asleep = (sleep.get("summary") or {}).get("minutesAsleep")
        if asleep is None:
            continue
        day = _iso(sleep["interval"]["civilEndTime"]["date"])
        minutes[day] = minutes.get(day, 0) + float(asleep)
    out: list[Point] = []
    for day, total in minutes.items():
        out.append(("sleep_minutes", day, total, "min", {}))
        out.append(("sleep_hours", day, round(total / 60, 2), "h", {}))
    return out


def _pull_exercise(fetch: Fetch, start: date, end: date) -> list[Point]:
    totals: dict[str, float] = {}
    names: dict[str, list[str]] = {}
    for item in _list(fetch, "exercise", "exercise.interval.civil_start_time", start, end):
        ex = item.get("exercise") or {}
        seconds = str(ex.get("activeDuration") or "").rstrip("s")
        if not seconds:
            continue
        day = _iso(ex["interval"]["civilStartTime"]["date"])
        totals[day] = totals.get(day, 0) + float(seconds) / 60
        names.setdefault(day, []).append(str(ex.get("displayName") or ex.get("exerciseType")))
    return [
        ("activity_minutes", day, round(total, 1), "min", {"activities": names[day]})
        for day, total in totals.items()
    ]


def pull(
    fetch: Fetch, store: HealthMetricsStore, *, days: int = 30, today: date | None = None
) -> dict[str, Any]:
    """Copy the last ``days`` days into the store. One failing type does not stop the rest."""
    end = (today or date.today()) + timedelta(days=1)
    start = end - timedelta(days=max(1, min(days, 365)))
    jobs: dict[str, Callable[[], list[Point]]] = {
        t: (lambda t=t: _pull_rollup(fetch, t, start, end)) for t in _ROLLUPS
    }
    jobs.update({t: (lambda t=t: _pull_daily(fetch, t, start, end)) for t in _DAILY})
    jobs["sleep"] = lambda: _pull_sleep(fetch, start, end)
    jobs["exercise"] = lambda: _pull_exercise(fetch, start, end)

    written = 0
    metrics: set[str] = set()
    errors: dict[str, str] = {}
    now = time.time()
    for data_type, job in jobs.items():
        try:
            points = job()
        except (OSError, KeyError, TypeError, ValueError) as exc:
            errors[data_type] = f"{type(exc).__name__}: {exc}"
            continue
        for metric, day, value, unit, meta in points:
            observed = min(_day_to_epoch(day), now)  # today's noon may be ahead of us
            store.upsert_point(
                metric=metric,
                value=value,
                unit=unit,
                day=day,
                observed_at=observed,
                provenance=Provenance(
                    source=DataSource.GOOGLE_HEALTH,
                    recorded_at=now,
                    observed_at=observed,
                    quality=DataQuality.HIGH,
                    extractor=EXTRACTOR,
                    notes=f"Google Health API {data_type}",
                ),
                meta=meta,
                point_id=stable_point_id(EXTRACTOR, metric, day),
            )
            written += 1
            metrics.add(metric)
    return {
        "written": written,
        "metrics": sorted(metrics),
        "errors": errors,
        "from": start.isoformat(),
        "to": (end - timedelta(days=1)).isoformat(),
        "all_failed": len(errors) == len(jobs),
    }
