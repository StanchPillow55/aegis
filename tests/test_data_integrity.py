"""Imports keep the user's data correct: no sample data mixed in, no duplicates."""

import io
import json
import zipfile
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from backend import main as main_mod
from backend.backup import build_backup_zip, restore_backup_zip
from backend.connectors.takeout import ingest_takeout_bytes
from backend.health.schema import DataSource, Provenance
from backend.health.store import FitindexManualIn, HealthMetricsStore, ManualMetricIn
from backend.sync import SourceId, SourceRegistry
from backend.tools import HealthQueryTools
from backend.tools.dates import parse_date_range


def _zip(files):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for name, content in files.items():
            zf.writestr(name, content if isinstance(content, str) else json.dumps(content))
    return buf.getvalue()


DAILY = "Takeout/Fit/Daily activity metrics/Daily activity metrics.csv"


def _nanos(text):
    return str(int(datetime.fromisoformat(text).replace(tzinfo=timezone.utc).timestamp()) * 10**9)


def _sample(start, end, value):
    return {"startTimeNanos": _nanos(start), "endTimeNanos": _nanos(end),
            "fitValue": [{"value": value}]}


@pytest.fixture
def store(tmp_path):
    return HealthMetricsStore(tmp_path / "metrics.sqlite3")


@pytest.fixture
def app_stores(monkeypatch, tmp_path):
    from backend.config import get_settings

    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    get_settings.cache_clear()
    monkeypatch.setattr(main_mod, "_metrics", HealthMetricsStore())
    monkeypatch.setattr(main_mod, "_sync", SourceRegistry(tmp_path / "sync.sqlite3"))
    yield main_mod
    monkeypatch.undo()
    get_settings.cache_clear()


def test_takeout_upload_adds_no_sample_data(app_stores):
    client = TestClient(app_stores.app)
    client.post("/api/sources/takeout/enable", json={"enabled": True})
    client.post("/api/sync", json={"source_id": "takeout"})
    assert app_stores._metrics.latest("resting_hr").value == 60  # sample

    upload = {"file": ("t.zip", _zip({DAILY: "Date,Step count\n2026-09-01,4321\n"}))}
    assert client.post("/api/takeout/zip", files=upload).json()["written"] == 1
    client.post("/api/sync", json={})
    client.post("/api/sync", json={"source_id": "takeout"})
    assert app_stores._metrics.latest("steps").value == 4321
    assert app_stores._metrics.latest("resting_hr") is None
    takeout = app_stores._sync._load("takeout")
    assert takeout.last_success_at and takeout.record_count == 1


def test_bad_zip_is_a_clear_error(app_stores):
    res = TestClient(app_stores.app).post(
        "/api/takeout/zip", files={"file": ("t.zip", b"not a zip")}
    )
    assert res.status_code == 400


def test_routine_sync_stops_loading_samples_once_there_is_real_data(app_stores):
    first = {r.source_id for r in app_stores._sync.sync_all()}
    assert SourceId.FIXTURE in first
    app_stores._metrics.add_manual(ManualMetricIn(metric="steps", value=10))
    assert SourceId.FIXTURE not in {r.source_id for r in app_stores._sync.sync_all()}


def test_takeout_csv_units_and_extremes(store):
    header = ("Date,Move Minutes count,Calories (kcal),Distance (m),Average heart rate (bpm),"
              "Max heart rate (bpm),Min heart rate (bpm),Average weight (kg),Step count")
    row = "2026-09-01,42,2100.5,5400,71.5,165,50,78.4,\"8,123\""
    ingest_takeout_bytes(store, _zip({DAILY: f"{header}\n{row}\n"}))
    got = {m: store.latest(m).value for m in store.list_metrics()}
    assert got == {"active_minutes": 42, "calories": 2100.5, "distance": 5.4,
                   "heart_rate": 71.5, "weight_kg": 78.4, "steps": 8123}
    assert store.latest("heart_rate").meta["max"] == 165


def test_takeout_json_samples_become_daily_values(store):
    base = "Takeout/Fit/All Data/"
    steps = {"Data Points": [
        _sample("2026-09-01T09:00", "2026-09-01T09:10", {"intVal": 700}),
        _sample("2026-09-01T18:00", "2026-09-01T18:10", {"intVal": 800}),
        _sample("2026-09-02T09:00", "2026-09-02T09:10", {"intVal": 100}),
    ]}
    heart = {"Data Points": [
        _sample("2026-09-01T09:00", "2026-09-01T09:00", {"fpVal": 60.0}),
        _sample("2026-09-01T10:00", "2026-09-01T10:00", {"fpVal": 160.0}),
    ]}
    sleep = {"Data Points": [
        _sample("2026-08-31T23:00", "2026-09-01T02:00", {"intVal": 4}),
        _sample("2026-09-01T02:00", "2026-09-01T02:30", {"intVal": 1}),  # awake
        _sample("2026-09-01T02:30", "2026-09-01T06:30", {"intVal": 5}),
    ]}
    data = _zip({
        base + "derived_com.google.step_count.delta_a.json": steps,
        base + "derived_com.google.step_count.delta_b.json": steps,  # same steps, second file
        base + "derived_com.google.heart_rate.bpm_x.json": heart,
        base + "derived_com.google.sleep.segment_x.json": {"Data Points": []},
        base + "raw_com.google.sleep_segment.json": sleep,
        base + "derived_com.google.calories.bmr_x.json": steps,  # resting burn is ignored
    })
    ingest_takeout_bytes(store, data)
    assert [(p.day, p.value) for p in store.series("steps")] == [
        ("2026-09-01", 1500), ("2026-09-02", 100)]
    assert store.latest("heart_rate").value == 110
    assert store.latest("heart_rate").meta["max"] == 160
    assert store.latest("sleep_hours").value == 7
    assert store.latest("sleep_hours").day == "2026-09-01"
    assert store.latest("calories") is None

    before = store.count()
    ingest_takeout_bytes(store, data)
    assert store.count() == before


