"""Access control for the local dashboard.

The dashboard binds to 127.0.0.1, but a web page open in the same browser can still send requests to localhost
(CSRF) or reach it through a rebinding hostname (DNS rebinding). Three layers stop that:

1. Host check: only requests addressed to localhost (or a host listed in `dashboard_allowed_hosts`) are served.
2. Session cookie: loading the dashboard page sets an HttpOnly, SameSite=Strict cookie holding a random secret
   (kept in data/.dashboard_secret, mode 0600). Every /api and /receipts request must carry it; browsers never
   attach a SameSite=Strict cookie to a request started by another site.
3. Mutations (POST/PUT/PATCH/DELETE) also need the `X-InternPilot: 1` header. Browsers only send a custom header
   cross-origin after a CORS preflight, and this server never answers one, so a foreign page cannot forge them.
"""
from __future__ import annotations

import hmac
import os
import secrets
from pathlib import Path
from typing import Any

from starlette.requests import Request
from starlette.responses import JSONResponse, Response

COOKIE = "ip_session"
CSRF_HEADER = "x-internpilot"
LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1", "[::1]"}
OPEN_PATHS = {"/api/health"}
MUTATING = {"POST", "PUT", "PATCH", "DELETE"}


def load_secret(data_dir: Path) -> str:
    p = Path(data_dir) / ".dashboard_secret"
    try:
        s = p.read_text().strip()
        if len(s) >= 32:
            return s
    except OSError:
        pass
    s = secrets.token_urlsafe(32)
    p.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(p, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(s)
    return s


def set_session_cookie(resp: Response, secret: str) -> Response:
    resp.set_cookie(COOKIE, secret, httponly=True, samesite="strict", path="/")
    return resp


SECURITY_HEADERS = [
    (b"x-content-type-options", b"nosniff"),
    (b"x-frame-options", b"DENY"),
    (b"referrer-policy", b"no-referrer"),
    (b"content-security-policy",
     b"default-src 'self'; img-src 'self' data: blob:; style-src 'self' 'unsafe-inline'; connect-src 'self'; "
     b"frame-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'"),
]


class DashboardGuard:
    """Plain ASGI middleware (streams Server-Sent Events without buffering)."""

    def __init__(self, app: Any, secret: str, allowed_hosts: set[str]) -> None:
        self.app = app
        self.secret = secret
        self.hosts = LOCAL_HOSTS | {h.lower() for h in allowed_hosts}

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        request = Request(scope)
        host = (request.headers.get("host") or "").lower()
        hostname = host.split("]")[0] + "]" if host.startswith("[") else host.rsplit(":", 1)[0]
        denied: JSONResponse | None = None
        if hostname not in self.hosts:
            denied = JSONResponse({"detail": "host not allowed"}, status_code=400)
        else:
            path = request.url.path
            protected = (path.startswith("/api/") or path.startswith("/receipts/")) and path not in OPEN_PATHS
            if protected:
                if not hmac.compare_digest(request.cookies.get(COOKIE, ""), self.secret):
                    denied = JSONResponse({"detail": "open the dashboard page to start a session"}, status_code=401)
                elif request.method in MUTATING:
                    origin = request.headers.get("origin")
                    if request.headers.get(CSRF_HEADER) != "1":
                        denied = JSONResponse({"detail": "missing X-InternPilot header"}, status_code=403)
                    elif origin and origin.split("://", 1)[-1].lower() != host:
                        denied = JSONResponse({"detail": "cross-origin request refused"}, status_code=403)
        if denied is not None:
            return await denied(scope, receive, send)

        async def send_with_headers(message: Any) -> None:
            if message["type"] == "http.response.start":
                have = {k.lower() for k, _ in message.get("headers", [])}
                message.setdefault("headers", [])
                message["headers"] = list(message["headers"]) + [h for h in SECURITY_HEADERS if h[0] not in have]
            await send(message)

        return await self.app(scope, receive, send_with_headers)
