"""Structured LLM health-data query tools (no full DB dump)."""

from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import Any

from backend.alerts import AlertEngine
from backend.goals import GoalStore
from backend.health.store import HealthMetricsStore
from backend.providers.memory import LocalMemoryProvider
from backend.sync import SourceRegistry


def _local_midnight(day: str, *, plus_days: int = 0) -> float:
    d = date.fromisoformat(day) + timedelta(days=plus_days)
    return datetime(d.year, d.month, d.day).timestamp()


def _local_day(epoch: float) -> str:
    return datetime.fromtimestamp(epoch).date().isoformat()


class HealthQueryTools:
    def __init__(
        self,
        metrics: HealthMetricsStore | None = None,
        alerts: AlertEngine | None = None,
        goals: GoalStore | None = None,
        sync: SourceRegistry | None = None,
        memory: LocalMemoryProvider | None = None,
        chat_store: Any | None = None,
        graph: Any | None = None,
    ) -> None:
        self.metrics = metrics or HealthMetricsStore()
        self.alerts = alerts or AlertEngine(metrics=self.metrics)
        self.goals = goals or GoalStore(metrics=self.metrics)
        self.sync = sync or SourceRegistry()
        self.memory = memory or LocalMemoryProvider()
        self.chat_store = chat_store
        self.graph = graph

    def list_metrics(self) -> dict[str, Any]:
        return {"metrics": self.metrics.list_metrics()}

    def latest(self, metric: str) -> dict[str, Any]:
        point = self.metrics.latest(metric)
        if point is None:
            return {"metric": metric, "value": None, "limitation": "No data"}
        return {
            "metric": metric,
            "value": point.value,
            "day": point.day,
            "observed_at": point.observed_at,
            "source": point.provenance.source.value,
            "quality": point.provenance.quality.value,
        }

    def series(
        self,
        metric: str,
        limit: int = 30,
        start_day: str | None = None,
        end_day: str | None = None,
    ) -> dict[str, Any]:
        pts = self._window(metric, start_day, end_day, limit=limit)
        return {
            "metric": metric,
            "points": [
                {
                    "value": p.value,
                    "day": p.day,
                    "observed_at": p.observed_at,
                    "source": p.provenance.source.value,
                }
                for p in pts
            ],
            "limitation": "Local store only; may be incomplete",
        }

    def _window(
        self, metric: str, start_day: str | None, end_day: str | None, *, limit: int = 1000
    ) -> list[Any]:
        """Points in an inclusive range of local days."""
        start = _local_midnight(start_day) if start_day else None
        end = _local_midnight(end_day, plus_days=1) - 0.001 if end_day else None
        return self.metrics.series(metric, start=start, end=end, limit=limit)

    def compare_baseline(self, metric: str) -> dict[str, Any]:
        pts = self.metrics.series(metric, limit=30)
        if len(pts) < 2:
            return {"metric": metric, "limitation": "Insufficient history for baseline"}
        latest = pts[-1]
        base = sum(p.value for p in pts[:-1]) / (len(pts) - 1)
        delta_pct = ((latest.value - base) / base) * 100 if base else None
        return {
            "metric": metric,
            "latest": latest.value,
            "baseline": round(base, 2),
            "delta_pct": round(delta_pct, 2) if delta_pct is not None else None,
            "source": latest.provenance.source.value,
            "as_of": latest.day or latest.observed_at,
        }

    def summarize_range(
        self, metric: str, start_day: str | None = None, end_day: str | None = None
    ) -> dict[str, Any]:
        pts = self._window(metric, start_day, end_day)
        out: dict[str, Any] = {"metric": metric, "start_day": start_day, "end_day": end_day}
        if not pts:
            return {**out, "count": 0, "limitation": "No points"}
        vals = [p.value for p in pts]
        return {
            **out,
            "count": len(vals),
            "min": round(min(vals), 2),
            "max": round(max(vals), 2),
            "avg": round(sum(vals) / len(vals), 2),
            "first": vals[0],
            "last": vals[-1],
            "from": pts[0].day,
            "to": pts[-1].day,
            "sources": sorted({p.provenance.source.value for p in pts}),
        }

    def compare_to_previous(self, metric: str, start_day: str, end_day: str) -> dict[str, Any]:
        """A period against the equally long one just before it."""
        start, end = date.fromisoformat(start_day), date.fromisoformat(end_day)
        length = (end - start).days + 1
        prior_end = start - timedelta(days=1)
        prior_start = start - timedelta(days=length)
        now = self.summarize_range(metric, start_day, end_day)
        before = self.summarize_range(metric, prior_start.isoformat(), prior_end.isoformat())
        change = None
        if now["count"] and before["count"]:
            change = round(now["avg"] - before["avg"], 2)
        return {"metric": metric, "period": now, "previous": before, "avg_change": change}

    def data_inventory(self) -> dict[str, Any]:
        """Which metrics exist, how recent they are and where they came from."""
        items = []
        for metric in self.metrics.list_metrics():
            latest = self.latest(metric)
            items.append({k: latest.get(k) for k in ("metric", "day", "source")})
        return {"metrics": items}

    def before_readiness_drop(self) -> dict[str, Any]:
        """What differed between the last journal entry and the one before readiness fell."""
        rank = {"low": 0, "moderate": 1, "high": 2}
        logs = [h for h in self.memory.recent(60) if h.intake]
        for after, before in zip(logs, logs[1:]):
            new = rank.get(str(after.intake.get("subjective_readiness")).lower())
            old = rank.get(str(before.intake.get("subjective_readiness")).lower())
            if new is None or old is None or new >= old:
                continue
            changes = []
            for label, read in (
                ("sleep hours", lambda i: (i.get("sleep") or {}).get("hours")),
                ("sleep quality", lambda i: (i.get("sleep") or {}).get("quality")),
                ("worst soreness", lambda i: max(
                    (s.get("severity") or 0 for s in i.get("soreness") or []), default=0)),
                ("meals logged", lambda i: len(i.get("meals") or [])),
            ):
                a, b = read(before.intake), read(after.intake)
                if a != b and a is not None and b is not None:
                    changes.append({"what": label, "before": a, "after": b})
            return {
                "found": True,
                "from": before.intake["subjective_readiness"],
                "to": after.intake["subjective_readiness"],
                "before_day": _local_day(before.timestamp),
                "drop_day": _local_day(after.timestamp),
                "changes": changes,
                "record_ids": [before.log_id, after.log_id],
                "source": "journal",
                "limitation": "Two journal entries compared; this does not show a cause.",
            }
        return {"found": False, "limitation": "No drop in readiness in the last 60 entries."}

    def parse_date(self, text: str) -> dict[str, Any]:
        from backend.tools.dates import parse_date_range

        return parse_date_range(text)

    def body_composition(self) -> dict[str, Any]:
        weight = self.metrics.latest("weight_kg")
        fat = self.metrics.latest("body_fat_pct")
        if weight is None and fat is None:
            return {"limitation": "No body composition metrics stored"}
        return {
            "weight_kg": None
            if weight is None
            else {
                "value": weight.value,
                "day": weight.day,
                "source": weight.provenance.source.value,
            },
            "body_fat_pct": None
            if fat is None
            else {
                "value": fat.value,
                "day": fat.day,
                "source": fat.provenance.source.value,
            },
        }

    def calendar_context(self) -> dict[str, Any]:
        from backend.connectors.calendar_signals import summarize_calendar_signals

        events = []
        for pt in self.metrics.series("calendar_event", limit=40):
            events.append(pt.meta or {"value": pt.value, "observed_at": pt.observed_at})
        return summarize_calendar_signals(events)

    def correlate(self, metric_a: str, metric_b: str) -> dict[str, Any]:
        from backend.patterns.correlations import correlate_metrics

        return correlate_metrics(metric_a, metric_b, metrics=self.metrics)

    def trend(self, metric: str) -> dict[str, Any]:
        from backend.patterns.trends import trend_direction

        return trend_direction(metric, metrics=self.metrics)

    def source_freshness(self) -> dict[str, Any]:
        return {
            "sources": [
                {
                    "source_id": s.source_id.value,
                    "enabled": s.enabled,
                    "last_success_at": s.last_success_at,
                    "stale": s.stale,
                    "last_error": s.last_error.model_dump() if s.last_error else None,
                }
                for s in self.sync.list_sources()
            ]
        }

    def trigger_sync(
        self,
        *,
        source_id: str | None = None,
        force: bool = False,
        channel: str = "chat",
    ) -> dict[str, Any]:
        """On-demand sync from chat / voice / UI-equivalent channels."""
        if source_id:
            result = self.sync.sync_one(source_id, force=force)
            results = [result]
        else:
            results = self.sync.sync_all(only_enabled=not force)
        return {
            "channel": channel,
            "results": [
                {
                    "source_id": r.source_id.value,
                    "success": r.success,
                    "detail": r.detail,
                    "error": r.error.model_dump() if r.error else None,
                    "record_count": r.record_count,
                }
                for r in results
            ],
            "stale": [s.source_id.value for s in self.sync.stale_sources()],
        }

    def active_alerts(self) -> dict[str, Any]:
        self.alerts.evaluate()
        return {"alerts": [a.model_dump() for a in self.alerts.active()]}

    def goal_progress(self) -> dict[str, Any]:
        out = []
        for g in self.goals.list():
            out.append(self.goals.evaluate(g.goal_id))
        for g in self.graph.list_goals() if self.graph else []:
            if not g.metric or g.target is None or g.status.value != "in_progress":
                continue
            latest = self.metrics.latest(g.metric)
            direction = g.direction.value if g.direction else None
            met = latest is not None and (
                (direction in {"decrease", "avoid"} and latest.value <= g.target)
                or (direction in {"increase", "achieve"} and latest.value >= g.target)
            )
            out.append(
                {
                    "goal": g.model_dump(mode="json"),
                    "possible_completion": met,
                    "evidence": latest.model_dump(mode="json") if latest else None,
                }
            )
        return {"goals": out}

    def search_conversations(self, query: str) -> dict[str, Any]:
        if self.chat_store is not None:
            hits = self.chat_store.search(query, limit=8)
            return {
                "query": query,
                "hits": hits,
                "source": "chat_store",
                "limitation": None,
            }
        # Fallback: intake memory until chat store is wired
        hits = self.memory.search(query, k=5)
        return {
            "query": query,
            "hits": [
                {"log_id": h.log_id, "content": h.content, "timestamp": h.timestamp}
                for h in hits
            ],
            "source": "intake_memory",
            "limitation": "Searches intake memory until chat history store lands",
        }

    def evidence(self, query: str) -> dict[str, Any]:
        hits = self.memory.search(query, k=5, dedupe=True)
        return {
            "history": [
                {
                    "record_id": h.log_id,
                    "content": h.content,
                    "provenance": h.provenance,
                    "score": h.score,
                }
                for h in hits
            ]
        }

    def dispatch(self, tool: str, **kwargs: Any) -> dict[str, Any]:
        mapping = {
            "list_metrics": self.list_metrics,
            "latest": self.latest,
            "series": self.series,
            "compare_baseline": self.compare_baseline,
            "summarize_range": self.summarize_range,
            "source_freshness": self.source_freshness,
            "active_alerts": self.active_alerts,
            "goal_progress": self.goal_progress,
            "search_conversations": self.search_conversations,
            "evidence": self.evidence,
            "parse_date": self.parse_date,
            "body_composition": self.body_composition,
            "calendar_context": self.calendar_context,
            "correlate": self.correlate,
            "trend": self.trend,
            "compare_to_previous": self.compare_to_previous,
            "data_inventory": self.data_inventory,
            "before_readiness_drop": self.before_readiness_drop,
        }
        if tool not in mapping:
            return {"error": f"Unknown tool {tool}", "available": sorted(mapping)}
        return mapping[tool](**kwargs)
