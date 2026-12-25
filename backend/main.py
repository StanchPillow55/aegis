"""aegis FastAPI app — local-first open-source foundation."""

from __future__ import annotations

import zipfile
from pathlib import Path

from fastapi import FastAPI, File, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, ValidationError

from backend.alerts import AlertEngine, AlertRule
from backend.backup import build_backup_zip, restore_backup_zip
from backend.charts import build_comparison, build_metric_trend, validate_chart_spec
from backend.chat import ChatService, ChatStore, ChatTurnRequest, vision_status
from backend.config import get_settings
from backend.connectors import fitbit_oauth
from backend.connectors import google_oauth
from backend.connectors.calendar_signals import summarize_calendar_signals
from backend.connectors.fitindex_ocr import propose_from_image, propose_from_text_heuristic
from backend.connectors.status import enrich_source_status
from backend.connectors.takeout import ingest_takeout_bytes
from backend.drop import MAX_DROP_BYTES, DropError, list_drops, save_drop
from backend.environment import fetch_environment
from backend.geo import GeoConsentStore
from backend.goals import (
    GoalCreate,
    GoalDirection,
    GoalGraphStore,
    GoalStore,
    GoalType,
    GraphGoalCreate,
    GraphGoalStatus,
    GraphTaskCreate,
    SuggestionDecision,
    TaskStatus,
    analyze_journal_entry,
    persist_analysis_as_pending,
)
from backend.goals.progress import (
    build_progress_view,
    explain_progress,
    propose_task_from_chart,
)
from backend.health.evidence import build_evidence_bundle
from backend.health.schema import SAFETY_DISCLAIMER, DataQuality, DataSource
from backend.health.store import (
    FitindexManualIn,
    HealthMetricsStore,
    ManualMetricIn,
)
from backend.intake.schema import IntakeResult
from backend.goals.tools import GoalGraphTools, MUTATE_PREVIEW_TOOLS, READ_TOOLS
from backend.context.screen import parse_screen_context
from backend.intelligence.context import build_system_context, format_context_text
from backend.patterns.correlations import correlate_metrics, day_before_metric_performance
from backend.patterns.trends import trend_direction, weekly_metric_averages
from backend.providers.llm import LocalLLMProvider
from backend.providers.memory import LocalMemoryProvider
from backend.providers.speech import LocalSpeechProvider
from backend.providers.tracing import init_tracing, start_span
from backend.reasoner import compose_directive
from backend.security import guard, open_session
from backend.signals import build_context, signals_payload
from backend.sync import BackgroundSyncLoop, SourceRegistry, SyncConfig
from backend.tools import HealthQueryTools
from backend.tools.dates import parse_date_range

FRONTEND_DIR = Path(__file__).resolve().parents[1] / "frontend"

app = FastAPI(title="aegis", version="0.7.1")
app.middleware("http")(guard)

_tracer = init_tracing()
_llm = LocalLLMProvider()
_memory = LocalMemoryProvider()
_speech = LocalSpeechProvider()
_sync = SourceRegistry()
_background = BackgroundSyncLoop(_sync)
_metrics = HealthMetricsStore()
_alerts = AlertEngine(metrics=_metrics)
_goals = GoalStore(metrics=_metrics)
_goal_graph = GoalGraphStore()
_geo_consent = GeoConsentStore()
_chat_store = ChatStore()
_tools = HealthQueryTools(
    metrics=_metrics,
    alerts=_alerts,
    goals=_goals,
    sync=_sync,
    memory=_memory,
    chat_store=_chat_store,
    graph=_goal_graph,
)
_chat = ChatService(tools=_tools, store=_chat_store)
_graph_tools = GoalGraphTools(
    graph=_goal_graph,
    metrics=_metrics,
    memory=_memory,
    sync=_sync,
    chat_store=_chat_store,
)


class TextUpdate(BaseModel):
    text: str = Field(..., min_length=1, description="Daily training/recovery/nutrition update")
    speak: bool = Field(False, description="Opt-in TTS for the directive")


class DirectiveResponse(BaseModel):
    intake: IntakeResult
    directive: str
    disclaimer: str
    scores: dict
    signals: dict | None = None
    goal_analysis: dict | None = None
    wod_decision: dict
    evidence: dict
    log_id: str
    extractor: str
    tts: dict | None = None
    output_mode: str = "training_planning"
    output_mode_label: str = (
        "Training planning — non-medical decision support (not diagnosis or treatment)."
    )


@app.on_event("startup")
def _startup() -> None:
    get_settings()  # ensure data dir exists
    init_tracing()
    # Fail-soft: background loop never blocks boot.
    try:
        _background.start()
    except Exception:
        pass


