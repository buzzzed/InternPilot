"""Access control for the local dashboard.

The dashboard binds to 127.0.0.1, but a web page open in the same browser can still send requests to localhost
(CSRF) or reach it through a rebinding hostname (DNS rebinding). Three layers stop that:

1. Host check: only requests addressed to localhost (or a host listed in `dashboard_allowed_hosts`) are served.
2. Session cookie: loading the dashboard page sets an HttpOnly, SameSite=Strict cookie holding a random secret
   (kept in data/.dashboard_secret, mode 0600). Every /api and /receipts request must carry it; browsers never
   attach a SameSite=Strict cookie to a request started by another site.
3. Mutations (POST/PUT/PATCH/DELETE) also need the `X-InternPilot: 1` header. Browsers only send a custom header
   cross-origin after a CORS preflight, and this server never answers one, so a foreign page cannot forge them.

The Chrome extension has no cookie. It sends `Authorization: Bearer <token>` (data/.extension_token, mode 0600,
handed to it by the native messaging host, which Chrome lets only this extension start). A request carrying the
token is refused if it names any other origin, and the token opens only EXTENSION_PATHS: the toolbar summary,
pause/resume/discover, and the side panel's job list, Apply, posting import, company logos and Outreach. It never reaches
settings, the profile, answers, or application records. A web page cannot attach the header without a CORS preflight, which is never answered.
"""
from __future__ import annotations

import hmac
import os
import secrets
from pathlib import Path
from typing import Any

from starlette.requests import Request
from starlette.responses import JSONResponse, RedirectResponse, Response

COOKIE = "ip_session"
CSRF_HEADER = "x-internpilot"
GATEWAY_HEADER = "x-internpilot-gateway"  # set only by the multi-user gateway; stripped from every client request
LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1", "[::1]"}
OPEN_PATHS = {"/api/health", "/login", "/setup", "/favicon.svg"}
PUBLIC_PREFIXES = ("/assets/",)  # the app's static bundle: no personal data in it
MUTATING = {"POST", "PUT", "PATCH", "DELETE"}
# Fixed by the public key in extension/manifest.json ("key"); tests check the two agree.
EXTENSION_ID = "amjjnamlgpmgmliiafjojgdlaobcagdo"
EXTENSION_ORIGIN = f"chrome-extension://{EXTENSION_ID}"
EXTENSION_PATHS = {("GET", "/api/summary"), ("POST", "/api/ext/control"), ("GET", "/api/ext/jobs"),
                   ("POST", "/api/ext/apply"), ("POST", "/api/ext/apply/cancel"),
                   ("POST", "/api/ext/import"), ("GET", "/api/logos"),
                   ("POST", "/api/ext/auto-submit"), ("GET", "/api/ext/attention"), ("POST", "/api/ext/verify")}
EXTENSION_PREFIXES = {("GET", "/api/logos/")}  # the logo images themselves
# Outreach in the side panel: find and verify recruiters, write the messages you pick, copy and open, the record.
EXTENSION_PATHS |= {("GET", "/api/ext/outreach"), ("GET", "/api/ext/outreach/companies"),
                    ("POST", "/api/ext/outreach/find"), ("POST", "/api/ext/outreach/draft"),
                    ("GET", "/api/ext/outreach/history")}
EXTENSION_PREFIXES |= {("POST", "/api/ext/outreach/messages/"), ("PUT", "/api/ext/outreach/messages/"),
                       ("POST", "/api/ext/outreach/recruiters/")}


def load_secret(data_dir: Path, name: str = ".dashboard_secret") -> str:
    p = Path(data_dir) / name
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
    (b"referrer-policy", b"same-origin"),  # never sent to other sites; same-site forms keep their Origin
    (b"content-security-policy",
     b"default-src 'self'; img-src 'self' data: blob:; style-src 'self' 'unsafe-inline'; connect-src 'self'; "
     b"frame-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'"),
]


HSTS = [(b"strict-transport-security", b"max-age=31536000; includeSubDomains")]


