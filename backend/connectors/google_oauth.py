"""Google sign-in for Calendar and the Google Health API (both read-only).

Nothing here pretends to be connected: without GOOGLE_CLIENT_ID and
GOOGLE_CLIENT_SECRET the state is ``needs_credentials``, and data is only
fetched with a stored token. Expired tokens are refreshed on use.
"""

from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from typing import Any
from urllib import error, parse, request

from backend.connectors import google_health, token_store
from backend.health.store import HealthMetricsStore

GOOGLE_AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
GOOGLE_TOKEN_URL = "https://oauth2.googleapis.com/token"
GOOGLE_REVOKE_URL = "https://oauth2.googleapis.com/revoke"

SOURCE_CALENDAR = "google_calendar"
SOURCE_HEALTH = "google_health"

CALENDAR_SCOPES = "https://www.googleapis.com/auth/calendar.readonly"
HEALTH_SCOPES = " ".join(
    [
        "https://www.googleapis.com/auth/googlehealth.activity_and_fitness.readonly",
        "https://www.googleapis.com/auth/googlehealth.health_metrics_and_measurements.readonly",
        "https://www.googleapis.com/auth/googlehealth.sleep.readonly",
    ]
)


def _client_id() -> str:
    return (
        os.environ.get("GOOGLE_CLIENT_ID")
        or os.environ.get("AEGIS_GOOGLE_CLIENT_ID")
        or ""
    ).strip()


def _client_secret() -> str:
    return (
        os.environ.get("GOOGLE_CLIENT_SECRET")
        or os.environ.get("AEGIS_GOOGLE_CLIENT_SECRET")
        or ""
    ).strip()


def credentials_present() -> bool:
    return bool(_client_id() and _client_secret())


def redirect_uri_for(source: str) -> str:
    if source == SOURCE_CALENDAR:
        return (
            os.environ.get("GOOGLE_CALENDAR_REDIRECT_URI")
            or os.environ.get("AEGIS_GOOGLE_CALENDAR_REDIRECT_URI")
            or "http://127.0.0.1:8000/api/google/calendar/callback"
        ).strip()
    return (
        os.environ.get("GOOGLE_HEALTH_REDIRECT_URI")
        or os.environ.get("AEGIS_GOOGLE_HEALTH_REDIRECT_URI")
        or "http://127.0.0.1:8000/api/google/health/callback"
    ).strip()


def scopes_for(source: str) -> str:
    return CALENDAR_SCOPES if source == SOURCE_CALENDAR else HEALTH_SCOPES


def auth_url(source: str) -> str | None:
    """Start a sign-in: every call creates a new single-use state."""
    if not credentials_present():
        return None
    if source not in {SOURCE_CALENDAR, SOURCE_HEALTH}:
        return None
    params = {
        "response_type": "code",
        "client_id": _client_id(),
        "redirect_uri": redirect_uri_for(source),
        "scope": scopes_for(source),
        "access_type": "offline",
        "prompt": "consent",
        "state": token_store.new_state(source),
    }
    return f"{GOOGLE_AUTH_URL}?{parse.urlencode(params)}"