def test_daily_csv_total_beats_summed_samples(store):
    steps = {"Data Points": [_sample("2026-09-01T09:00", "2026-09-01T09:10", {"intVal": 9999})]}
    ingest_takeout_bytes(store, _zip({
        "a/derived_com.google.step_count.delta.json": steps,
        DAILY: "Date,Step count\n2026-09-01,1500\n",
    }))
    assert store.latest("steps").value == 1500


def _add_days(store, metric, values, *, end=None, source=DataSource.TAKEOUT, meta=None):
    end = end or datetime.now().date()
    for i, value in enumerate(reversed(values)):
        day = end - timedelta(days=i)
        at = datetime(day.year, day.month, day.day, 12).timestamp()
        store.upsert_point(
            metric=metric, value=value, day=day.isoformat(), observed_at=at, meta=meta,
            provenance=Provenance(source=source, recorded_at=at, observed_at=at, extractor="test"),
        )


def test_series_returns_the_newest_points_in_order(store):
    _add_days(store, "steps", list(range(1, 51)))
    assert [p.value for p in store.series("steps", limit=3)] == [48, 49, 50]


def test_period_comparison_uses_the_dates_asked_for(store):
    _add_days(store, "resting_hr", [60] * 7 + [54] * 7)
    today = datetime.now().date()
    out = HealthQueryTools(metrics=store).compare_to_previous(
        "resting_hr", (today - timedelta(days=6)).isoformat(), today.isoformat())
    assert (out["period"]["count"], out["previous"]["count"]) == (7, 7)
    assert out["avg_change"] == -6


@pytest.mark.parametrize("text,days", [
    ("How was my sleep over the last two weeks?", 14),
    ("steps in the past 10 days", 10),
    ("last month", 30),
    ("yesterday", 1),
])
def test_periods_inside_a_sentence(text, days):
    out = parse_date_range(text)
    span = datetime.fromisoformat(out["end"]) - datetime.fromisoformat(out["start"])
    assert out["ok"] and span.days + 1 == days


def test_fitindex_export_keeps_every_row_until_confirmed(store):
    draft = store.ingest_fitindex_csv(
        "Time,Weight(lb),Body Fat(%)\n09/01/2026,176.4,19.0\n09/08/2026,174.2,18.6\n09/03/2026,--,--\n")
    assert draft.proposed["day"] == "2026-09-08" and draft.proposed["weight_kg"] == 79.02
    assert len(draft.proposed["earlier_rows"]) == 1
    assert store.count() == 0
    store.fitindex_confirm(draft.draft_id, FitindexManualIn(confirmed=True, weight_kg=79.5))
    assert [(p.day, p.value) for p in store.series("weight_kg")] == [
        ("2026-09-01", 80.01), ("2026-09-08", 79.5)]


@pytest.mark.parametrize("csv", ["", "foo,bar\n1,2\n", "date,weight_kg\nsoon,80\n",
                                 "date,weight_kg\n2026-09-01,heavy\n"])
def test_fitindex_bad_csv_is_rejected(store, csv):
    with pytest.raises(ValueError):
        store.ingest_fitindex_csv(csv)


def test_backup_leaves_google_tokens_out(tmp_path):
    (tmp_path / "aegis_metrics.sqlite3").write_bytes(b"SQLite format 3\0rest")
    (tmp_path / "aegis_oauth.sqlite3").write_bytes(b"SQLite format 3\0tokens")
    (tmp_path / "aegis_token.key").write_text("key")
    (tmp_path / "geo_consent.json").write_text("{}")
    data, _ = build_backup_zip(tmp_path)
    names = {n.rsplit("/", 1)[-1] for n in zipfile.ZipFile(io.BytesIO(data)).namelist()}
    assert {"aegis_metrics.sqlite3", "geo_consent.json"} <= names
    assert not names & {"aegis_oauth.sqlite3", "aegis_token.key"}


def test_restore_changes_nothing_when_a_member_is_not_a_database(tmp_path):
    target = tmp_path / "aegis_metrics.sqlite3"
    target.write_bytes(b"SQLite format 3\0mine")
    bad = _zip({"aegis_goals.sqlite3": "nope", "geo_consent.json": "{}"})
    with pytest.raises(ValueError):
        restore_backup_zip(tmp_path, bad)
    with pytest.raises(ValueError):
        restore_backup_zip(tmp_path, b"not a zip")
    with pytest.raises(ValueError):
        restore_backup_zip(tmp_path, _zip({"other.json": "{}", "aegis_oauth.sqlite3": "x"}))
    assert target.read_bytes() == b"SQLite format 3\0mine"
    assert not (tmp_path / "geo_consent.json").exists()