@app.on_event("shutdown")
def _shutdown() -> None:
    try:
        _background.stop(timeout=1.5)
    except Exception:
        pass


@app.get("/health")
def health_check() -> dict:
    settings = get_settings()
    stt = _speech.stt_status()
    tts = _speech.tts_status()
    bg = _background.status()
    return {
        "status": "ok",
        "mode": settings.aegis_mode,
        "schema_version": _memory.schema_version(),
        "voice": {
            "stt": {"enabled": _speech.stt_enabled, "ready": stt.ok, "detail": stt.detail},
            "tts": {"enabled": _speech.tts_enabled, "ready": tts.ok, "detail": tts.detail},
        },
        "background_sync": {
            "running": bg.get("running"),
            "enabled": bg.get("background_enabled"),
            "interval_seconds": bg.get("interval_seconds"),
            "ticks": bg.get("ticks"),
            "last_tick_at": bg.get("last_tick_at"),
        },
    }


class SessionBody(BaseModel):
    token: str


@app.post("/api/session")
def api_session(body: SessionBody, request: Request, response: Response) -> dict:
    """Exchange AEGIS_API_TOKEN for a session cookie."""
    if not open_session(request, response, body.token):
        raise HTTPException(status_code=401, detail="Wrong token, or none is configured.")
    return {"ok": True}


@app.post("/api/intake", response_model=IntakeResult)
def api_intake(body: TextUpdate) -> IntakeResult:
    with start_span("api.intake", chars=len(body.text)) as span:
        intake, extractor = _llm.extract_intake_with_meta(body.text)
        span.set_attribute("readiness", intake.subjective_readiness)
        span.set_attribute("extractor", extractor)
        return intake


@app.post("/api/directive", response_model=DirectiveResponse)
def api_directive(body: TextUpdate) -> DirectiveResponse:
    with start_span("api.directive", chars=len(body.text)) as span:
        intake, extractor = _llm.extract_intake_with_meta(body.text)
        source = (
            DataSource.OLLAMA_EXTRACT
            if extractor == "ollama"
            else DataSource.HEURISTIC_EXTRACT
        )
        log_id = _memory.store(
            intake,
            source=source,
            extractor=extractor,
            quality=DataQuality.MEDIUM if extractor == "ollama" else DataQuality.LOW,
        )
        hits = _memory.search(
            f"Readiness: {intake.subjective_readiness} sleep {intake.sleep.quality}",
            k=5,
            exclude_ids={log_id},
            dedupe=True,
        )
        history = [h.to_history_hit() for h in hits]
        bundle = build_evidence_bundle(
            intake=intake,
            log_id=log_id,
            history=history,
            extractor=extractor,
        )
        composed = compose_directive(
            intake,
            context_notes=[h.content for h in hits],
            evidence_bundle=bundle,
            goal_store=_goal_graph,
            recent_text=body.text,
            metrics=_metrics.snapshot_latest(),
        )
        goal_analysis = None
        try:
            analysis = analyze_journal_entry(
                body.text,
                store=_goal_graph,
                journal_ref=log_id,
                memory_hits=[
                    {"log_id": h.log_id, "content": (h.content or "")[:160]} for h in hits
                ],
            )
            goal_analysis = persist_analysis_as_pending(analysis, store=_goal_graph)
        except Exception:
            goal_analysis = None
        tts_payload = None
        if body.speak:
            spoken = _speech.synthesize(composed["directive"])
            tts_payload = {
                "ok": spoken.ok,
                "detail": spoken.detail,
                "audio_path": spoken.audio_path,
            }
        else:
            tts_payload = {
                "ok": False,
                "detail": "TTS not requested (speak=false).",
                "audio_path": None,
            }
        span.set_attribute("log_id", log_id)
        span.set_attribute("extractor", extractor)
        span.set_attribute("overall_score", composed["evidence"].get("overall"))
        return DirectiveResponse(
            intake=intake,
            directive=composed["directive"],
            disclaimer=composed.get("disclaimer") or SAFETY_DISCLAIMER,
            scores=composed["scores"],
            signals=composed.get("signals"),
            goal_analysis=goal_analysis,
            wod_decision=composed.get("wod_decision") or {},
            evidence=composed["evidence"],
            log_id=log_id,
            extractor=extractor,
            tts=tts_payload,
            output_mode="training_planning",
            output_mode_label=(
                "Training planning — non-medical decision support "
                "(not diagnosis or treatment)."
            ),
        )


