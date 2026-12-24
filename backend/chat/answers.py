"""Answers to health questions, built only from stored data.

Each answer states dates, sources and limits. When a local model is running it
may reword the facts, but a rewording that adds a number is discarded.
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Any

from backend.tools import HealthQueryTools

LABELS = {
    "resting_hr": "resting heart rate",
    "heart_rate": "heart rate",
    "sleep_hours": "sleep",
    "body_fat_pct": "body fat",
    "weight_kg": "weight",
    "hrv": "HRV",
    "spo2": "SpO2",
    "active_minutes": "active minutes",
    "breathing_rate": "breathing rate",
}
UNITS = {
    "resting_hr": " bpm",
    "heart_rate": " bpm",
    "sleep_hours": " h",
    "body_fat_pct": "%",
    "weight_kg": " kg",
    "hrv": " ms",
    "spo2": "%",
    "distance": " km",
    "calories": " kcal",
}

# Phrase -> metric. Longer phrases first, so "resting heart rate" wins over "heart".
_METRIC_PHRASES = [
    (r"resting (?:heart rate|hr)|\brhr\b", "resting_hr"),
    (r"heart rate variability|\bhrv\b", "hrv"),
    (r"body[- ]?fat", "body_fat_pct"),
    (r"breathing|respiratory", "breathing_rate"),
    (r"active minutes", "active_minutes"),
    (r"oxygen|\bspo2\b", "spo2"),
    (r"\bsleep|\bslept", "sleep_hours"),
    (r"\bsteps?\b", "steps"),
    (r"\bweight|\bweigh\b", "weight_kg"),
    (r"\bcalories\b", "calories"),
    (r"\bdistance\b", "distance"),
    (r"\bstress\b", "stress"),
    (r"\bheart\b|\bhr\b", "resting_hr"),
]


@dataclass
class Answer:
    text: str = ""
    tool_results: list[dict[str, Any]] = field(default_factory=list)
    citations: list[dict[str, Any]] = field(default_factory=list)

    def use(self, tool: str, result: dict[str, Any]) -> dict[str, Any]:
        self.tool_results.append({"tool": tool, "result": result})
        return result


def find_metric(text: str) -> str | None:
    lower = text.lower()
    return next((m for pattern, m in _METRIC_PHRASES if re.search(pattern, lower)), None)


def _label(metric: str) -> str:
    return LABELS.get(metric, metric.replace("_", " "))


def _value(metric: str, value: float) -> str:
    return f"{value:g}{UNITS.get(metric, '')}"


def _cite(answer: Answer, summary: dict[str, Any]) -> None:
    for source in summary.get("sources") or []:
        answer.citations.append(
            {
                "metric": summary["metric"],
                "source": source,
                "from": summary.get("from"),
                "to": summary.get("to"),
            }
        )


def _period(tools: HealthQueryTools, text: str, metric: str) -> Answer | None:
    from backend.tools.dates import parse_date_range

    window = parse_date_range(text)
    if not window.get("ok"):
        return None
    answer = Answer()
    out = answer.use(
        "compare_to_previous", tools.compare_to_previous(metric, window["start"], window["end"])
    )
    now, before = out["period"], out["previous"]
    span = f"{window['start']} to {window['end']}"
    if not now["count"]:
        latest = answer.use("latest", tools.latest(metric))
        answer.text = f"I have no {_label(metric)} readings from {span}."
        if latest.get("value") is not None:
            answer.text += (
                f" The latest is {_value(metric, latest['value'])}"
                f" on {latest['day']} ({latest['source']})."
            )
        return answer
    parts = [
        f"Your {_label(metric)} averaged {_value(metric, now['avg'])} from {span}, "
        f"ranging from {_value(metric, now['min'])} to {_value(metric, now['max'])}."
    ]
    if out["avg_change"] is not None:
        change = out["avg_change"]
        direction = "the same as" if change == 0 else (
            f"{_value(metric, abs(change))} {'higher' if change > 0 else 'lower'} than"
        )
        parts.append(
            f"That is {direction} the same length of time before it "
            f"({_value(metric, before['avg'])})."
        )
    else:
        parts.append("There is no data from the period before it to compare with.")
    parts.append(f"Source: {', '.join(now['sources'])}.")
    days = (date.fromisoformat(window["end"]) - date.fromisoformat(window["start"])).days + 1
    if now["count"] < days:
        parts.append(f"Limit: {now['count']} readings for {days} days.")
    answer.text = " ".join(parts)
    _cite(answer, now)
    return answer


def _goal(tools: HealthQueryTools, metric: str | None) -> Answer:
    answer = Answer()
    rows = answer.use("goal_progress", tools.goal_progress())["goals"]
    if metric:
        rows = [r for r in rows if r["goal"].get("metric") == metric]
    if not rows:
        which = f" for {_label(metric)}" if metric else ""
        answer.text = f"You have no goal{which} with a metric and a target yet."
        return answer
    lines = []
    for row in rows[:5]:
        goal = row["goal"]
        name, target = goal.get("title") or _label(goal["metric"]), goal["target"]
        if not row.get("evidence"):
            lines.append(f"{name}: target {_value(goal['metric'], target)}, no readings yet.")
            continue
        ev = row["evidence"]
        source = ev["provenance"]["source"]
        source = getattr(source, "value", source)
        line = (
            f"{name}: {_value(goal['metric'], ev['value'])} on {ev['day'] or 'an unknown day'} "
            f"against a target of {_value(goal['metric'], target)} (source {source})."
        )
        since = _local_day(goal["created_at"]) if goal.get("created_at") else None
        if since:
            past = tools.summarize_range(goal["metric"], start_day=since)
            if past["count"] > 1:
                line += (
                    f" It was {_value(goal['metric'], past['first'])} on {past['from']}, "
                    "the first reading since you set the goal."
                )
        if row.get("possible_completion"):
            line += " That meets the target; mark it complete if you agree."
        lines.append(line)
        answer.citations.append(
            {"metric": goal["metric"], "value": ev["value"], "source": source, "day": ev["day"]}
        )
    answer.text = " ".join(lines)
    return answer


def _local_day(epoch: float) -> str:
    return datetime.fromtimestamp(epoch).date().isoformat()


def _stale(tools: HealthQueryTools) -> Answer:
    answer = Answer()
    enabled = [
        s
        for s in answer.use("source_freshness", tools.source_freshness())["sources"]
        if s["enabled"]
    ]
    stale = [s for s in enabled if s["stale"]]
    lines = []
    for s in stale:
        when = s["last_success_at"]
        lines.append(
            f"{s['source_id']} (last synced {_local_day(when)})" if when
            else f"{s['source_id']} (never synced)"
        )
    if lines:
        answer.text = "Stale sources, meaning no successful sync in 24 hours: "
        answer.text += ", ".join(lines) + "."
    else:
        answer.text = "No enabled source is stale (24-hour limit)."
    old = [
        f"{_label(m['metric'])} ({m['day']})"
        for m in answer.use("data_inventory", tools.data_inventory())["metrics"]
        if m["day"] and m["day"] < (date.today() - timedelta(days=1)).isoformat()
    ]
    if old:
        answer.text += f" Metrics whose latest reading is older than yesterday: {', '.join(old)}."
    return answer


def _inventory(tools: HealthQueryTools) -> Answer:
    answer = Answer()
    items = answer.use("data_inventory", tools.data_inventory())["metrics"]
    if not items:
        answer.text = "I have no health data yet. Import a Takeout ZIP or add a log."
        return answer
    listed = ", ".join(
        f"{_label(i['metric'])} (latest {i['day'] or 'undated'}, {i['source']})" for i in items
    )
    answer.text = f"I have {len(items)} metrics: {listed}."
    if any(i["source"] == "fixture" for i in items):
        answer.text += " Items marked fixture are sample data, not yours."
    return answer


def _readiness_drop(tools: HealthQueryTools) -> Answer:
    answer = Answer()
    out = answer.use("before_readiness_drop", tools.before_readiness_drop())
    if not out["found"]:
        answer.text = f"I can't see one. {out['limitation']}"
        return answer
    changes = "; ".join(f"{c['what']} went from {c['before']} to {c['after']}"
                        for c in out["changes"])
    answer.text = (
        f"Your readiness went from {out['from']} ({out['before_day']}) to {out['to']} "
        f"({out['drop_day']}). "
        + (f"Between those entries, {changes}. " if changes else "Nothing else I track changed. ")
        + f"Source: journal. {out['limitation']}"
    )
    answer.citations += [{"record_id": r, "source": "journal"} for r in out["record_ids"]]
    return answer


def answer_question(message: str, tools: HealthQueryTools) -> Answer | None:
    """An answer to a question we can settle from the store, or None."""
    lower = message.lower()
    metric = find_metric(message)
    if "readiness" in lower and re.search(r"drop|fell|fall|chang|before", lower):
        return _readiness_drop(tools)
    if re.search(r"\bstale\b|out of date|up to date", lower):
        return _stale(tools)
    if re.search(r"(what|which)\b.*\b(data|metrics)\b.*\b(have|has|available|stored|track)", lower):
        return _inventory(tools)
    if re.search(r"\b(goals?|target)\b", lower):
        return _goal(tools, metric)
    if metric:
        return _period(tools, message, metric)
    return None


def critical_notice(alerts: list[dict[str, Any]]) -> str:
    """Critical alerts are mentioned whatever the question was."""
    lines = []
    for a in alerts:
        if a.get("severity") != "critical":
            continue
        day = a.get("observed_day") or time.strftime("%Y-%m-%d", time.localtime(a["timestamp"]))
        lines.append(
            f"Critical alert: {_label(a['metric'])} was {_value(a['metric'], a['value'])} on {day} "
            f"(threshold {a['threshold']:g}, source {a.get('source') or 'unknown'}). {a['caveat']}"
        )
    return " ".join(lines)


_NUMBER = re.compile(r"\d+(?:\.\d+)?")


def reword(question: str, facts: str) -> str:
    """Let the local model phrase the facts. Falls back to them unchanged."""
    from backend.config import get_settings
    from backend.local_llm import OllamaClient

    settings = get_settings()
    client = OllamaClient(
        settings.ollama_base_url, settings.ollama_model, settings.ollama_timeout_s
    )
    if not client.available():
        return facts
    prompt = (
        "Answer the question in at most four plain sentences using only these facts. "
        "Keep every date, source and limit. Do not add numbers, causes or advice.\n\n"
        f"Facts: {facts}\n\nQuestion: {question}\n\nAnswer:"
    )
    try:
        text = client.generate(prompt).strip()
    except (RuntimeError, OSError, ValueError):
        return facts
    # Same numbers in and out: nothing invented, nothing dropped.
    if not text or set(_NUMBER.findall(text)) != set(_NUMBER.findall(facts)):
        return facts
    return text