def status(source: str) -> dict[str, Any]:
    """Honest Google connector status for calendar or health."""
    label = "Google Calendar" if source == SOURCE_CALENDAR else "Google Health API"
    primary = source == SOURCE_HEALTH
    if not credentials_present():
        return {
            "source": source,
            "label": label,
            "authenticated": False,
            "integration_state": "needs_credentials",
            "live_oauth": False,
            "primary_metric_path": primary,
            "auth_url": None,
            "scopes": scopes_for(source),
            "detail": (
                f"Set GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET to enable {label} OAuth. "
                + (
                    "Takeout ZIP remains the primary offline metric path."
                    if primary
                    else "Fixture calendar events remain available."
                )
            ),
            "fixture_available": True,
        }
    token = token_store.get_token(source)
    if not token:
        return {
            "source": source,
            "label": label,
            "authenticated": False,
            "integration_state": "configured",
            "live_oauth": True,
            "primary_metric_path": primary,
            "auth_url": None,
            "scopes": scopes_for(source),
            "detail": "Credentials present. Not signed in yet.",
            "fixture_available": True,
        }
    # An expired access token is routine as long as we can refresh it.
    expired = bool(token.get("expired")) and not token.get("refresh_token")
    return {
        "source": source,
        "label": label,
        "authenticated": not expired,
        "integration_state": "connected" if not expired else "token_expired",
        "live_oauth": True,
        "primary_metric_path": primary,
        "auth_url": None,
        "scopes": token.get("scopes") or scopes_for(source),
        "expires_at": datetime.fromtimestamp(
            token["expires_at"], tz=timezone.utc
        ).isoformat(),
        "detail": (
            f"Signed in to {label}."
            if not expired
            else "Token expired. Sign in again."
        ),
        "fixture_available": True,
    }


def _http_json(
    method: str, url: str, *, data: bytes | None = None, headers: dict[str, str] | None = None
) -> dict[str, Any]:
    """The only place this module touches the network."""
    req = request.Request(
        url, data=data, headers={"User-Agent": "aegis-local", **(headers or {})}, method=method
    )
    with request.urlopen(req, timeout=15) as resp:
        return json.loads(resp.read().decode() or "{}")


def _token_request(fields: dict[str, str]) -> dict[str, Any]:
    fields = {**fields, "client_id": _client_id(), "client_secret": _client_secret()}
    return _http_json(
        "POST",
        GOOGLE_TOKEN_URL,
        data=parse.urlencode(fields).encode(),
        headers={"Content-Type": "application/x-www-form-urlencoded"},
    )


def exchange_code(source: str, code: str, state: str) -> dict[str, Any]:
    if source not in {SOURCE_CALENDAR, SOURCE_HEALTH}:
        return {"ok": False, "detail": f"Unknown Google source: {source}"}
    if not credentials_present():
        return {"ok": False, "detail": "Google OAuth not configured (missing credentials)."}
    if not token_store.consume_state(source, state):
        return {"ok": False, "detail": "This sign-in link is unknown or expired. Start again."}
    if not code.strip():
        return {"ok": False, "detail": "Authorization code required."}
    try:
        payload = _token_request(
            {
                "grant_type": "authorization_code",
                "code": code,
                "redirect_uri": redirect_uri_for(source),
            }
        )
        access = payload["access_token"]
    except (OSError, ValueError, KeyError) as exc:
        return {"ok": False, "detail": f"Token exchange failed: {type(exc).__name__}: {exc}"}
    stored = token_store.store_token(
        source,
        access,
        payload.get("refresh_token") or "",
        int(payload.get("expires_in") or 3600),
        scopes=payload.get("scope") or scopes_for(source),
    )
    if not stored.get("stored"):
        return {"ok": False, "detail": stored.get("detail")}
    return {"ok": True, "source": source, "expires_at": stored.get("expires_at")}


def access_token(source: str) -> str | None:
    """A working access token, refreshed if needed, or None if sign-in is required."""
    tok = token_store.get_token(source)
    if not tok:
        return None
    if not tok["expired"]:
        return tok["access_token"]
    if not tok["refresh_token"] or not credentials_present():
        return None
    try:
        payload = _token_request(
            {"grant_type": "refresh_token", "refresh_token": tok["refresh_token"]}
        )
    except error.HTTPError as exc:
        if exc.code in {400, 401}:  # access was withdrawn at Google
            token_store.clear_token(source)
            return None
        raise
    token_store.store_token(
        source,
        payload["access_token"],
        payload.get("refresh_token") or tok["refresh_token"],
        int(payload.get("expires_in") or 3600),
        scopes=payload.get("scope") or tok["scopes"],
    )
    return payload["access_token"]