@app.get("/api/signals")
def api_signals(text: str = "", view: str = "dashboard", include_overall: bool | None = None) -> dict:
    """Goal-relevant signal selection (GL1). Compat scores always included."""
    intake, _ = _llm.extract_intake_with_meta(text or "No journal entry provided.")
    ctx = build_context(
        intake,
        goal_store=_goal_graph,
        recent_text=text,
        view=view,
        include_overall=include_overall,
        metrics=_metrics.snapshot_latest(),
    )
    return signals_payload(ctx)


@app.get("/api/logs/recent")
def api_recent_logs(n: int = 10) -> dict:
    n = max(1, min(n, 50))
    hits = _memory.recent(n)
    return {
        "logs": [
            {
                "log_id": h.log_id,
                "timestamp": h.timestamp,
                "content": h.content,
                "intake": h.intake,
                "provenance": h.provenance,
                "content_hash": h.content_hash,
            }
            for h in hits
        ]
    }


@app.get("/api/voice/status")
def api_voice_status() -> dict:
    stt = _speech.stt_status()
    tts = _speech.tts_status()
    return {
        "stt": {"enabled": _speech.stt_enabled, "ready": stt.ok, "detail": stt.detail},
        "tts": {"enabled": _speech.tts_enabled, "ready": tts.ok, "detail": tts.detail},
    }


class SourceEnableBody(BaseModel):
    enabled: bool


class SyncRequest(BaseModel):
    source_id: str | None = Field(
        None, description="Optional single source; omit to sync all enabled non-manual sources"
    )
    force: bool = False


@app.get("/api/sources")
def api_list_sources() -> dict:
    snap = _sync.snapshot()
    # mode=json so enums become strings before enrichment
    sources = []
    for s in _sync.list_sources():
        sources.append(enrich_source_status(s.model_dump(mode="json")))
    snap["sources"] = sources
    return snap


@app.post("/api/sources/{source_id}/enable")
def api_enable_source(source_id: str, body: SourceEnableBody) -> dict:
    try:
        status = _sync.set_enabled(source_id, body.enabled)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=f"Unknown source: {source_id}") from exc
    return enrich_source_status(status.model_dump())


@app.get("/api/sync/config")
def api_get_sync_config() -> dict:
    return _sync.get_config().model_dump()


@app.put("/api/sync/config")
def api_put_sync_config(body: SyncConfig) -> dict:
    saved = _sync.set_config(body)
    try:
        _background.wake()
    except Exception:
        pass
    return saved.model_dump()


@app.get("/api/sync/background")
def api_sync_background() -> dict:
    return _background.status()


@app.post("/api/sync/background/tick")
def api_sync_background_tick(force: bool = False) -> dict:
    """Run one background tick immediately (tests / operator trigger)."""
    with start_span("api.sync.background_tick"):
        results = _background.tick(force=force)
        return {
            "results": [r.model_dump() for r in results],
            "status": _background.status(),
            "stale": [s.source_id.value for s in _sync.stale_sources()],
        }


@app.post("/api/sync")
def api_sync(body: SyncRequest | None = None) -> dict:
    """On-demand sync. External sources fail soft when not configured."""
    req = body or SyncRequest()
    with start_span("api.sync", source=req.source_id or "all"):
        if req.source_id:
            try:
                result = _sync.sync_one(req.source_id, force=req.force)
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
            return {"results": [result.model_dump()], "stale": [s.source_id.value for s in _sync.stale_sources()]}
        results = _sync.sync_all(only_enabled=not req.force)
        return {
            "results": [r.model_dump() for r in results],
            "stale": [s.source_id.value for s in _sync.stale_sources()],
        }


@app.get("/api/sync/history")
def api_sync_history(source_id: str | None = None, limit: int = 50) -> dict:
    entries = _sync.history(source_id=source_id, limit=limit)
    return {"history": [e.model_dump() for e in entries]}


@app.get("/api/sync/stale")
def api_sync_stale() -> dict:
    return {"stale": [s.model_dump() for s in _sync.stale_sources()]}


@app.get("/api/metrics")
def api_list_metrics() -> dict:
    return {"metrics": _metrics.list_metrics(), "count": _metrics.count()}


@app.get("/api/metrics/{metric}/latest")
def api_metric_latest(metric: str) -> dict:
    point = _metrics.latest(metric)
    if point is None:
        raise HTTPException(status_code=404, detail=f"No data for metric {metric}")
    return point.model_dump()


@app.get("/api/metrics/{metric}/series")
def api_metric_series(metric: str, limit: int = 100) -> dict:
    points = _metrics.series(metric, limit=limit)
    return {"metric": metric, "points": [p.model_dump() for p in points]}


