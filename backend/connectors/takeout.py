"""Google Takeout ZIP -> daily health metrics (primary metric import path).

Reads two kinds of member:
- CSV files with a date column (Fit's "Daily activity metrics.csv")
- Google Fit "Data Points" JSON files, which hold raw samples

Everything is reduced to one value per metric and day. Point ids depend only on
metric and day, so importing a newer export updates earlier days in place.
"""

from __future__ import annotations

import csv
import io
import json
import time
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, BinaryIO

from backend.health.schema import DataQuality, DataSource, Provenance
from backend.health.store import HealthMetricsStore, _day_to_epoch, stable_point_id

# CSV column -> (metric, multiplier to the stored unit)
_COLUMN_MAP = {
    "heart rate (bpm)": ("resting_hr", 1),
    "heart rate": ("resting_hr", 1),
    "resting heart rate": ("resting_hr", 1),
    "resting heart rate (bpm)": ("resting_hr", 1),
    "average heart rate (bpm)": ("heart_rate", 1),
    "step count": ("steps", 1),
    "steps": ("steps", 1),
    "distance (m)": ("distance", 0.001),
    "distance (km)": ("distance", 1),
    "calories (kcal)": ("calories", 1),
    "calories": ("calories", 1),
    "active minutes": ("active_minutes", 1),
    "move minutes": ("active_minutes", 1),
    "move minutes count": ("active_minutes", 1),
    "average weight (kg)": ("weight_kg", 1),
    "weight (kg)": ("weight_kg", 1),
    "body fat percentage": ("body_fat_pct", 1),
    "average body fat percentage (%)": ("body_fat_pct", 1),
    "average oxygen saturation (%)": ("spo2", 1),
    "oxygen saturation (%)": ("spo2", 1),
    "heart rate variability (ms)": ("hrv", 1),
    "respiratory rate": ("breathing_rate", 1),
    "stress score": ("stress", 1),
    "sleep minutes": ("sleep_minutes", 1),
    "minutes asleep": ("sleep_minutes", 1),
}
_EXTREMES = {"max heart rate (bpm)": "max", "min heart rate (bpm)": "min"}

# Part of the JSON file name -> metric. First match wins, so order matters.
_JSON_NAMES = [
    ("heart_rate_variability", "hrv"),
    ("hrv", "hrv"),
    ("heart_rate_resting", "resting_hr"),
    ("resting_heart_rate", "resting_hr"),
    ("heart_rate", "heart_rate"),
    ("step_count", "steps"),
    ("distance", "distance"),
    ("active_minutes", "active_minutes"),
    ("calories", "calories"),
    ("sleep_segment", "sleep_minutes"),
    ("oxygen_saturation", "spo2"),
    ("body_fat", "body_fat_pct"),
    ("weight", "weight_kg"),
    ("respiratory_rate", "breathing_rate"),
    ("stress", "stress"),
    ("activity_segment", "activity_minutes"),
]
_SUMMED = {"steps", "distance", "active_minutes", "calories", "sleep_minutes", "activity_minutes"}
_TIMED = {"sleep_minutes", "activity_minutes"}  # value is how long the segment lasted
_NOT_ASLEEP = {1, 3}  # Google Fit sleep segment types: awake, out of bed
_NOT_ACTIVE = {0, 3, 4, 5, 72, 109, 110, 111, 112}  # in vehicle, still, unknown, tilting, sleep

_UNITS = {
    "steps": "steps",
    "distance": "km",
    "calories": "kcal",
    "heart_rate": "bpm",
    "resting_hr": "bpm",
    "hrv": "ms",
    "spo2": "%",
    "body_fat_pct": "%",
    "weight_kg": "kg",
    "sleep_hours": "h",
    "breathing_rate": "breaths/min",
}


def _json_metric_for_name(filename: str) -> str | None:
    name = Path(filename).name.lower().replace(".", "_").replace(" ", "_")
    if "bmr" in name:  # resting burn is not calories spent
        return None
    return next((metric for key, metric in _JSON_NAMES if key in name), None)


def _number(point: dict[str, Any]) -> float:
    value = point["fitValue"][0]["value"]
    return float(value["fpVal"] if "fpVal" in value else value["intVal"])


def _read_json(name: str, raw: bytes, metric: str) -> dict[str, dict[str, Any]]:
    """One file's samples as {day: {value, meta}}."""
    try:
        data = json.loads(raw.decode("utf-8", errors="replace"))
    except json.JSONDecodeError:
        return {}
    points = (data.get("Data Points") or data.get("dataPoints")) if isinstance(data, dict) else None
    if not isinstance(points, list):
        return {}
    samples: dict[str, list[float]] = {}
    for point in points:
        try:
            start = int(point["startTimeNanos"]) / 1e9
            when = start
            if metric in _TIMED:
                skip = _NOT_ASLEEP if metric == "sleep_minutes" else _NOT_ACTIVE
                if point.get("fitValue") and int(_number(point)) in skip:
                    continue
                when = int(point["endTimeNanos"]) / 1e9  # a night counts for the day it ended
                value = (when - start) / 60
            else:
                value = _number(point)
        except (KeyError, TypeError, ValueError, IndexError):
            continue
        if metric == "distance":
            value /= 1000
        day = datetime.fromtimestamp(when, tz=timezone.utc).date().isoformat()
        samples.setdefault(day, []).append(value)
    out: dict[str, dict[str, Any]] = {}
    for day, values in samples.items():
        total = sum(values)
        if metric in _SUMMED:
            out[day] = {"value": round(total, 3), "meta": {}}
        else:
            meta = {"min": min(values), "max": max(values), "samples": len(values)}
            out[day] = {"value": round(total / len(values), 2), "meta": meta}
    return out