def revoke(source: str) -> dict[str, Any]:
    """Withdraw access at Google, then delete the local copy whatever Google says."""
    tok = token_store.get_token(source)
    remote = False
    if tok:
        try:
            _http_json(
                "POST",
                GOOGLE_REVOKE_URL,
                data=parse.urlencode(
                    {"token": tok["refresh_token"] or tok["access_token"]}
                ).encode(),
                headers={"Content-Type": "application/x-www-form-urlencoded"},
            )
            remote = True
        except (OSError, ValueError):
            pass
    out = token_store.clear_token(source)
    out["revoked_at_google"] = remote
    if tok and not remote:
        out["detail"] = (
            "Local token deleted, but Google could not be reached. "
            "Remove Aegis at https://myaccount.google.com/permissions to finish."
        )
    return out


def calendar_events_live(*, max_results: int = 10) -> dict[str, Any]:
    """Upcoming events from the primary calendar (read-only)."""
    try:
        token = access_token(SOURCE_CALENDAR)
        if token is None:
            return {
                "ok": False,
                "mode": "needs_token",
                "events": [],
                "detail": "No usable Google Calendar token — authorize or use fixture sync.",
            }
        params = parse.urlencode(
            {
                "maxResults": max(1, min(max_results, 250)),
                "singleEvents": "true",
                "orderBy": "startTime",
                "timeMin": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
            }
        )
        payload = _http_json(
            "GET",
            f"https://www.googleapis.com/calendar/v3/calendars/primary/events?{params}",
            headers={"Authorization": f"Bearer {token}"},
        )
    except (OSError, ValueError, KeyError) as exc:
        detail = f"{type(exc).__name__}: {exc}"
        return {"ok": False, "mode": "error", "events": [], "detail": detail}
    events = []
    for item in payload.get("items") or []:
        start, end = item.get("start") or {}, item.get("end") or {}
        events.append(
            {
                "id": item.get("id"),
                "name": item.get("summary") or "(untitled)",
                "location": item.get("location"),
                "description": item.get("description"),
                "start": start.get("dateTime") or start.get("date"),
                "end": end.get("dateTime") or end.get("date"),
                "all_day": "dateTime" not in start,
            }
        )
    return {
        "ok": True,
        "mode": "live",
        "events": events,
        "count": len(events),
        "write_access": False,
        "detail": "Live Google Calendar read-only pull.",
    }


def health_pull(store: HealthMetricsStore | None = None, *, days: int = 30) -> dict[str, Any]:
    """Copy recent days from the Google Health API into the local store."""
    st = status(SOURCE_HEALTH)
    if st["integration_state"] == "needs_credentials":
        return {
            "ok": False,
            "mode": "needs_credentials",
            "metrics": [],
            "written": 0,
            "detail": st["detail"],
            "fallback": "use_takeout_zip",
        }
    try:
        token = access_token(SOURCE_HEALTH)
    except (OSError, ValueError, KeyError) as exc:
        detail = f"Could not refresh the Google token: {type(exc).__name__}"
        return {"ok": False, "mode": "error", "metrics": [], "written": 0, "detail": detail}
    if token is None:
        return {
            "ok": False,
            "mode": "needs_token",
            "metrics": [],
            "written": 0,
            "detail": "Sign in to Google Health first.",
            "fallback": "use_takeout_zip",
        }

    def fetch(method: str, url: str, body: dict[str, Any] | None) -> dict[str, Any]:
        headers = {"Authorization": f"Bearer {token}"}
        data = None
        if body is not None:
            data = json.dumps(body).encode()
            headers["Content-Type"] = "application/json"
        return _http_json(method, url, data=data, headers=headers)

    result = google_health.pull(fetch, store or HealthMetricsStore(), days=days)
    ok = not result["all_failed"]
    detail = f"Read {result['written']} daily values from Google Health."
    if result["errors"]:
        detail += f" Could not read: {', '.join(sorted(result['errors']))}."
    return {"ok": ok, "mode": "live" if ok else "error", "detail": detail, **result}