@app.post("/api/metrics/manual")
def api_manual_metric(body: ManualMetricIn) -> dict:
    point = _metrics.add_manual(body)
    # bump manual source success
    try:
        _sync.sync_one("manual", force=True)
    except Exception:
        pass
    return point.model_dump()


@app.post("/api/ingest/fixture")
def api_ingest_fixture() -> dict:
    """Load the sample data on request (demo)."""
    result = _metrics.ingest_fixture()
    _sync.record_import("fixture", result.get("written", 0), "Sample data loaded")
    return result


@app.post("/api/fitindex/manual")
def api_fitindex_manual(body: FitindexManualIn) -> dict:
    """Create a FITINDEX draft for user review (not saved until confirm)."""
    draft = _metrics.fitindex_propose(body)
    return draft.model_dump()


@app.post("/api/fitindex/confirm/{draft_id}")
def api_fitindex_confirm(draft_id: str, body: FitindexManualIn | None = None) -> dict:
    try:
        if body is None:
            body = FitindexManualIn(confirmed=True)
        elif not body.confirmed:
            body = body.model_copy(update={"confirmed": True})
        return _metrics.fitindex_confirm(draft_id, body)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="Unknown draft") from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/fitindex/discard/{draft_id}")
def api_fitindex_discard(draft_id: str) -> dict:
    try:
        return _metrics.fitindex_discard(draft_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="Unknown draft") from exc


@app.post("/api/fitindex/csv")
def api_fitindex_csv(body: dict) -> dict:
    """CSV text → review draft (must confirm before save)."""
    text = body.get("csv") or body.get("text") or ""
    try:
        draft = _metrics.ingest_fitindex_csv(text)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return draft.model_dump()


@app.post("/api/fitindex/ocr")
async def api_fitindex_ocr(file: UploadFile = File(...)) -> dict:
    """Screenshot → OCR draft via local llava when available (confirm before save)."""
    data = await file.read()
    if not data:
        raise HTTPException(status_code=400, detail="Empty upload")
    with start_span("api.fitindex.ocr", bytes=len(data)):
        return propose_from_image(data, store=_metrics)


@app.post("/api/fitindex/text")
def api_fitindex_text(body: dict) -> dict:
    """NL body-comp text → heuristic draft (confirm before save)."""
    text = body.get("text") or ""
    if not text.strip():
        raise HTTPException(status_code=400, detail="text required")
    return propose_from_text_heuristic(text, store=_metrics).model_dump()


@app.get("/api/fitbit/status")
def api_fitbit_status() -> dict:
    return fitbit_oauth.status()


@app.get("/api/fitbit/auth")
def api_fitbit_auth() -> dict:
    url = fitbit_oauth.auth_url()
    if not url:
        return {
            **fitbit_oauth.status(),
            "detail": "Fitbit OAuth not configured — set FITBIT_CLIENT_ID and FITBIT_CLIENT_SECRET.",
        }
    return {"auth_url": url, **fitbit_oauth.status()}


@app.get("/api/fitbit/callback")
def api_fitbit_callback(code: str, redirect_uri: str | None = None) -> dict:
    result = fitbit_oauth.exchange_code(code, redirect_uri)
    if not result.get("ok"):
        raise HTTPException(status_code=400, detail=result.get("detail") or "OAuth failed")
    return result


def _finish_google_sign_in(source: str, code: str, state: str, error: str) -> Response:
    if error:
        raise HTTPException(status_code=400, detail=f"Google sign-in was not completed: {error}")
    result = google_oauth.exchange_code(source, code, state)
    if not result.get("ok"):
        raise HTTPException(status_code=400, detail=result.get("detail") or "OAuth failed")
    _sync.set_enabled("calendar" if source == google_oauth.SOURCE_CALENDAR else source, True)
    return RedirectResponse("/#settings", status_code=303)


@app.get("/api/google/calendar/status")
def api_google_calendar_status() -> dict:
    return google_oauth.status(google_oauth.SOURCE_CALENDAR)


@app.get("/api/google/calendar/auth")
def api_google_calendar_auth() -> dict:
    st = google_oauth.status(google_oauth.SOURCE_CALENDAR)
    url = google_oauth.auth_url(google_oauth.SOURCE_CALENDAR)
    if not url:
        return {
            **st,
            "detail": "Google OAuth not configured — set GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET.",
        }
    return {**st, "auth_url": url}


@app.get("/api/google/calendar/callback")
def api_google_calendar_callback(code: str = "", state: str = "", error: str = "") -> Response:
    return _finish_google_sign_in(google_oauth.SOURCE_CALENDAR, code, state, error)


@app.post("/api/google/calendar/revoke")
def api_google_calendar_revoke() -> dict:
    return google_oauth.revoke(google_oauth.SOURCE_CALENDAR)


