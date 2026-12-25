"""Who may talk to the API.

The server holds health data and has no user accounts, so:

* only loopback host names are answered by default. This also stops a web page
  from reaching the API through DNS rebinding;
* requests sent by another website are refused;
* any other host name must be listed in AEGIS_ALLOWED_HOSTS and needs
  AEGIS_API_TOKEN, sent as a bearer token or exchanged for a session cookie at
  POST /api/session. Setting the token also requires it on loopback.
"""

from __future__ import annotations

import hashlib
import hmac
import ipaddress
from urllib.parse import urlsplit

from fastapi import Request
from fastapi.responses import JSONResponse, Response

from backend.config import get_settings

COOKIE = "aegis_session"
LOOPBACK = {"127.0.0.1", "localhost", "::1"}

# Google redirects the browser here from another site, so the strict cookie is
# not sent. These routes check a single-use OAuth state instead.
_STATE_CHECKED = {"/api/google/calendar/callback", "/api/google/health/callback"}


def _hostname(netloc: str) -> str:
    try:
        return (urlsplit(f"//{netloc}").hostname or "").lower()
    except ValueError:
        return ""


def _remote_peer(request: Request) -> bool:
    """True when the connection itself comes from another machine."""
    try:
        return not ipaddress.ip_address(request.client.host if request.client else "").is_loopback
    except ValueError:  # no network address, e.g. a Unix socket
        return False


def _session_value(token: str) -> str:
    return hmac.new(token.encode(), b"aegis-session", hashlib.sha256).hexdigest()


def _authorized(request: Request, token: str) -> bool:
    scheme, _, sent = request.headers.get("authorization", "").partition(" ")
    if scheme.lower() == "bearer" and hmac.compare_digest(sent.encode(), token.encode()):
        return True
    cookie = request.cookies.get(COOKIE, "")
    return hmac.compare_digest(cookie.encode(), _session_value(token).encode())


def _deny(status: int, detail: str) -> JSONResponse:
    return JSONResponse({"detail": detail}, status_code=status)


async def guard(request: Request, call_next) -> Response:
    settings = get_settings()
    token = settings.aegis_api_token.strip()
    host = request.headers.get("host", "")
    name = _hostname(host)
    allowed = {h.strip().lower() for h in settings.aegis_allowed_hosts.split(",") if h.strip()}
    local = name in LOOPBACK

    if not local and name not in allowed:
        return _deny(403, "Host not allowed. Add it to AEGIS_ALLOWED_HOSTS.")

    origin = request.headers.get("origin")
    if origin and urlsplit(origin).netloc.lower() != host.lower():
        return _deny(403, "Requests from other sites are not allowed.")
    if request.method not in {"GET", "HEAD"} and request.headers.get("sec-fetch-site") in {
        "cross-site",
        "same-site",
    }:
        return _deny(403, "Requests from other sites are not allowed.")

    path = request.url.path
    if path.startswith("/api/") and path != "/api/session" and path not in _STATE_CHECKED:
        # The Host header is chosen by the sender, so also check the connection.
        if not token and (not local or _remote_peer(request)):
            return _deny(403, "Set AEGIS_API_TOKEN before using Aegis from another device.")
        if token and not _authorized(request, token):
            return _deny(401, "Access token required.")
    return await call_next(request)


def open_session(request: Request, response: Response, supplied: str) -> bool:
    """Swap the access token for an HttpOnly cookie the page cannot read."""
    token = get_settings().aegis_api_token.strip()
    if not token or not hmac.compare_digest(supplied.encode(), token.encode()):
        return False
    https = request.headers.get("x-forwarded-proto", request.url.scheme) == "https"
    response.set_cookie(
        COOKIE,
        _session_value(token),
        max_age=30 * 24 * 3600,
        httponly=True,
        samesite="strict",
        secure=https,
    )
    return True