def _read_csv(text: str) -> list[tuple[str, str, float, dict[str, Any]]]:
    rows = []
    for row in csv.DictReader(io.StringIO(text)):
        cells = {k.strip().lower(): v.strip() for k, v in row.items() if k and isinstance(v, str)}
        day = cells.get("date") or cells.get("start date")
        if not day:
            continue  # intraday files repeat what the daily file already totals
        try:
            day = datetime.fromisoformat(day).date().isoformat()
        except ValueError:
            continue

        def number(column: str) -> float | None:
            try:
                return float(cells[column].replace(",", ""))
            except (KeyError, ValueError):
                return None

        extremes = {k: number(c) for c, k in _EXTREMES.items() if number(c) is not None}
        for column, (metric, scale) in _COLUMN_MAP.items():
            value = number(column)
            if value is not None:
                meta = {"column": column, **(extremes if metric == "heart_rate" else {})}
                rows.append((metric, day, round(value * scale, 3), meta))
    return rows


def parse_takeout(zip_path: Path | str | BinaryIO) -> dict[str, Any]:
    """Everything the archive holds, as {(metric, day): point}."""
    points: dict[tuple[str, str], dict[str, Any]] = {}
    files = json_files = 0

    def add(metric: str, day: str, value: float, meta: dict, name: str, extractor: str) -> None:
        old = points.get((metric, day))
        if old and old["extractor"] == "takeout_zip" and extractor == "takeout_json":
            return  # Google's own daily total beats our sum of raw samples
        if old and old["extractor"] == extractor and metric in _SUMMED and old["value"] >= value:
            return  # several files repeat the same steps; adding them would double count
        points[(metric, day)] = {
            "metric": metric,
            "day": day,
            "value": value,
            "meta": {"takeout_file": name, **meta},
            "extractor": extractor,
        }

    with zipfile.ZipFile(zip_path) as zf:
        for name in sorted(zf.namelist(), key=lambda n: not n.lower().endswith(".csv")):
            lower = name.lower()
            if lower.endswith(".csv"):
                rows = _read_csv(zf.read(name).decode("utf-8-sig", errors="replace"))
                files += bool(rows)
                for metric, day, value, meta in rows:
                    add(metric, day, value, meta, name, "takeout_zip")
            elif lower.endswith(".json") and (metric := _json_metric_for_name(name)):
                days = _read_json(name, zf.read(name), metric)
                files += bool(days)
                json_files += bool(days)
                for day, found in days.items():
                    add(metric, day, found["value"], found["meta"], name, "takeout_json")

    for (metric, day), point in list(points.items()):
        if metric == "sleep_minutes":
            hours = round(point["value"] / 60, 2)
            points[("sleep_hours", day)] = {**point, "metric": "sleep_hours", "value": hours}
    return {"points": points, "files": files, "json_files": json_files}


def ingest_takeout_zip(
    store: HealthMetricsStore,
    zip_path: Path | str | BinaryIO,
    *,
    notes: str = "Google Health / Takeout primary import",
    dry_run: bool = False,
) -> dict:
    """Import a Takeout ZIP, or with ``dry_run=True`` only report what it holds."""
    parsed = parse_takeout(zip_path)
    points = sorted(parsed["points"].values(), key=lambda p: (p["day"], p["metric"]))
    if not dry_run:
        now = time.time()
        if points:
            store.delete_by_extractor("takeout_fixture")
        for p in points:
            observed = min(_day_to_epoch(p["day"]), now)
            store.upsert_point(
                metric=p["metric"],
                value=p["value"],
                unit=_UNITS.get(p["metric"]),
                day=p["day"],
                observed_at=observed,
                provenance=Provenance(
                    source=DataSource.TAKEOUT,
                    recorded_at=now,
                    observed_at=observed,
                    quality=DataQuality.LOW,
                    extractor=p["extractor"],
                    notes=notes,
                ),
                meta=p["meta"],
                point_id=stable_point_id("takeout", p["metric"], p["day"]),
            )
    sample = [
        {
            "file": p["meta"]["takeout_file"],
            "metric": p["metric"],
            "value": p["value"],
            "day": p["day"],
            "mode": "json" if p["extractor"] == "takeout_json" else "csv",
        }
        for p in points[-8:]
    ]
    return {
        "written": 0 if dry_run else len(points),
        "would_write": len(points),
        "metrics": sorted({p["metric"] for p in points}),
        "files_parsed": parsed["files"],
        "json_files": parsed["json_files"],
        "mode": "takeout_zip_preview" if dry_run else "takeout_zip",
        "dry_run": dry_run,
        "quality": DataQuality.LOW.value,
        "provenance": {
            "source": DataSource.TAKEOUT.value,
            "extractor": "takeout_zip",
            "primary_metric_path": True,
            "quality": DataQuality.LOW.value,
            "notes": notes,
        },
        "sample": sample if dry_run else [],
    }


def ingest_takeout_bytes(
    store: HealthMetricsStore, data: bytes, *, dry_run: bool = False
) -> dict:
    return ingest_takeout_zip(store, io.BytesIO(data), dry_run=dry_run)