@app.get("/api/google/calendar/events")
def api_google_calendar_events(max_results: int = 10) -> dict:
    """Live read-only events when authorized; otherwise honest needs_token."""
    return google_oauth.calendar_events_live(max_results=max_results)


@app.get("/api/google/health/status")
def api_google_health_status() -> dict:
    return google_oauth.status(google_oauth.SOURCE_HEALTH)


@app.get("/api/google/health/auth")
def api_google_health_auth() -> dict:
    st = google_oauth.status(google_oauth.SOURCE_HEALTH)
    url = google_oauth.auth_url(google_oauth.SOURCE_HEALTH)
    if not url:
        return {
            **st,
            "detail": "Google OAuth not configured — set GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET.",
        }
    return {**st, "auth_url": url}


@app.get("/api/google/health/callback")
def api_google_health_callback(code: str = "", state: str = "", error: str = "") -> Response:
    return _finish_google_sign_in(google_oauth.SOURCE_HEALTH, code, state, error)


@app.post("/api/google/health/revoke")
def api_google_health_revoke() -> dict:
    return google_oauth.revoke(google_oauth.SOURCE_HEALTH)


@app.post("/api/google/health/pull")
def api_google_health_pull() -> dict:
    """Read recent days now. Without a sign-in it says so and writes nothing."""
    result = google_oauth.health_pull(_metrics)
    if result["ok"]:
        _sync.record_import("google_health", result["written"], result["detail"])
    return result


def _read_takeout(data: bytes, *, dry_run: bool) -> dict:
    try:
        return ingest_takeout_bytes(_metrics, data, dry_run=dry_run)
    except zipfile.BadZipFile as exc:
        raise HTTPException(status_code=400, detail="That file is not a readable ZIP") from exc


@app.post("/api/takeout/preview")
async def api_takeout_preview(file: UploadFile = File(...)) -> dict:
    """Parse a Google Takeout ZIP without writing (confirm UX)."""
    if not file.filename or not file.filename.lower().endswith(".zip"):
        raise HTTPException(status_code=400, detail="Expected a .zip Takeout archive")
    data = await file.read()
    if not data:
        raise HTTPException(status_code=400, detail="Empty upload")
    with start_span("api.takeout.preview", bytes=len(data)):
        return _read_takeout(data, dry_run=True)


@app.post("/api/takeout/zip")
async def api_takeout_zip(file: UploadFile = File(...)) -> dict:
    """Confirm import of a Google Health / Takeout ZIP (primary metric path)."""
    if not file.filename or not file.filename.lower().endswith(".zip"):
        raise HTTPException(status_code=400, detail="Expected a .zip Takeout archive")
    data = await file.read()
    if not data:
        raise HTTPException(status_code=400, detail="Empty upload")
    with start_span("api.takeout.zip", bytes=len(data)):
        result = _read_takeout(data, dry_run=False)
        if result["written"]:
            _sync.record_import("takeout", result["written"], "Takeout ZIP imported")
        return result


@app.post("/api/drop")
async def api_drop(file: UploadFile = File(...)) -> dict:
    """Generic file drop: store any file locally (size-capped, name sanitised)."""
    data = await file.read(MAX_DROP_BYTES + 1)  # at most the cap in memory
    try:
        return {"ok": True, **save_drop(get_settings().data_dir, file.filename, data)}
    except DropError as exc:
        raise HTTPException(status_code=exc.status, detail=str(exc)) from exc


@app.get("/api/drop")
def api_drop_list() -> dict:
    return {"files": list_drops(get_settings().data_dir), "max_bytes": MAX_DROP_BYTES}


@app.get("/api/backup/export")
def api_backup_export() -> Response:
    """Download a local zip of SQLite DBs + geo preference (offline backup)."""
    settings = get_settings()
    data, meta = build_backup_zip(settings.data_dir)
    headers = {
        "Content-Disposition": 'attachment; filename="aegis-backup.zip"',
        "X-Aegis-Backup-Files": str(meta.get("count", 0)),
    }
    return Response(content=data, media_type="application/zip", headers=headers)


@app.post("/api/backup/restore")
async def api_backup_restore(file: UploadFile = File(...)) -> dict:
    """Restore sqlite/json members from a backup zip into DATA_DIR."""
    if not file.filename or not file.filename.lower().endswith(".zip"):
        raise HTTPException(status_code=400, detail="Expected a .zip backup")
    raw = await file.read()
    try:
        result = restore_backup_zip(get_settings().data_dir, raw)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"ok": True, **result}


@app.get("/api/alerts/rules")
def api_alert_rules() -> dict:
    return {"rules": [r.model_dump() for r in _alerts.list_rules()]}


