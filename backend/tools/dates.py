"""Optional natural-language date parsing for tool ranges."""

from __future__ import annotations

import re
from datetime import date, datetime, timedelta
from typing import Any


_WORDS = {"a": 1, "one": 1, "two": 2, "three": 3, "four": 4, "six": 6, "couple of": 2}
_SPAN_DAYS = {"day": 1, "week": 7, "month": 30, "year": 365}
_SPAN_RE = re.compile(
    r"\b(?:last|past|previous)\s+(?:(\d+|" + "|".join(_WORDS) + r")\s+)?(day|week|month|year)s?\b"
)


def _named_period(text: str, today: date) -> tuple[date, date] | None:
    """Find a period such as "this month" or "last two weeks" anywhere in the text."""
    if re.search(r"\byesterday\b", text):
        return today - timedelta(days=1), today - timedelta(days=1)
    if re.search(r"\bthis week\b", text):
        return today - timedelta(days=today.weekday()), today
    if re.search(r"\bthis month\b", text):
        return today.replace(day=1), today
    if re.search(r"\bthis year\b", text):
        return today.replace(month=1, day=1), today
    m = _SPAN_RE.search(text)
    if m:
        count = m.group(1) or "1"
        n = int(count) if count.isdigit() else _WORDS[count]
        n = max(1, min(n * _SPAN_DAYS[m.group(2)], 3650))
        return today - timedelta(days=n - 1), today
    if re.search(r"\btoday\b", text):
        return today, today
    return None


def parse_date_range(text: str, *, today: date | None = None) -> dict[str, Any]:
    """Parse simple NL date phrases. Uses dateparser if installed, else heuristics.

    Returns {ok, start, end, method, limitation?}.
    """
    today = today or date.today()
    raw = (text or "").strip().lower()
    if not raw:
        return {"ok": False, "limitation": "Empty date text"}

    named = _named_period(raw, today)
    if named:
        return {
            "ok": True,
            "start": named[0].isoformat(),
            "end": named[1].isoformat(),
            "method": "heuristic",
        }

    # Try optional dateparser
    try:
        import dateparser  # type: ignore

        settings = {"PREFER_DATES_FROM": "past", "RETURN_AS_TIMEZONE_AWARE": False}
        # range patterns
        if " to " in raw or " through " in raw or "–" in raw or "—" in raw:
            sep = " to " if " to " in raw else (" through " if " through " in raw else None)
            if sep:
                left, right = raw.split(sep, 1)
            else:
                left, right = raw.replace("—", "–").split("–", 1)
            d1 = dateparser.parse(left.strip(), settings=settings)
            d2 = dateparser.parse(right.strip(), settings=settings)
            if d1 and d2:
                return {
                    "ok": True,
                    "start": d1.date().isoformat(),
                    "end": d2.date().isoformat(),
                    "method": "dateparser",
                }
        dt = dateparser.parse(raw, settings=settings)
        if dt:
            d = dt.date()
            return {
                "ok": True,
                "start": d.isoformat(),
                "end": d.isoformat(),
                "method": "dateparser",
            }
    except ImportError:
        pass

    # ISO date
    try:
        d = datetime.strptime(raw[:10], "%Y-%m-%d").date()
        return {"ok": True, "start": d.isoformat(), "end": d.isoformat(), "method": "iso"}
    except ValueError:
        pass

    return {
        "ok": False,
        "limitation": "Could not parse date; use YYYY-MM-DD / today / last 7 days.",
        "method": "none",
    }
