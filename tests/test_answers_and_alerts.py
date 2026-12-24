"""Chat answers to the spec's example questions, alerts, suggestions, location, vision."""

from datetime import datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from backend import main as main_mod
from backend.alerts import AlertEngine, AlertRule
from backend.chat import ChatService, ChatStore, ChatTurnRequest
from backend.chat import answers
from backend.environment import open_meteo
from backend.goals import GoalGraphStore, GoalStore, GraphGoalCreate, SuggestionDecision
from backend.goals.graph import GraphTaskCreate, SuggestionCreate, SuggestionKind
from backend.goals.tools import GoalGraphTools
from backend.health.store import HealthMetricsStore
from backend.intake.schema import IntakeResult
from backend.providers.memory import LocalMemoryProvider
from backend.sync import SourceRegistry
from backend.tools import HealthQueryTools
from tests.test_data_integrity import _add_days


@pytest.fixture
def chat(tmp_path):
    metrics = HealthMetricsStore(tmp_path / "metrics.sqlite3")
    tools = HealthQueryTools(
        metrics=metrics,
        alerts=AlertEngine(tmp_path / "alerts.sqlite3", metrics=metrics),
        goals=GoalStore(tmp_path / "goals.sqlite3", metrics=metrics),
        sync=SourceRegistry(tmp_path / "sync.sqlite3"),
        memory=LocalMemoryProvider(tmp_path / "memory.sqlite3"),
        graph=GoalGraphStore(tmp_path / "graph.sqlite3"),
    )
    return ChatService(tools=tools, store=ChatStore(tmp_path / "chat.sqlite3"))


def ask(chat, message, **kwargs):
    return chat.turn(ChatTurnRequest(message=message, **kwargs))


def test_metric_change_over_a_period(chat):
    _add_days(chat.tools.metrics, "resting_hr", [60] * 14 + [54] * 14)
    reply = ask(chat, "How was my resting heart rate over the last two weeks?").reply
    start = (datetime.now().date() - timedelta(days=13)).isoformat()
    assert "averaged 54 bpm" in reply and start in reply
    assert "6 bpm lower" in reply and "Source: takeout" in reply


def test_sparse_and_missing_periods_say_so(chat):
    _add_days(chat.tools.metrics, "sleep_hours", [7.0])
    assert "Limit: 1 readings for 14 days" in ask(chat, "Sleep over the last two weeks?").reply
    assert "no steps readings" in ask(chat, "How were my steps this month?").reply


def test_body_fat_goal(chat):
    chat.tools.graph.create_goal(GraphGoalCreate(
        title="Lean out", metric="body_fat_pct", target=15, direction="decrease"))
    _add_days(chat.tools.metrics, "body_fat_pct", [19, 18])
    out = ask(chat, "Have I made progress toward my body-fat goal?")
    assert "Lean out: 18%" in out.reply and "target of 15%" in out.reply
    assert out.citations[0]["source"] == "takeout"


def test_stale_data(chat):
    _add_days(chat.tools.metrics, "steps", [5000],
              end=datetime.now().date() - timedelta(days=9))
    reply = ask(chat, "What data is stale?").reply
    assert "never synced" in reply and "steps (" in reply


def test_inventory(chat):
    _add_days(chat.tools.metrics, "steps", [5000])
    reply = ask(chat, "What health data do you currently have?").reply
    assert "1 metrics" in reply and "steps" in reply and "takeout" in reply


def test_what_changed_before_readiness_dropped(chat):
    for readiness, hours in (("high", 8), ("low", 5)):
        chat.tools.memory.store(IntakeResult.model_validate({
            "soreness": [], "sleep": {"quality": "ok", "hours": hours}, "meals": [],
            "todays_wod": {"movements": [], "raw": ""}, "subjective_readiness": readiness}))
    reply = ask(chat, "What changed before my readiness dropped?").reply
    assert "from high" in reply and "sleep hours went from 8" in reply
    assert "does not show a cause" in reply


class _Model:
    text = ""

    def __init__(self, *args):
        pass

    def available(self):
        return True

    def generate(self, prompt):
        return self.text


def test_local_model_may_reword_but_not_change_numbers(monkeypatch):
    monkeypatch.setattr("backend.local_llm.OllamaClient", _Model)
    facts = "Steps averaged 5000 on 2026-09-01."
    _Model.text = "On 2026-09-01 you averaged 5000 steps."
    assert answers.reword("steps?", facts) == _Model.text
    for bad in ("You averaged 9000 steps.", "You did fine.", ""):
        _Model.text = bad
        assert answers.reword("steps?", facts) == facts


def test_critical_alert_is_mentioned_whatever_was_asked(chat):
    _add_days(chat.tools.metrics, "heart_rate", [80], meta={"max": 205})
    chat.tools.alerts.upsert_rule(AlertRule(
        rule_id="hr", metric="heart_rate", op=">", value=200, severity="critical"))
    reply = ask(chat, "hello").reply
    assert reply.startswith("Critical alert: heart rate was 205 bpm")
    assert "threshold 200" in reply and "Data quality" in reply