@app.post("/api/alerts/rules")
def api_upsert_alert_rule(body: AlertRule) -> dict:
    body.custom = True
    return _alerts.upsert_rule(body).model_dump()


@app.post("/api/alerts/rules/{rule_id}/enable")
def api_enable_alert_rule(rule_id: str, body: dict) -> dict:
    try:
        return _alerts.set_enabled(rule_id, bool(body.get("enabled", True))).model_dump()
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="Unknown rule") from exc


@app.post("/api/alerts/evaluate")
def api_eval_alerts() -> dict:
    fired = _alerts.evaluate()
    return {
        "fired": [a.model_dump() for a in fired],
        "active": [a.model_dump() for a in _alerts.active()],
    }


@app.get("/api/alerts")
def api_alerts() -> dict:
    return {
        "active": [a.model_dump() for a in _alerts.active()],
        "history": [a.model_dump() for a in _alerts.history()],
    }


@app.post("/api/goals")
def api_create_goal(body: GoalCreate) -> dict:
    return _goals.create(body).model_dump()


@app.get("/api/goals")
def api_list_goals() -> dict:
    return {"goals": [g.model_dump() for g in _goals.list()], "bands": _goals.chart_bands()}


@app.post("/api/goals/{goal_id}/evaluate")
def api_eval_goal(goal_id: str) -> dict:
    try:
        return _goals.evaluate(goal_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="Unknown goal") from exc


@app.post("/api/goals/{goal_id}/complete")
def api_complete_goal(goal_id: str) -> dict:
    try:
        return _goals.confirm_complete(goal_id).model_dump()
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="Unknown goal") from exc


@app.post("/api/goals/{goal_id}/abandon")
def api_abandon_goal(goal_id: str) -> dict:
    try:
        return _goals.abandon(goal_id).model_dump()
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="Unknown goal") from exc


class GoalGraphAnalyzeBody(BaseModel):
    text: str = Field(..., min_length=1)
    journal_ref: str | None = None
    persist: bool = True


class DecideBody(BaseModel):
    decision: SuggestionDecision
    edited_payload: dict | None = None


@app.get("/api/goal-graph")
def api_goal_graph_snapshot() -> dict:
    return _goal_graph.snapshot()


@app.post("/api/goal-graph/goals")
def api_goal_graph_create(body: GraphGoalCreate) -> dict:
    return _goal_graph.create_goal(body).model_dump()


class GoalGraphUpdateBody(BaseModel):
    title: str | None = None
    description: str | None = None
    metric: str | None = None
    target: float | None = None
    unit: str | None = None
    timeframe: str | None = None
    success_criteria: str | None = None
    priority: int | None = None
    direction: GoalDirection | None = None
    goal_type: GoalType | None = None
    status: GraphGoalStatus | None = None
    parent_goal_id: str | None = None


@app.patch("/api/goal-graph/goals/{goal_id}")
def api_goal_graph_update_goal(goal_id: str, body: GoalGraphUpdateBody) -> dict:
    try:
        return _goal_graph.update_goal(
            goal_id, **body.model_dump(exclude_unset=True)
        ).model_dump()
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="Unknown goal") from exc


@app.get("/api/goal-graph/tasks")
def api_goal_graph_tasks(view: str = "inbox", goal_id: str | None = None) -> dict:
    try:
        if goal_id:
            tasks = _goal_graph.list_tasks(goal_id=goal_id)
        else:
            tasks = _goal_graph.tasks_by_view(view)
        return {
            "view": view if not goal_id else "goal",
            "tasks": [t.model_dump() for t in tasks],
        }
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/goal-graph/tasks")
def api_goal_graph_create_task(body: GraphTaskCreate) -> dict:
    try:
        return _goal_graph.create_task(body).model_dump()
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="Unknown goal") from exc


class TaskUpdateBody(BaseModel):
    title: str | None = None
    description: str | None = None
    status: TaskStatus | None = None
    priority: int | None = None
    due_date: str | None = None


@app.patch("/api/goal-graph/tasks/{task_id}")
def api_goal_graph_update_task(task_id: str, body: TaskUpdateBody) -> dict:
    try:
        return _goal_graph.update_task(
            task_id, **body.model_dump(exclude_unset=True)
        ).model_dump()
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="Unknown task") from exc