class DashboardGuard:
    """Plain ASGI middleware (streams Server-Sent Events without buffering)."""

    def __init__(self, app: Any, secret: str, allowed_hosts: set[str], extension_token: str | None = None,
                 auth: Any = None, gateway_secret: str | None = None) -> None:
        self.app = app
        self.secret = secret
        self.extension_token = extension_token
        self.auth = auth  # CloudAuth when the dashboard is on the internet: sessions come only from signing in
        # Multi-user beta: this process is one user's agent behind the gateway (internpilot/gateway). Only requests
        # the gateway forwards (its per-process secret in GATEWAY_HEADER, over loopback) are signed in; the
        # gateway has already checked the person's session and that this is their own agent.
        self.gateway_secret = gateway_secret or None
        self.hosts = LOCAL_HOSTS | {h.lower() for h in allowed_hosts}
        if auth is not None:
            self.hosts.add(auth.hostname)

    def _from_gateway(self, request: Request) -> bool:
        if not self.gateway_secret:
            return False
        client = (request.scope.get("client") or ("",))[0]
        token = request.headers.get(GATEWAY_HEADER, "")
        return client in LOCAL_HOSTS and bool(token) and hmac.compare_digest(token, self.gateway_secret)

    def _signed_in(self, request: Request) -> bool:
        if self.gateway_secret:
            return self._from_gateway(request)
        token = request.cookies.get(COOKIE, "")
        if self.auth is not None:
            return self.auth.check(token)
        return hmac.compare_digest(token, self.secret)

    def _client_ip(self, scope: Any) -> str:
        return (scope.get("client") or ("?",))[0]

    def _extension(self, request: Request) -> JSONResponse | None:
        """None when the request is a valid extension request; a refusal otherwise."""
        token = request.headers.get("authorization", "").removeprefix("Bearer ").strip()
        if not self.extension_token or not hmac.compare_digest(token, self.extension_token):
            return JSONResponse({"detail": "invalid extension token"}, status_code=401)
        # Chrome omits Origin on an extension's GET requests and sends chrome-extension://<id> on others. Any
        # other origin (a web page, another extension) is refused even with the right token.
        origin = request.headers.get("origin")
        if origin is not None and origin != EXTENSION_ORIGIN:
            return JSONResponse({"detail": "token accepted only from the InternPilot extension"}, status_code=403)
        m, path = request.method, request.url.path
        if (m, path) not in EXTENSION_PATHS and not any(m == pm and path.startswith(pp) and ".." not in path
                                                        for pm, pp in EXTENSION_PREFIXES):
            return JSONResponse({"detail": "not available to the extension"}, status_code=403)
        return None

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        if scope["type"] == "websocket":
            return await self._websocket(scope, receive, send)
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
            page = not protected and path not in OPEN_PATHS and not any(path.startswith(p) for p in PUBLIC_PREFIXES)
            if self.gateway_secret and not self._from_gateway(request) and path != "/api/health":
                # Behind the gateway nothing else may talk to this process: not the extension, not a local page.
                denied = JSONResponse({"detail": "sign in again"}, status_code=401)
            elif protected and request.headers.get("authorization"):
                denied = self._extension(request)
            elif self.auth is not None and page and not self._signed_in(request):
                # On the internet every page but sign-in needs a session; the app's own pages send you there.
                denied = RedirectResponse("/login", status_code=303)  # type: ignore[assignment]
            elif protected:
                if not self._signed_in(request):
                    denied = JSONResponse({"detail": "sign in again" if self.auth is not None else
                                           "open the dashboard page to start a session"}, status_code=401)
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
                extra = SECURITY_HEADERS + (HSTS if self.auth is not None and self.auth.secure else [])
                message["headers"] = list(message["headers"]) + [h for h in extra if h[0] not in have]
            await send(message)

        return await self.app(scope, receive, send_with_headers)

    async def _websocket(self, scope: Any, receive: Any, send: Any) -> None:
        """Live streams (the remote browser view) need the signed-in session and this site's own origin."""
        from starlette.websockets import WebSocket

        ws = WebSocket(scope, receive, send)
        host = (ws.headers.get("host") or "").lower()
        hostname = host.split("]")[0] + "]" if host.startswith("[") else host.rsplit(":", 1)[0]
        origin = (ws.headers.get("origin") or "").lower()
        same_origin = origin.split("://", 1)[-1] == host if origin else False
        if hostname not in self.hosts or not same_origin or not self._signed_in(ws):  # type: ignore[arg-type]
            await ws.close(code=4401)
            return
        await self.app(scope, receive, send)