def test_alert_rules_reject_unknown_conditions():
    res = TestClient(main_mod.app).post("/api/alerts/rules", json={
        "rule_id": "x", "metric": "steps", "op": "sideways", "value": 1})
    assert res.status_code == 422


@pytest.fixture
def graph(tmp_path):
    return GoalGraphStore(tmp_path / "graph.sqlite3")


def test_approved_suggestions_take_effect_once(graph):
    goal = graph.create_goal(GraphGoalCreate(title="Run"))
    task = graph.create_task(GraphTaskCreate(title="Jog", goal_id=goal.id))
    tools = GoalGraphTools(graph=graph)

    def approve(out):
        assert out["applied"] is False
        sid = out["suggestion"]["id"]
        graph.decide_suggestion(sid, SuggestionDecision.APPROVED)
        with pytest.raises(ValueError):
            graph.decide_suggestion(sid, SuggestionDecision.APPROVED)

    approve(tools.dispatch("propose_update_task", task_id=task.id, title="Jog 5k"))
    assert graph.get_task(task.id).title == "Jog 5k"
    approve(tools.dispatch("propose_complete_task", task_id=task.id))
    assert graph.get_task(task.id).status.value == "completed"
    approve(tools.dispatch("propose_archive", goal_id=goal.id))
    assert graph.get_goal(goal.id).status.value == "abandoned"


def test_approved_goal_keeps_target_and_direction(graph):
    sug = graph.propose_suggestion(SuggestionCreate(
        kind=SuggestionKind.CREATE_GOAL, title="Lean out", reason="asked",
        payload={"metric": "body_fat_pct", "target": 15, "direction": "decrease"}))
    graph.decide_suggestion(
        sug.id, SuggestionDecision.APPROVED, edited_payload={"title": "Get lean"})
    goal = graph.list_goals()[0]
    assert (goal.title, goal.target, goal.direction.value) == ("Get lean", 15, "decrease")


WEATHER = {"current": {"temperature_2m": 21, "weather_code": 1, "wind_speed_10m": 5, "us_aqi": 40}}


@pytest.fixture
def weather(monkeypatch, tmp_path):
    from backend.config import get_settings

    monkeypatch.setenv("AEGIS_WEATHER", "auto")
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    get_settings.cache_clear()
    open_meteo._memory_cache.clear()
    urls = []

    def fake(url):
        urls.append(url)
        if urls and getattr(fake, "down", False):
            raise OSError("offline")
        return WEATHER

    monkeypatch.setattr(open_meteo, "_http_json", fake)
    fake.urls, fake.dir = urls, tmp_path
    yield fake
    monkeypatch.undo()
    get_settings.cache_clear()


def test_weather_is_cached_and_survives_an_outage(weather):
    assert open_meteo.fetch_environment()["mode"] == "live"
    assert open_meteo.fetch_environment()["from_cache"] is True
    assert len(weather.urls) == 2
    weather.down = True
    out = open_meteo.fetch_environment(refresh=True)
    assert out["mode"] == "cached" and out["weather"]["temp_c"] == 21


def test_location_needs_consent_is_rounded_and_never_stored(weather):
    client = TestClient(main_mod.app)
    here = {"lat": 12.345678, "lon": 98.765432}
    client.put("/api/geo/consent", json={"enabled": False})
    assert client.post("/api/environment", json=here).status_code == 403
    assert not weather.urls
    client.put("/api/geo/consent", json={"enabled": True})
    try:
        res = client.post("/api/environment", json=here).json()
    finally:
        client.put("/api/geo/consent", json={"enabled": False})
    assert res["location"]["lat"] == 12.35
    assert all("12.345" not in u for u in weather.urls)
    for path in weather.dir.rglob("*"):
        if path.is_file():
            assert b"12.35" not in path.read_bytes()


def test_weather_sync_records_air_quality(weather):
    registry = SourceRegistry(weather.dir / "sync.sqlite3")
    registry.set_enabled("weather", True)
    assert registry.sync_one("weather").success
    assert HealthMetricsStore().latest("us_aqi").value == 40


IMAGE = "data:image/png;base64,QUJD"
THUMB = "data:image/jpeg;base64,QUJD"


def test_image_is_read_by_local_vision_and_only_the_thumb_is_kept(chat, monkeypatch):
    sent = {}

    def fake(path, payload=None, *, timeout):
        if path == "/api/tags":
            return {"models": [{"name": "llava:7b"}]}
        sent.update(payload)
        return {"response": "A bowl of rice."}

    monkeypatch.setattr("backend.chat._ollama", fake)
    attachment = {"name": "a.png", "mime": "image/png", "data_url": IMAGE, "thumb": THUMB}
    out = ask(chat, "What is this?", attachments=[attachment])
    assert "A bowl of rice." in out.reply and out.vision["processed"]
    assert sent["images"] == ["QUJD"]
    stored = chat.history(session_id=out.session_id)[0].attachments[0]
    assert stored == {"name": "a.png", "mime": "image/png", "thumb": THUMB}


def test_image_without_vision_model_is_reported_as_unread(chat):
    out = ask(chat, "What is this?", attachments=[{"name": "a.png", "data_url": IMAGE}])
    assert out.vision["processed"] is False
    assert "I did not read the image" in out.reply