@app.post("/api/goal-graph/analyze")
def api_goal_graph_analyze(body: GoalGraphAnalyzeBody) -> dict:
    """Journal → goal contributions + task suggestions (HITL drafts)."""
    with start_span("api.goal_graph.analyze", chars=len(body.text)):
        import time as _time

        ref = body.journal_ref or f"manual-{int(_time.time())}"
        hits = _memory.search(body.text[:120], k=5, dedupe=True)
        analysis = analyze_journal_entry(
            body.text,
            store=_goal_graph,
            journal_ref=ref,
            memory_hits=[
                {"log_id": h.log_id, "content": (h.content or "")[:160]} for h in hits
            ],
        )
        if body.persist:
            return persist_analysis_as_pending(analysis, store=_goal_graph)
        return analysis.to_dict()


@app.get("/api/goal-graph/suggestions")
def api_goal_graph_suggestions(pending_only: bool = True) -> dict:
    return {
        "suggestions": [
            s.model_dump() for s in _goal_graph.list_suggestions(pending_only=pending_only)
        ]
    }


@app.post("/api/goal-graph/suggestions/{suggestion_id}/decide")
def api_goal_graph_decide_suggestion(suggestion_id: str, body: DecideBody) -> dict:
    try:
        return _goal_graph.decide_suggestion(
            suggestion_id, body.decision, edited_payload=body.edited_payload
        ).model_dump()
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="Unknown suggestion") from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.get("/api/goal-graph/contributions")
def api_goal_graph_contributions(pending_only: bool = False) -> dict:
    return {
        "contributions": [
            c.model_dump()
            for c in _goal_graph.list_contributions(pending_only=pending_only)
        ]
    }


@app.post("/api/goal-graph/contributions/{contrib_id}/decide")
def api_goal_graph_decide_contribution(contrib_id: str, body: DecideBody) -> dict:
    try:
        return _goal_graph.decide_contribution(contrib_id, body.decision).model_dump()
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="Unknown contribution") from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/tools/{tool_name}")
def api_tool(tool_name: str, body: dict | None = None) -> dict:
    try:
        return _tools.dispatch(tool_name, **(body or {}))
    except (TypeError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.get("/api/charts/compare")
def api_chart_compare(metric_a: str, metric_b: str) -> dict:
    return build_comparison(metric_a, metric_b, metrics=_metrics).model_dump()


@app.get("/api/charts/{metric}")
def api_chart(metric: str, horizon: str = "all") -> dict:
    if horizon and horizon != "all":
        view = build_progress_view(
            metric,
            horizon=horizon,
            metrics=_metrics,
            goals=_goals,
            graph=_goal_graph,
            sync=_sync,
        )
        return view["chart"]
    spec = build_metric_trend(metric, metrics=_metrics, goals=_goals)
    return spec.model_dump()


@app.get("/api/progress/{metric}")
def api_progress(metric: str, horizon: str = "month") -> dict:
    try:
        return build_progress_view(
            metric,
            horizon=horizon,
            metrics=_metrics,
            goals=_goals,
            graph=_goal_graph,
            sync=_sync,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/progress/{metric}/explain")
def api_progress_explain(metric: str, horizon: str = "month") -> dict:
    try:
        view = build_progress_view(
            metric,
            horizon=horizon,
            metrics=_metrics,
            goals=_goals,
            graph=_goal_graph,
            sync=_sync,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return explain_progress(view)


class ChartTaskBody(BaseModel):
    horizon: str = "month"
    goal_id: str | None = None
    title: str | None = None
    reason: str | None = None


@app.post("/api/progress/{metric}/create-task")
def api_progress_create_task(metric: str, body: ChartTaskBody | None = None) -> dict:
    body = body or ChartTaskBody()
    try:
        return propose_task_from_chart(
            graph=_goal_graph,
            metric=metric,
            horizon=body.horizon,
            goal_id=body.goal_id,
            title=body.title,
            reason=body.reason,
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="Unknown goal") from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/charts/validate")
def api_validate_chart(body: dict) -> dict:
    try:
        return validate_chart_spec(body).model_dump()
    except (ValidationError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.get("/api/geo/status")
def api_geo_status() -> dict:
    # Location disabled by default; never sent to cloud LLM; no coords persisted
    return _geo_consent.status()


class GeoConsentBody(BaseModel):
    enabled: bool


@app.put("/api/geo/consent")
def api_geo_consent(body: GeoConsentBody) -> dict:
    """Opt-in / revoke geolocation preference (boolean only — no coordinates)."""
    return _geo_consent.set_enabled(body.enabled)


@app.get("/api/environment")
def api_environment() -> dict:
    """Live Open-Meteo when reachable; otherwise labeled offline/disabled."""
    return fetch_environment()


class Coordinates(BaseModel):
    lat: float = Field(ge=-90, le=90)
    lon: float = Field(ge=-180, le=180)


@app.post("/api/environment")
def api_environment_here(body: Coordinates) -> dict:
    """Weather for the device's location, only while the user has opted in.

    A POST body, because a query string would put coordinates in the access log.
    """
    if not _geo_consent.status()["enabled"]:
        raise HTTPException(status_code=403, detail="Location is switched off in Settings.")
    return fetch_environment(lat=body.lat, lon=body.lon)


@app.post("/api/chat", response_model=None)
def api_chat(body: ChatTurnRequest) -> dict:
    with start_span("api.chat", chars=len(body.message)):
        return _chat.turn(body).model_dump()


@app.get("/api/chat/history")
def api_chat_history(limit: int = 40, session_id: str | None = None) -> dict:
    msgs = _chat.history(limit=limit, session_id=session_id)
    return {"messages": [m.model_dump() for m in msgs], "count": len(msgs), "session_id": session_id}


@app.get("/api/chat/sessions")
def api_chat_sessions() -> dict:
    return {"sessions": _chat.list_sessions()}


@app.get("/api/chat/search")
def api_chat_search(q: str = "", limit: int = 20) -> dict:
    hits = _chat.search(q, limit=max(1, min(limit, 50)))
    return {"query": q, "hits": hits, "count": len(hits), "source": "chat_store"}


@app.get("/api/vision/status")
def api_vision_status() -> dict:
    return vision_status()


@app.get("/api/context/screen")
def api_screen_context(
    panel: str = "overview",
    route: str = "/",
    goal_id: str | None = None,
    task_id: str | None = None,
    chart_metric: str | None = None,
    horizon: str | None = None,
    session_id: str | None = None,
) -> dict:
    """Typed AIContext feed for chat (vitals, alerts, goals, sync, calendar)."""
    screen = {
        "panel": panel,
        "route": route,
        "selected_goal_id": goal_id,
        "selected_task_id": task_id,
        "selected_chart_metric": chart_metric,
        "date_range": {"horizon": horizon} if horizon else None,
        "session_id": session_id,
    }
    try:
        typed = parse_screen_context(screen)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    ctx = build_system_context(
        metrics=_metrics,
        alerts=_alerts,
        goals=_goals,
        sync=_sync,
        panel=typed.panel,
        screen=typed.model_dump(),
        graph=_goal_graph,
    )
    ctx["text"] = format_context_text(ctx)
    return ctx


@app.get("/api/goal-graph/tools")
def api_goal_graph_tools() -> dict:
    return _graph_tools.list_tools()


@app.post("/api/goal-graph/tools/{tool_name}")
def api_goal_graph_tool(tool_name: str, body: dict | None = None) -> dict:
    body = body or {}
    try:
        return _graph_tools.dispatch(tool_name, **body)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=f"Unknown tool: {tool_name}") from exc
    except TypeError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.get("/api/patterns/trend/{metric}")
def api_pattern_trend(metric: str) -> dict:
    return trend_direction(metric, metrics=_metrics)


@app.get("/api/patterns/weekly/{metric}")
def api_pattern_weekly(metric: str) -> dict:
    return weekly_metric_averages(metric, metrics=_metrics)


@app.get("/api/patterns/correlate")
def api_pattern_correlate(metric_a: str, metric_b: str) -> dict:
    return correlate_metrics(metric_a, metric_b, metrics=_metrics)


@app.get("/api/patterns/predictors")
def api_pattern_predictors() -> dict:
    return day_before_metric_performance(metrics=_metrics)


@app.get("/api/calendar/signals")
def api_calendar_signals() -> dict:
    events = []
    for pt in _metrics.series("calendar_event", limit=40):
        events.append(pt.meta or {"value": pt.value})
    return summarize_calendar_signals(events)


@app.post("/api/tools/parse_date")
def api_parse_date(body: dict) -> dict:
    text = body.get("text") or body.get("query") or ""
    return parse_date_range(str(text))


@app.get("/")
def index() -> FileResponse:
    index_path = FRONTEND_DIR / "index.html"
    if not index_path.exists():
        raise HTTPException(status_code=404, detail="frontend/index.html missing")
    return FileResponse(index_path)


@app.get("/manifest.webmanifest")
def manifest() -> FileResponse:
    path = FRONTEND_DIR / "manifest.webmanifest"
    if not path.exists():
        raise HTTPException(status_code=404, detail="manifest missing")
    return FileResponse(path, media_type="application/manifest+json")


@app.get("/sw.js")
def service_worker() -> FileResponse:
    path = FRONTEND_DIR / "sw.js"
    if not path.exists():
        raise HTTPException(status_code=404, detail="service worker missing")
    return FileResponse(path, media_type="application/javascript")


if FRONTEND_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(FRONTEND_DIR)), name="static")
