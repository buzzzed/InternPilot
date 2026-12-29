"""The gateway's web server: the only process the internet reaches (through Caddy).

    /gw/*            accounts, the signed-in person's account settings, feedback, and (administrators) the beta admin
    /api/*, /receipts/*, /api/remote/*/ws   forwarded to the signed-in person's own agent, nobody else's
    everything else  the web app (one bundle; it asks /gw/me who is signed in)
"""
from __future__ import annotations

import asyncio
import io
import json
import logging
import os
import shutil
import sys
import time
import zipfile
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import httpx
from fastapi import FastAPI, Request, WebSocket
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, PlainTextResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from sqlalchemy import delete, desc, func, insert, select, update
from starlette.background import BackgroundTask
from starlette.websockets import WebSocketDisconnect

from ..dashboard.security import GATEWAY_HEADER
from . import billing, crypto, meta, plans
from .accounts import TERMS_VERSION, WAITLIST_FIELDS, Accounts, AuthError, Session
from .cells import CellManager
from .cells import _ro_db as cells_ro_db
from .mailer import Mailer
from .store import (
    DEFAULTS,
    Store,
    audit,
    feedback,
    invitations,
    outbox,
    redemptions,
    security_events,
    sessions,
    tokens,
    users,
    waitlist,
)

log = logging.getLogger(__name__)
DIST = Path(__file__).resolve().parent.parent / "dashboard" / "static" / "dist"
SAFE = {"GET", "HEAD", "OPTIONS"}
FEEDBACK_KINDS = {"bug", "inaccurate_answer", "improvement", "broken_listing", "application_failure", "general"}
HOP = {"connection", "keep-alive", "proxy-authenticate", "proxy-authorization", "te", "trailers",
       "transfer-encoding", "upgrade", "content-length", "host"}
# Never passed on to an agent: the person's cookie, a forged gateway secret, and forwarding headers (the agent
# must not take its client address from anything the browser can write).
DROP_UPSTREAM = {"cookie", GATEWAY_HEADER, "x-forwarded-for", "x-forwarded-host", "x-forwarded-proto",
                 "x-forwarded-port", "x-forwarded-prefix", "forwarded", "x-real-ip", "x-client-ip"}
CSP = ("default-src 'self'; img-src 'self' data: blob:; style-src 'self' 'unsafe-inline'; script-src 'self'; "
       "font-src 'self' data:; connect-src 'self' wss: ws:; frame-ancestors 'none'; base-uri 'none'; "
       "form-action 'self'; object-src 'none'")


# ------------------------------------------------------------------ request bodies
class LoginIn(BaseModel):
    email: str = Field(max_length=254)
    password: str = Field(max_length=256)
    code: str = Field("", max_length=20)


class InviteCheckIn(BaseModel):
    invite: str = Field(max_length=100)


class RegisterIn(BaseModel):
    invite: str = Field(max_length=100)
    email: str = Field(max_length=254)
    password: str = Field(max_length=256)
    name: str = Field("", max_length=80)
    accept_terms: bool = False


class EmailIn(BaseModel):
    email: str = Field(max_length=254)


class TokenIn(BaseModel):
    token: str = Field(max_length=100)


class ResetIn(BaseModel):
    token: str = Field(max_length=100)
    password: str = Field(max_length=256)


class WaitlistIn(BaseModel):
    email: str = Field(max_length=254)
    name: str = Field("", max_length=80)
    school: str = Field("", max_length=120)
    note: str = Field("", max_length=600)
    field: str = Field("", max_length=40)
    website: str = Field("", max_length=200)  # hidden from people; only form-filling bots put something here


class PasswordIn(BaseModel):
    current: str = Field(max_length=256)
    new: str = Field(max_length=256)


class PasswordOnlyIn(BaseModel):
    password: str = Field(max_length=256)


class CodeIn(BaseModel):
    code: str = Field(max_length=20)


class ConfirmIn(BaseModel):
    password: str = Field(max_length=256)
    confirm: str = Field("", max_length=40)


class AgentIn(BaseModel):
    authorized: bool


class NotifyIn(BaseModel):
    flight_report: bool


class CheckoutIn(BaseModel):
    plan: str = Field(max_length=40)


class FeedbackIn(BaseModel):
    kind: str = Field(max_length=40)
    message: str = Field(min_length=3, max_length=4000)
    page: str = Field("", max_length=200)
    job_id: str = Field("", max_length=80)
    include_context: bool = True


class InviteIn(BaseModel):
    email: str | None = Field(None, max_length=254)
    max_uses: int = 1
    days: int | None = None
    note: str = Field("", max_length=200)
    send_email: bool = False


class UserPatch(BaseModel):
    status: str | None = None
    email_verified: bool | None = None
    limits: dict[str, float] | None = None
    plan: str | None = None           # gateway/plans.py; provisional, never charges anyone


class FeedbackPatch(BaseModel):
    status: str | None = None
    admin_note: str | None = Field(None, max_length=2000)


class SetupIn(BaseModel):
    token: str = Field(max_length=100)
    email: str = Field(max_length=254)
    password: str = Field(max_length=256)
    name: str = Field("", max_length=80)


class SettingsPatch(BaseModel):
    values: dict[str, Any]


# ------------------------------------------------------------------ the app
def create_app(root: Path, master_key: str | None = None, public_url: str | None = None,
               start_background: bool = True) -> FastAPI:
    root = Path(root)
    master_key = master_key or os.environ.get("INTERNPILOT_SECRET_KEY", "")
    public_url = (public_url if public_url is not None else os.environ.get("INTERNPILOT_PUBLIC_URL", "")).rstrip("/")
    origin = public_url or ""
    secure = origin.startswith("https://")
    cookie = "__Host-ip_session" if secure else "ip_session"
    host = urlparse(origin).netloc.lower() if origin else ""

    store = Store(root / "gateway.db")
    keys = crypto.Keys(master_key)
    accounts = Accounts(store, keys, host or "InternPilot")
    mailer = Mailer(store)
    cells = CellManager(root, store, keys, public_url or None)
    from .health import Health, Monitor
    health = Health(root, store, cells, mailer)
    monitor = Monitor(health)
    from . import digest
    monitor.on_tick = lambda: digest.send_due(store, cells, mailer, cells_ro_db, public_url or "https://internpilot.dev")
    clients: dict[int, httpx.AsyncClient] = {}

    def http() -> httpx.AsyncClient:
        """One connection pool per event loop (the server has one; tests may run several)."""
        loop = id(asyncio.get_running_loop())
        if loop not in clients:
            clients[loop] = httpx.AsyncClient(timeout=httpx.Timeout(120, connect=5), follow_redirects=False)
        return clients[loop]

    @asynccontextmanager
    async def lifespan(app: FastAPI):  # noqa: ANN202
        if start_background:
            cells.start_background()
            monitor.start()
        yield
        monitor.stop()
        for cl in list(clients.values()):
            try:
                await cl.aclose()
            except RuntimeError:
                pass
        await asyncio.to_thread(cells.shutdown)

    app = FastAPI(title="InternPilot beta", docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
    app.state.store, app.state.accounts, app.state.cells, app.state.mailer = store, accounts, cells, mailer
    app.state.health, app.state.monitor = health, monitor

    def ip_of(request: Request) -> str:
        return (request.client.host if request.client else "") or ""

    def current(request: Request) -> Session | None:
        return accounts.session(request.cookies.get(cookie))

    def link(path: str) -> str:
        return f"{origin}{path}" if origin else path

    # ------------------------------------------------------------ middleware: headers, host, CSRF
    @app.middleware("http")
    async def guard(request: Request, call_next):  # noqa: ANN001, ANN202
        req_host = (request.headers.get("host") or "").lower()
        if host and req_host != host and request.url.path not in ("/gw/health", "/api/health"):  # health: container check
            return JSONResponse({"detail": "host not allowed"}, status_code=400)
        if request.method not in SAFE:
            o = request.headers.get("origin")
            site = request.headers.get("sec-fetch-site")
            if (o and origin and o.rstrip("/") != origin) or site == "cross-site":
                store.security("csrf_refused", ip_of(request), request.url.path[:80], {})
                return JSONResponse({"detail": "cross-origin request refused"}, status_code=403)
            if not o and not site and request.url.path.startswith(("/gw/", "/api/")):
                # A form or multipart post (what a foreign page can send without CORS) is refused; JSON and
                # bodiless requests are not something another site can forge without an Origin header.
                ct = request.headers.get("content-type", "")
                if ct and "application/json" not in ct and not request.url.path.startswith("/api/"):
                    return JSONResponse({"detail": "JSON requests only"}, status_code=415)
        resp = await call_next(request)
        h = resp.headers
        h.setdefault("Content-Security-Policy", CSP)
        h.setdefault("X-Content-Type-Options", "nosniff")
        h.setdefault("X-Frame-Options", "DENY")
        h.setdefault("Referrer-Policy", "same-origin")
        h.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=(), payment=()")
        h.setdefault("Cross-Origin-Opener-Policy", "same-origin")
        if secure:
            h.setdefault("Strict-Transport-Security", "max-age=31536000; includeSubDomains")
        if request.url.path.startswith(("/gw/", "/api/")):
            h.setdefault("Cache-Control", "no-store")
        return resp

    def err(e: AuthError) -> JSONResponse:
        return JSONResponse({"detail": str(e), "code": e.code}, status_code=e.status)

    def set_session(resp: Response, token: str) -> None:
        resp.set_cookie(cookie, token, max_age=30 * 86400, httponly=True, secure=secure, samesite="lax", path="/")

    def public_user(u: dict[str, Any], s: Session | None = None) -> dict[str, Any]:
        return {"id": u["id"], "email": u["email"], "name": u["name"] or "", "role": u["role"], "status": u["status"],
                "email_verified": bool(u["email_verified"]), "mfa": bool(u["totp_enabled"]),
                "agent_authorized": bool(u["agent_authorized"]), "created_at": u["created_at"],
                "terms_version": u["terms_version"], "mfa_session": bool(s.mfa) if s else None}

    def need_user(request: Request) -> Session:
        s = current(request)
        if not s:
            raise AuthError("Please sign in.", 401, "signed_out")
        return s

    def need_admin(request: Request) -> Session:
        s = need_user(request)
        if s.user["role"] != "admin":
            store.security("admin_refused", ip_of(request), s.user["id"], {"path": request.url.path[:80]})
            raise AuthError("Not found.", 404)
        if not s.user["totp_enabled"] or not s.mfa:
            raise AuthError("Set up your authenticator app to open the admin dashboard.", 403, "mfa_setup")
        return s

    def send_verify(u: dict[str, Any]) -> bool:
        token = accounts.verify_token(u["id"])
        return mailer.send(u["email"], "Confirm your email for InternPilot",
                           f"Hi{' ' + u['name'] if u['name'] else ''},\n\nConfirm this address for your InternPilot "
                           f"beta account:\n\n{link('/verify-email?token=' + token)}\n\nThe link works for 48 hours. If you "
                           "didn't create an account, ignore this email.\n")

    from . import signin
    signin.install(app, origin, accounts, current, ip_of, set_session, err)

    # ------------------------------------------------------------ public
    @app.get("/gw/health")
    def liveness():
        # The container's health check: the accounts database must answer, not just the process.
        try:
            store.get_kv("health_probe")
        except Exception:  # noqa: BLE001
            return JSONResponse({"ok": False}, status_code=503)
        return {"ok": True}

    @app.get("/gw/config")
    def gw_config():
        st = store.settings()
        return {"beta": True, "registration_enabled": bool(st["registration_enabled"]),
                "waitlist_enabled": bool(st["waitlist_enabled"]), "terms_version": TERMS_VERSION,
                "waitlist_fields": list(WAITLIST_FIELDS), "admin_mfa_required": True,
                "email_configured": mailer.configured, "setup_needed": store.one(
                    select(users.c.id).where(users.c.role == "admin")) is None}

    @app.get("/gw/me")
    def me(request: Request):
        s = current(request)
        if not s:
            return {"user": None}
        return {"user": public_user(s.user, s), "live_submissions": bool(store.setting("live_submissions")),
                "agents_enabled": bool(store.setting("agents_enabled"))}

    @app.get("/gw/me/notifications")
    def notifications(request: Request):
        try:
            s = need_user(request)
        except AuthError as e:
            return err(e)
        return {"flight_report": digest.enabled(store, s.user["id"]), "email_ready": mailer.configured,
                "send_hour_utc": digest.SEND_HOUR_UTC}

    @app.put("/gw/me/notifications")
    def set_notifications(body: NotifyIn, request: Request):
        try:
            s = need_user(request)
        except AuthError as e:
            return err(e)
        digest.set_enabled(store, s.user["id"], body.flight_report)
        store.audit(s.user["id"], "notifications", "", {"flight_report": body.flight_report}, ip_of(request))
        return {"flight_report": body.flight_report, "email_ready": mailer.configured,
                "send_hour_utc": digest.SEND_HOUR_UTC}

    @app.post("/gw/login")
    def login(body: LoginIn, request: Request):
        try:
            token, u = accounts.login(body.email, body.password, body.code, ip_of(request),
                                      request.headers.get("user-agent", ""))
        except AuthError as e:
            return err(e)
        resp = JSONResponse({"user": public_user(u)})
        set_session(resp, token)
        return resp

    @app.post("/gw/logout")
    def logout(request: Request, forget_browser: bool = False):
        accounts.sign_out(request.cookies.get(cookie))
        resp = JSONResponse({"ok": True})
        resp.delete_cookie(cookie, path="/", secure=secure, httponly=True, samesite="lax")
        if forget_browser:
            for name in ("__Host-ip_flow", "__Host-ip_google_device"):
                resp.delete_cookie(name, path="/", secure=True, httponly=True, samesite="lax")
        return resp

    @app.post("/gw/invite/check")
    def invite_check(body: InviteCheckIn, request: Request):
        try:
            return accounts.check_invitation(body.invite, ip_of(request))
        except AuthError as e:
            return err(e)

    @app.post("/gw/register")
    def register(body: RegisterIn, request: Request):
        try:
            u = accounts.register(body.invite, body.email, body.password, body.name, body.accept_terms, ip_of(request))
        except AuthError as e:
            return err(e)
        cells.provision(u["id"])
        if not u["email_verified"]:
            send_verify(u)
        token = accounts._new_session(u["id"], ip_of(request), request.headers.get("user-agent", ""), mfa=False)
        resp = JSONResponse({"user": public_user(u)})
        set_session(resp, token)
        return resp

    @app.post("/gw/verify")
    def verify(body: TokenIn, request: Request):
        try:
            accounts.verify(body.token, ip_of(request))
        except AuthError as e:
            return err(e)
        return {"ok": True}

    @app.post("/gw/verify/resend")
    def verify_resend(request: Request):
        try:
            s = need_user(request)
            accounts._limit("forgot", ip_of(request), s.user["email"])
        except AuthError as e:
            return err(e)
        if s.user["email_verified"]:
            return {"ok": True, "sent": False}
        return {"ok": True, "sent": send_verify(s.user)}

    @app.post("/gw/forgot")
    def forgot(body: EmailIn, request: Request):
        try:
            found = accounts.forgot(body.email, ip_of(request))
        except AuthError as e:
            return err(e)
        if found:
            u, token = found
            mailer.send(u["email"], "Reset your InternPilot password",
                        f"Someone asked to reset the password for this InternPilot beta account.\n\n"
                        f"{link('/reset?token=' + token)}\n\nThe link works for 30 minutes and once. If it wasn't "
                        "you, ignore this email: your password stays the same.\n")
        # The same answer whether or not the address has an account.
        return {"ok": True, "message": "If that address has an account, a reset link is on its way."}

    @app.post("/gw/reset")
    def reset(body: ResetIn, request: Request):
        try:
            accounts.reset(body.token, body.password, ip_of(request))
        except AuthError as e:
            return err(e)
        return {"ok": True}

    @app.post("/gw/waitlist")
    def join_waitlist(body: WaitlistIn, request: Request):
        try:
            accounts.join_waitlist(body.email, body.name, body.school, body.note, ip_of(request),
                                   field=body.field, trap=body.website)
        except AuthError as e:
            return err(e)
        return {"ok": True, "message": "Thanks. You're on the list; we'll email you if a place opens."}

    # ------------------------------------------------------------ the signed-in person's account
    def account_session(request: Request) -> Session:
        s = need_user(request)
        if s.google_workspace:
            raise AuthError("Unlock account settings first.", 403, "step_up")
        return s

    @app.get("/gw/account/sessions")
    def my_sessions(request: Request):
        try:
            s = account_session(request)
        except AuthError as e:
            return err(e)
        return accounts.list_sessions(s.user["id"], s.id)

    @app.delete("/gw/account/sessions/{short_id}")
    def revoke_my_session(short_id: str, request: Request):
        try:
            s = account_session(request)
        except AuthError as e:
            return err(e)
        ok = accounts.revoke_session(s.user["id"], short_id)
        store.audit(s.user["id"], "session.revoked", s.user["id"], {}, ip_of(request))
        return {"ok": ok}

    @app.post("/gw/logout-all")
    def logout_all(request: Request):
        try:
            s = account_session(request)
        except AuthError as e:
            return err(e)
        n = accounts.revoke_all(s.user["id"], keep=s.id)
        store.audit(s.user["id"], "session.revoked_all", s.user["id"], {"count": n}, ip_of(request))
        return {"ok": True, "signed_out": n}

    @app.post("/gw/account/password")
    def change_password(body: PasswordIn, request: Request):
        try:
            s = account_session(request)
            accounts.change_password(s.user["id"], body.current, body.new, s.id, ip_of(request))
        except AuthError as e:
            return err(e)
        return {"ok": True}

    @app.post("/gw/account/mfa/begin")
    def mfa_begin(body: PasswordOnlyIn, request: Request):
        try:
            s = account_session(request)  # the password too: a stolen session cookie must not enrol its own authenticator
            return accounts.mfa_begin(s, body.password, ip_of(request))
        except AuthError as e:
            return err(e)

    @app.post("/gw/account/mfa/enable")
    def mfa_enable(body: CodeIn, request: Request):
        try:
            s = account_session(request)
            codes, token = accounts.mfa_enable(s, body.code, ip_of(request))
        except AuthError as e:
            return err(e)
        resp = JSONResponse({"ok": True, "recovery_codes": codes})
        set_session(resp, token)
        return resp

    @app.post("/gw/account/mfa/disable")
    def mfa_disable(body: ConfirmIn, request: Request):
        try:
            s = account_session(request)
            accounts.mfa_disable(s.user["id"], body.password, ip_of(request))
        except AuthError as e:
            return err(e)
        return {"ok": True}

    @app.post("/gw/account/agent")
    def agent_authorization(body: AgentIn, request: Request):
        """Revoke (or restore) the agent's permission to act for this person: a revoked agent stays paused."""
        try:
            s = account_session(request)
        except AuthError as e:
            return err(e)
        store.update_user(s.user["id"], agent_authorized=int(body.authorized))
        store.audit(s.user["id"], "agent.authorized" if body.authorized else "agent.revoked", s.user["id"], {},
                    ip_of(request))
        if s.user["role"] != "admin":
            cells.stop(s.user["id"], "authorization changed")
        return {"ok": True}

    @app.get("/gw/account/export")
    async def export(request: Request):
        try:
            s = account_session(request)
        except AuthError as e:
            return err(e)
        u = s.user
        buf = io.BytesIO()
        profile: Any = None
        cell = await asyncio.to_thread(cells.get, u)
        if cell:
            try:
                r = await http().get(f"http://127.0.0.1:{cell.port}/api/profile/export",
                                     headers={GATEWAY_HEADER: cell.secret, "host": host or "127.0.0.1"})
                if r.status_code == 200:
                    profile = r.content
            except httpx.HTTPError:
                profile = None
        folder = cells.folder(u["id"])
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
            z.writestr("account.json", json.dumps({**public_user(u), "exported_at": int(time.time())}, indent=2))
            if profile is not None:
                z.writestr("profile-export.zip", profile)
            for sub in ("resumes", "receipts", "documents"):
                d = folder / sub
                if d.is_dir():
                    for p in d.rglob("*"):
                        if p.is_file() and not p.is_symlink():
                            z.write(p, f"{sub}/{p.relative_to(d)}")
            db = folder / "internpilot.db"
            if db.exists():
                z.write(db, "internpilot.db")
        store.audit(u["id"], "account.exported", u["id"], {}, ip_of(request))
        return Response(buf.getvalue(), media_type="application/zip",
                        headers={"Content-Disposition": 'attachment; filename="internpilot-export.zip"'})

    @app.post("/gw/account/delete")
    def delete_account(body: ConfirmIn, request: Request):
        try:
            s = account_session(request)
        except AuthError as e:
            return err(e)
        u = s.user
        if u["role"] == "admin":
            return err(AuthError("The administrator's account can't be deleted from here.", 403))
        if body.confirm != "DELETE" or not crypto.verify_password(body.password, u["password_hash"]):
            return err(AuthError("Type DELETE and enter your password to delete your account.", 400))
        try:
            billing.cancel_for_deletion(store, u["id"])
        except billing.BillingError as e:
            return billing_err(e)
        delete_user(u["id"], actor=u["id"], ip=ip_of(request))
        resp = JSONResponse({"ok": True})
        resp.delete_cookie(cookie, path="/", secure=secure, httponly=True, samesite="lax")
        return resp

    def delete_user(uid: str, actor: str, ip: str) -> None:
        with store.tx() as conn:  # first: no request can start the agent again while it is being removed
            conn.execute(delete(sessions).where(sessions.c.user_id == uid))
        cell = cells.cells.get(uid)
        cells.stop(uid, "account deleted")
        if cell is not None:
            cells._reap(cell)  # wait until the agent and its browser have exited before removing the folder
        with cells.spend_lock:
            now = time.time()
            spent = cells.usage(uid, now - 30 * 86400)["ai_usd"]
            history = json.loads(store.get_kv("retired_costs") or "[]")
            history = [item for item in history if item[0] >= now - 30 * 86400]
            if spent is None:
                store.set_kv("unsettled_call", str(int(now)))
            elif spent:
                history.append([int(now), spent])
            store.set_kv("retired_costs", json.dumps(history))
            folder = cells.folder(uid)
            if folder.exists():
                shutil.rmtree(folder, ignore_errors=True)
            with store.tx() as conn:
                conn.execute(delete(sessions).where(sessions.c.user_id == uid))
                conn.execute(delete(tokens).where(tokens.c.user_id == uid))
                conn.execute(update(feedback).where(feedback.c.user_id == uid).values(user_id=None, context=None))
                conn.execute(delete(users).where(users.c.id == uid))
            store.set_kv(f"usage_seen:{uid}", None)
        from .store import kv
        store.set_kv(f"passkey:{uid}", None)
        store.run(delete(kv).where(kv.c.key.like("identity:%"), kv.c.value == uid))
        store.set_kv(f"pending_totp:{uid}", None)
        store.run(delete(billing.customers).where(billing.customers.c.user_id == uid))
        store.audit(actor, "account.deleted", uid, {}, ip)

    @app.post("/gw/feedback")
    def send_feedback(body: FeedbackIn, request: Request):
        try:
            s = need_user(request)
            accounts._limit("feedback", ip_of(request), s.user["id"])
        except AuthError as e:
            return err(e)
        if body.kind not in FEEDBACK_KINDS:
            return err(AuthError("Pick a feedback type."))
        # Minimal context: the page and an internship id if the person attached one. Nothing from the profile.
        ctx = {"page": body.page[:200], "job_id": body.job_id[:80],
               "agent": request.headers.get("user-agent", "")[:160]} if body.include_context else {}
        now = int(time.time())
        store.run(insert(feedback).values(user_id=s.user["id"], kind=body.kind, message=body.message.strip(),
                                          context=json.dumps(ctx), status="new", created_at=now, updated_at=now))
        return {"ok": True}

    # ------------------------------------------------------------ billing (Stripe test mode only; billing.py)
    billing.ensure(store)

    def billing_base(request: Request) -> str:
        return public_url or str(request.base_url).rstrip("/")

    def billing_err(e: billing.BillingError) -> JSONResponse:
        return JSONResponse({"detail": str(e)}, status_code=e.status)

    @app.get("/gw/billing")
    def billing_view(request: Request):
        try:
            s = need_user(request)
        except AuthError as e:
            return err(e)
        used = None
        db = cells.folder(s.user["id"]) / "internpilot.db"
        if db.exists():
            try:
                con = cells_ro_db(db)
                try:
                    used = plans.usage(con)
                finally:
                    con.close()
            except Exception:  # noqa: BLE001 - a busy or new database just shows no count
                used = None
        return billing.view(store, s.user, used)

    @app.post("/gw/billing/checkout")
    def billing_checkout(body: CheckoutIn, request: Request):
        try:
            s = need_user(request)
            accounts._limit("billing", ip_of(request), s.user["id"])
            url = billing.checkout(store, s.user, body.plan, billing_base(request))
        except AuthError as e:
            return err(e)
        except billing.BillingError as e:
            return billing_err(e)
        store.audit(s.user["id"], "billing.checkout", s.user["id"], {"plan": body.plan}, ip_of(request))
        return {"url": url}

    @app.post("/gw/billing/portal")
    def billing_portal(request: Request):
        try:
            s = need_user(request)
            accounts._limit("billing", ip_of(request), s.user["id"])
            url = billing.portal(store, s.user, billing_base(request))
        except AuthError as e:
            return err(e)
        except billing.BillingError as e:
            return billing_err(e)
        return {"url": url}

    @app.post("/gw/billing/webhook")
    async def billing_webhook(request: Request):
        try:
            declared = int(request.headers.get("content-length") or 0)
        except ValueError:
            declared = 0
        if declared > 512 * 1024:
            return JSONResponse({"detail": "too large"}, status_code=413)
        payload = await request.body()
        if len(payload) > 512 * 1024:
            return JSONResponse({"detail": "too large"}, status_code=413)
        try:
            event = billing.verify(payload, request.headers.get("stripe-signature", ""),
                                   os.environ.get("STRIPE_WEBHOOK_SECRET", ""))
            result = billing.handle(store, event, lambda uid, action: store.audit(
                "stripe", action, uid, {"event": str(event.get("id"))[:80]}, ip_of(request)))
        except billing.BillingError as e:
            # Logged at most 30 times an hour per address, so refused junk can't grow the security log.
            if accounts.limits.hit(f"billing-wh-ip:{ip_of(request)}", 30, 3600):
                store.security("billing_webhook_refused", ip_of(request), str(e)[:80], {})
            return billing_err(e)
        return {"received": True, "result": result}

    # ------------------------------------------------------------ first administrator (one-time setup token)
    @app.post("/gw/setup")
    def setup(body: SetupIn, request: Request):
        want = store.get_kv("setup_token_hash")
        if not want or not crypto.safe_equal(crypto.token_hash(body.token), want):
            store.security("setup_refused", ip_of(request), "", {})
            return err(AuthError("This setup link isn't valid.", 404))
        owner_id = store.get_kv("owner_user_id") or None
        try:
            u = accounts.create_admin(body.email, body.password, body.name, owner_id)
        except AuthError as e:
            return err(e)
        store.set_kv("setup_token_hash", None)
        store.set_kv("setup_token", None)
        (root / ".setup_link").unlink(missing_ok=True)
        cells.provision(u["id"])
        store.audit(u["id"], "admin.created", u["id"], {}, ip_of(request))
        token = accounts._new_session(u["id"], ip_of(request), request.headers.get("user-agent", ""), mfa=False)
        resp = JSONResponse({"user": public_user(u)})
        set_session(resp, token)
        return resp

    # ------------------------------------------------------------ admin
    def admin_route(fn):  # noqa: ANN001, ANN202
        import functools
        import inspect

        @functools.wraps(fn)
        def wrapper(*a: Any, **kw: Any) -> Any:
            request: Request = kw["request"]
            try:
                s = need_admin(request)
            except AuthError as e:
                return err(e)
            kw["admin"] = s
            try:
                return fn(*a, **kw)
            except AuthError as e:
                return err(e)

        sig = inspect.signature(fn)
        params = [p for p in sig.parameters.values() if p.name != "admin"]
        wrapper.__signature__ = sig.replace(parameters=params)  # type: ignore[attr-defined]
        return wrapper

    def invitation_view(r: dict[str, Any], now: int) -> dict[str, Any]:
        state = ("revoked" if r["revoked_at"] else "used" if r["uses"] >= r["max_uses"]
                 else "expired" if r["expires_at"] <= now else "active")
        return {k: r[k] for k in ("id", "email", "note", "max_uses", "uses", "expires_at", "revoked_at",
                                  "created_at", "last_used_at", "emailed")} | {"state": state}

    @app.get("/gw/admin/overview")
    @admin_route
    def admin_overview(request: Request, admin: Session):
        st = store.settings()
        now = time.time()
        rows = store.all(select(users).where(users.c.role != "admin"))
        month = cells.platform_ai_month()
        spends = [cells.usage(u["id"], now - now % 86400)["ai_usd"] for u in rows]
        today = None if None in spends else sum(v for v in spends if v is not None)
        with store.engine.connect() as c:
            def n(stmt: Any) -> int:
                return int(c.execute(stmt).scalar() or 0)
            fb_new = n(select(func.count()).select_from(feedback).where(feedback.c.status == "new"))
            sec_day = n(select(func.count()).select_from(security_events).where(security_events.c.ts > now - 86400))
            pending_inv = n(select(func.count()).select_from(invitations).where(
                invitations.c.revoked_at.is_(None), invitations.c.uses < invitations.c.max_uses,
                invitations.c.expires_at > now))
        active = sum(1 for u in rows if u["status"] == "active")
        disk = shutil.disk_usage(root)
        per_user_server = st["server_usd_month"] / max(1, len(rows) + 1)
        return {"users": len(rows), "active_users": active, "max_users": st["max_users"],
                "pending_invitations": pending_inv, "waitlist": accounts.counts()["waitlist"],
                "feedback_new": fb_new, "security_events_24h": sec_day,
                "ai_usd_today": None if today is None else round(today, 4), "ai_usd_30d": None if month is None else round(month, 4),
                "ai_budget_month": st["monthly_ai_usd_platform"], "over_budget": month is None or month >= st["monthly_ai_usd_platform"],
                "server_usd_month": st["server_usd_month"], "server_share_per_user": round(per_user_server, 2),
                "running_agents": cells.running(), "max_running_agents": st["max_running_agents"],
                "disk_free_gb": round(disk.free / 1e9, 1), "disk_total_gb": round(disk.total / 1e9, 1),
                "email_configured": mailer.configured, "controls": {k: st[k] for k in (
                    "registration_enabled", "waitlist_enabled", "agents_enabled", "live_submissions",
                    "require_approval")}}

    cost_cache: dict[str, Any] = {}

    @app.get("/gw/admin/costs")
    @admin_route
    def admin_costs(request: Request, admin: Session, days: int = 30):
        """AI cost dashboard: aggregates from every account's usage rows (no prompts, answers or names)."""
        from ..costs import account_report, finalize, merge
        from ..inference.registry import Registry

        days = max(1, min(int(days), 90))
        hit = cost_cache.get(str(days))
        if hit and time.time() - hit[0] < 60:
            return hit[1]
        st = store.settings()
        since = time.time() - days * 86400
        reports, unreadable, revenue = [], 0, 0.0
        for u in store.all(select(users)):
            ent = plans.entitlement(store, u)
            if u["role"] == "user" and u["status"] == "active":
                revenue += float(ent["price_usd"])
            db = cells.folder(u["id"]) / "internpilot.db"
            if not db.exists():
                continue
            try:
                con = cells_ro_db(db)
                try:
                    rep = account_report(con, since, user=u["id"][:8])
                    rep["users"][u["id"][:8]].update(plan=ent["plan"], role=u["role"])
                    reports.append(rep)
                finally:
                    con.close()
            except Exception:  # noqa: BLE001 - one unreadable account must not hide the rest
                unreadable += 1
        out = finalize(merge(reports), revenue_month=revenue, server_usd_month=float(st["server_usd_month"]),
                       days=days)
        out.update(unreadable_accounts=unreadable, plans=plans.PLANS, models=Registry().table(),
                   limits={k: st[k] for k in ("daily_ai_usd", "daily_ai_usd_platform", "monthly_ai_usd_platform",
                                              "per_application_ai_usd")},
                   targets={"usd_per_completed_application": 0.01, "ceiling_per_application": 0.03,
                            "share_without_model": 0.70, "gross_margin": 0.80})
        cost_cache[str(days)] = (time.time(), out)
        return out

    @app.get("/gw/admin/invitations")
    @admin_route
    def admin_invitations(request: Request, admin: Session):
        now = int(time.time())
        rows = store.all(select(invitations).order_by(desc(invitations.c.id)).limit(500))
        red = store.all(select(redemptions.c.invitation_id, users.c.email, redemptions.c.at)
                        .select_from(redemptions.join(users, users.c.id == redemptions.c.user_id, isouter=True)))
        by: dict[int, list] = {}
        for r in red:
            by.setdefault(r["invitation_id"], []).append({"email": r["email"], "at": r["at"]})
        return [invitation_view(r, now) | {"accepted_by": by.get(r["id"], [])} for r in rows]

    @app.post("/gw/admin/invitations")
    @admin_route
    def admin_invite(body: InviteIn, request: Request, admin: Session):
        inv = accounts.create_invitation(admin.user["id"], body.email, body.max_uses, body.days, body.note)
        url = link(f"/join?invite={inv['token']}")
        sent = False
        if body.send_email and inv["email"]:
            sent = mailer.send(inv["email"], "Your invitation to the InternPilot private beta",
                               f"You're invited to try InternPilot, a private beta that helps find and apply to "
                               f"internships.\n\nCreate your account:\n{url}\n\nOr enter this code at "
                               f"{link('/join')}: {inv['code']}\n\nThe invitation expires on "
                               f"{time.strftime('%B %d, %Y', time.gmtime(inv['expires_at']))}. It's a beta: "
                               f"expect rough edges, and tell us what breaks.\n")
            if sent:
                store.run(update(invitations).where(invitations.c.id == inv["id"]).values(emailed=1))
        store.audit(admin.user["id"], "invitation.created", str(inv["id"]),
                    {"email": bool(inv["email"]), "max_uses": inv["max_uses"], "emailed": sent}, ip_of(request))
        return {**inv, "url": url, "emailed": sent, "email_configured": mailer.configured}

    @app.post("/gw/admin/invitations/{iid}/revoke")
    @admin_route
    def admin_revoke_invite(iid: int, request: Request, admin: Session):
        ok = accounts.revoke_invitation(iid)
        store.audit(admin.user["id"], "invitation.revoked", str(iid), {}, ip_of(request))
        return {"ok": ok}

    @app.get("/gw/admin/users")
    @admin_route
    def admin_users(request: Request, admin: Session):
        now = time.time()
        out = []
        running = {c["user_id"] for c in cells.running()}
        counts = {r["user_id"]: r["n"] for r in store.all(
            select(sessions.c.user_id, func.count().label("n")).group_by(sessions.c.user_id))}
        for u in store.all(select(users).order_by(users.c.created_at)):
            day, month = cells.usage(u["id"], now - now % 86400), cells.usage(u["id"], now - 30 * 86400)
            out.append({**public_user(u), "last_login_at": u["last_login_at"], "sessions": counts.get(u["id"], 0),
                        "limits": json.loads(u["limits"] or "{}"), "running": u["id"] in running,
                        "entitlement": plans.entitlement(store, u),
                        "ai_usd_today": day["ai_usd"], "ai_usd_30d": month["ai_usd"],
                        "applications_today": day["applications"], "applications_30d": month["applications"],
                        "storage_mb": cells.storage_mb(u["id"]) if cells.folder(u["id"]).exists() else 0})
        return out

    @app.patch("/gw/admin/users/{uid}")
    @admin_route
    def admin_user_patch(uid: str, body: UserPatch, request: Request, admin: Session):
        u = store.user(uid)
        if not u:
            raise AuthError("No such account.", 404)
        if u["role"] == "admin" and body.status and body.status != "active":
            raise AuthError("An administrator can't be suspended.", 400)
        vals: dict[str, Any] = {}
        if body.status is not None:
            if body.status not in {"active", "suspended", "pending"}:
                raise AuthError("Unknown status.")
            vals["status"] = body.status
        if body.email_verified is not None:
            vals["email_verified"] = int(body.email_verified)
        if body.limits is not None:
            allowed = {"max_per_day": (0, 50), "workers": (1, 3), "daily_ai_usd": (0, 20), "outreach_per_day": (1, 25),
                       "storage_mb": (10, 2000), **plans.OVERRIDES}
            lim = {}
            for k, v in body.limits.items():
                if k not in allowed or not allowed[k][0] <= v <= allowed[k][1]:
                    raise AuthError(f"{k} is out of range.")
                if k not in ("daily_ai_usd", "monthly_ai_usd") and not v.is_integer():
                    raise AuthError(f"{k} must be a whole number.")
                lim[k] = v
            vals["limits"] = json.dumps(lim)
        if body.plan is not None:
            if plans.LEGACY.get(body.plan, body.plan) not in plans.PLANS:
                raise AuthError("Unknown plan.")
            plans.set_plan(store, uid, body.plan, admin.user["id"])
            vals["plan"] = body.plan
        if vals.keys() - {"plan"}:
            store.update_user(uid, **{k: v for k, v in vals.items() if k != "plan"})
        if body.status == "suspended":
            accounts.revoke_all(uid)
        if u["role"] != "admin":
            cells.stop(uid, "account changed")
        store.audit(admin.user["id"], "user.updated", uid, {k: v for k, v in vals.items()}, ip_of(request))
        return {"ok": True}

    @app.post("/gw/admin/users/{uid}/revoke-sessions")
    @admin_route
    def admin_revoke_sessions(uid: str, request: Request, admin: Session):
        n = accounts.revoke_all(uid, keep=admin.id if uid == admin.user["id"] else None)
        store.audit(admin.user["id"], "user.sessions_revoked", uid, {"count": n}, ip_of(request))
        return {"ok": True, "signed_out": n}

    @app.post("/gw/admin/users/{uid}/stop-agent")
    @admin_route
    def admin_stop_agent(uid: str, request: Request, admin: Session):
        cells.stop(uid, "administrator")
        store.audit(admin.user["id"], "agent.stopped", uid, {}, ip_of(request))
        return {"ok": True}

    @app.post("/gw/admin/users/{uid}/reset-link")
    @admin_route
    def admin_reset_link(uid: str, request: Request, admin: Session):
        """A password-reset link to hand over when email isn't set up (expires in 30 minutes, works once)."""
        u = store.user(uid)
        if not u or u["role"] == "admin":
            raise AuthError("No such account.", 404)
        token = accounts.reset_token(uid)
        store.audit(admin.user["id"], "user.reset_link", uid, {}, ip_of(request))
        return {"url": link(f"/reset?token={token}")}

    @app.delete("/gw/admin/users/{uid}")
    @admin_route
    def admin_delete_user(uid: str, request: Request, admin: Session):
        u = store.user(uid)
        if not u or u["role"] == "admin":
            raise AuthError("No such account.", 404)
        try:
            billing.cancel_for_deletion(store, uid)
        except billing.BillingError as e:
            raise AuthError(str(e), e.status) from e
        delete_user(uid, actor=admin.user["id"], ip=ip_of(request))
        return {"ok": True}

    @app.get("/gw/admin/waitlist")
    @admin_route
    def admin_waitlist(request: Request, admin: Session):
        return store.all(select(waitlist).order_by(desc(waitlist.c.id)).limit(500))

    @app.post("/gw/admin/waitlist/{wid}/approve")
    @admin_route
    def admin_waitlist_approve(wid: int, request: Request, admin: Session):
        inv = accounts.create_invitation(admin.user["id"], note="waitlist", waitlist_id=wid)
        if inv.get("already_approved"):
            return inv
        url = link(f"/join?invite={inv['token']}")
        # Only the winning request has credentials. SMTP runs outside the write transaction.
        try:
            sent = mailer.send(inv["email"], "Your invitation to the InternPilot private beta",
                               f"A place opened in the InternPilot private beta.\n\nCreate your account:\n{url}\n\n"
                               f"Or enter this code at {link('/join')}: {inv['code']}\n", wait=True)
        except Exception as exc:
            log.warning("waitlist email unavailable: %s", type(exc).__name__)
            sent = False
        if sent:
            store.run(update(invitations).where(invitations.c.id == inv["id"]).values(emailed=1))
        store.audit(admin.user["id"], "waitlist.approved", str(wid), {"emailed": sent}, ip_of(request))
        return {**inv, "url": url, "emailed": sent}

    @app.post("/gw/admin/waitlist/{wid}/deny")
    @admin_route
    def admin_waitlist_deny(wid: int, request: Request, admin: Session):
        if accounts.deny_waitlist(wid):
            store.audit(admin.user["id"], "waitlist.denied", str(wid), {}, ip_of(request))
        return {"ok": True}

    @app.get("/gw/admin/feedback")
    @admin_route
    def admin_feedback(request: Request, admin: Session):
        rows = store.all(select(feedback, users.c.email).select_from(
            feedback.join(users, users.c.id == feedback.c.user_id, isouter=True)).order_by(desc(feedback.c.id))
            .limit(500))
        return [{**r, "context": json.loads(r["context"] or "{}")} for r in rows]

    @app.patch("/gw/admin/feedback/{fid}")
    @admin_route
    def admin_feedback_patch(fid: int, body: FeedbackPatch, request: Request, admin: Session):
        vals: dict[str, Any] = {"updated_at": int(time.time())}
        if body.status is not None:
            if body.status not in {"new", "triaged", "resolved"}:
                raise AuthError("Unknown status.")
            vals["status"] = body.status
        if body.admin_note is not None:
            vals["admin_note"] = body.admin_note
        store.run(update(feedback).where(feedback.c.id == fid).values(**vals))
        store.audit(admin.user["id"], "feedback.updated", str(fid), {"status": body.status}, ip_of(request))
        return {"ok": True}

    @app.get("/gw/admin/audit")
    @admin_route
    def admin_audit(request: Request, admin: Session):
        rows = store.all(select(audit, users.c.email.label("actor_email")).select_from(
            audit.join(users, users.c.id == audit.c.actor, isouter=True)).order_by(desc(audit.c.id)).limit(300))
        return [{**r, "detail": json.loads(r["detail"] or "{}")} for r in rows]

    @app.get("/gw/admin/security")
    @admin_route
    def admin_security(request: Request, admin: Session):
        rows = store.all(select(security_events).order_by(desc(security_events.c.id)).limit(300))
        summary = store.all(select(security_events.c.kind, func.count().label("n"))
                            .where(security_events.c.ts > time.time() - 7 * 86400).group_by(security_events.c.kind))
        return {"events": [{**r, "detail": json.loads(r["detail"] or "{}")} for r in rows], "week": summary}

    @app.get("/gw/admin/health")
    @admin_route
    def admin_health(request: Request, admin: Session):
        """Plain-language service health (internpilot/gateway/health.py). Aggregates only."""
        return health.report()

    @app.post("/gw/admin/health/check")
    @admin_route
    def admin_health_check(request: Request, admin: Session):
        """Recompute now and send any notifications due (the monitor otherwise runs every five minutes)."""
        return monitor.run_once()

    @app.get("/gw/admin/discovery")
    @admin_route
    def admin_discovery(request: Request, admin: Session):
        """Discovery health from the shared catalog: employers, syncs, internships, delay, errors, regressions."""
        from .. import discovery_metrics

        return {"catalog": discovery_metrics.catalog_metrics(cells.catalog_db),
                "directory": discovery_metrics.directory_coverage()}

    @app.get("/gw/admin/outbox")
    @admin_route
    def admin_outbox(request: Request, admin: Session):
        return store.all(select(outbox.c.id, outbox.c.ts, outbox.c.to_addr, outbox.c.subject, outbox.c.status,
                                outbox.c.error).order_by(desc(outbox.c.id)).limit(200))

    @app.get("/gw/admin/settings")
    @admin_route
    def admin_settings(request: Request, admin: Session):
        return store.settings()

    @app.patch("/gw/admin/settings")
    @admin_route
    def admin_settings_patch(body: SettingsPatch, request: Request, admin: Session):
        bounds: dict[str, tuple[float, float]] = {
            "max_users": (0, 100), "invite_days": (1, 90), "max_per_day": (0, 50), "workers": (1, 3),
            "daily_ai_usd": (0, 20), "monthly_ai_usd_platform": (0, 500), "storage_mb": (10, 2000),
            "outreach_per_day": (1, 25), "max_running_agents": (1, 6), "idle_minutes": (2, 240),
            "server_usd_month": (0, 1000), "daily_ai_usd_platform": (0, 500), "per_application_ai_usd": (0.001, 1)}
        changes: dict[str, Any] = {}
        for k, v in body.values.items():
            if k not in DEFAULTS:
                raise AuthError(f"Unknown setting {k}.")
            if k == "default_plan":
                if plans.LEGACY.get(v, v) not in plans.PLANS:
                    raise AuthError("Unknown plan.")
            elif isinstance(DEFAULTS[k], bool):
                if not isinstance(v, bool):
                    raise AuthError(f"{k} is on or off.")
            elif not isinstance(v, (int, float)) or isinstance(v, bool) or not bounds[k][0] <= v <= bounds[k][1]:
                raise AuthError(f"{k} must be between {bounds[k][0]:g} and {bounds[k][1]:g}.")
            if type(DEFAULTS[k]) is int and not float(v).is_integer():
                raise AuthError(f"{k} must be a whole number.")
            changes[k] = v
        for k, v in changes.items():
            store.set_setting(k, v)
        store.audit(admin.user["id"], "settings.changed", "", changes, ip_of(request))
        if {"agents_enabled", "live_submissions", "max_per_day", "workers", "daily_ai_usd",
                "outreach_per_day", "per_application_ai_usd", "default_plan"} & changes.keys():
            cells.restart_users()
        return store.settings()

    # ------------------------------------------------------------ the person's own agent
    def can_use_agent(s: Session) -> AuthError | None:
        u = s.user
        if u["role"] == "admin":
            if not u["totp_enabled"] or not (s.mfa or s.google_workspace):
                return AuthError("Set up your authenticator app and sign in with it to open your agent.", 403,
                                 "admin_mfa")
            return None
        if u["status"] == "pending":
            return AuthError("Your account is waiting for the beta administrator's approval.", 403, "pending")
        if not u["email_verified"]:
            return AuthError("Confirm your email address to start using InternPilot.", 403, "verify_email")
        return None

    async def forward(request: Request, path: str) -> Response:
        s = current(request)
        if not s:
            return JSONResponse({"detail": "Please sign in.", "code": "signed_out"}, status_code=401)
        blocked = can_use_agent(s)
        if blocked:
            return err(blocked)
        if request.method not in SAFE and s.user["role"] != "admin":
            used = await asyncio.to_thread(cells.storage_mb, s.user["id"])
            cap = json.loads(s.user["limits"] or "{}").get("storage_mb") or store.setting("storage_mb")
            if used > cap and path.startswith(("/api/profile/resume", "/api/documents", "/api/profile/upload")):
                return JSONResponse({"detail": f"Your storage is full ({cap:g} MB during the beta). Remove a "
                                               "document first.", "code": "storage"}, status_code=413)
        cell = await asyncio.to_thread(cells.get, s.user)
        if not cell:
            return JSONResponse({"detail": "InternPilot is busy right now. Try again in a minute.",
                                 "code": "busy"}, status_code=503, headers={"Retry-After": "30"})
        headers = {k: v for k, v in request.headers.items()
                   if k.lower() not in HOP and k.lower() not in DROP_UPSTREAM}
        headers[GATEWAY_HEADER] = cell.secret
        headers["host"] = host or request.headers.get("host", "127.0.0.1")
        url = f"http://127.0.0.1:{cell.port}{path}"
        if request.url.query:
            url += "?" + request.url.query
        cl = http()
        has_body = "content-length" in request.headers or "transfer-encoding" in request.headers
        if "content-length" in request.headers:
            headers["content-length"] = request.headers["content-length"]
        req = cl.build_request(request.method, url, headers=headers,
                               content=request.stream() if has_body else None)
        try:
            r = await cl.send(req, stream=True)
        except httpx.HTTPError:
            return JSONResponse({"detail": "Your agent is restarting. Try again in a moment.", "code": "busy"},
                                status_code=503)
        out = {k: v for k, v in r.headers.items() if k.lower() not in HOP and k.lower() != "set-cookie"}
        return StreamingResponse(r.aiter_raw(), status_code=r.status_code, headers=out,
                                 background=BackgroundTask(r.aclose))

    @app.api_route("/api/{rest:path}", methods=["GET", "POST", "PUT", "PATCH", "DELETE"], include_in_schema=False)
    async def api(rest: str, request: Request):
        if rest == "health":
            return liveness()
        return await forward(request, "/api/" + rest)

    @app.get("/receipts/{name}", include_in_schema=False)
    async def receipts(name: str, request: Request):
        return await forward(request, "/receipts/" + name)

    @app.websocket("/api/remote/{job_id}/ws")
    async def remote_ws(websocket: WebSocket, job_id: str):
        import websockets
        from websockets.typing import Origin

        s = accounts.session(websocket.cookies.get(cookie))
        o = websocket.headers.get("origin", "")
        if not s or can_use_agent(s) or (origin and o.rstrip("/") != origin):
            await websocket.close(code=4401)
            return
        cell = await asyncio.to_thread(cells.get, s.user)
        if not cell:
            await websocket.close(code=1013)
            return
        await websocket.accept()
        try:
            async with websockets.connect(
                    f"ws://127.0.0.1:{cell.port}/api/remote/{job_id}/ws", max_size=8 * 1024 * 1024,
                    # The browser origin was checked above. The private hop needs a single
                    # Host (set by websockets) and its matching loopback origin.
                    origin=Origin(f"http://127.0.0.1:{cell.port}"), proxy=None,
                    additional_headers={GATEWAY_HEADER: cell.secret}) as up:
                async def down() -> None:
                    async for msg in up:
                        if isinstance(msg, bytes):
                            await websocket.send_bytes(msg)
                        else:
                            await websocket.send_text(msg)

                async def upward() -> None:
                    while True:
                        m = await websocket.receive()
                        if m["type"] == "websocket.disconnect":
                            return
                        if (live := cells.cells.get(s.user["id"])) is not None:
                            live.last_used = time.time()
                        if m.get("bytes") is not None:
                            await up.send(m["bytes"])
                        elif m.get("text") is not None:
                            await up.send(m["text"])

                async def watch_session() -> None:
                    while True:
                        await asyncio.sleep(5)
                        current = await asyncio.to_thread(accounts.session, websocket.cookies.get(cookie))
                        if not current or current.id != s.id or can_use_agent(current):
                            return

                tasks = [asyncio.create_task(down()), asyncio.create_task(upward()), asyncio.create_task(watch_session())]
                try:
                    await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
                finally:
                    for t in tasks:
                        t.cancel()
                    await asyncio.gather(*tasks, return_exceptions=True)
        except (OSError, WebSocketDisconnect, Exception):  # noqa: BLE001 - either side going away ends the stream
            pass
        finally:
            try:
                await websocket.close()
            except RuntimeError:
                pass

    # ------------------------------------------------------------ the web app
    if (DIST / "assets").is_dir():
        app.mount("/assets", StaticFiles(directory=DIST / "assets"), name="assets")

    @app.api_route("/robots.txt", methods=["GET", "HEAD"], include_in_schema=False)
    def robots():
        return PlainTextResponse(meta.robots_txt(public_url), headers={"Cache-Control": "public, max-age=3600"})

    @app.api_route("/sitemap.xml", methods=["GET", "HEAD"], include_in_schema=False)
    def sitemap():
        return Response(meta.sitemap_xml(public_url), media_type="application/xml",
                        headers={"Cache-Control": "public, max-age=3600"})

    @app.api_route("/{path:path}", methods=["GET", "HEAD"], include_in_schema=False)  # link checkers send HEAD
    def spa(path: str):
        f = (DIST / path).resolve()
        if path and f.is_file() and DIST.resolve() in f.parents and f.suffix in {
                ".svg", ".png", ".jpg", ".ico", ".webmanifest", ".woff2", ".txt"}:
            return FileResponse(f, headers={"Cache-Control": "public, max-age=86400"} if f.suffix in {".png", ".jpg"} else None)
        index = DIST / "index.html"
        robots_header = {} if meta.page_for(path).index else {"X-Robots-Tag": "noindex, nofollow"}
        if index.exists():
            return HTMLResponse(meta.render(index.read_text(), path, public_url),
                                headers={"Cache-Control": "no-cache", **robots_header})
        return HTMLResponse("<!doctype html><title>InternPilot</title><p>The web app is not built.</p>",
                            headers=robots_header)

    return app


def _not_dumpable() -> None:
    """Linux: the agents run as the same OS user, so make this process's /proc files (its environment holds the
    master key and mail password, its memory the session secrets) readable only by root, and refuse ptrace."""
    if not sys.platform.startswith("linux"):
        return
    try:
        import ctypes

        PR_SET_DUMPABLE = 4
        if ctypes.CDLL(None, use_errno=True).prctl(PR_SET_DUMPABLE, 0, 0, 0, 0) != 0:
            log.warning("could not mark the gateway non-dumpable")
    except OSError:
        log.warning("could not mark the gateway non-dumpable")


def serve(root: str | os.PathLike) -> int:
    import uvicorn

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    if len(os.environ.get("INTERNPILOT_SECRET_KEY", "")) < 32:
        print("INTERNPILOT_SECRET_KEY must be set (32+ characters) to run the multi-user gateway.")
        return 2
    _not_dumpable()
    if os.environ.get("INTERNPILOT_MIGRATE_OWNER") == "1":  # the single-user server's data -> the admin's account
        from .migrate import migrate_owner

        master = os.environ["INTERNPILOT_SECRET_KEY"]
        migrate_owner(Path(root), Path(os.environ.get("INTERNPILOT_LEGACY_CONFIG", "config.yaml")),
                      Store(Path(root) / "gateway.db"), crypto.Keys(master), master)
    app = create_app(Path(root))
    store: Store = app.state.store
    if store.one(select(users.c.id).where(users.c.role == "admin")) is None:
        keys = crypto.Keys(os.environ["INTERNPILOT_SECRET_KEY"])
        token = os.environ.get("INTERNPILOT_SETUP_TOKEN") or keys.open(store.get_kv("setup_token")) \
            or crypto.new_token()
        store.set_kv("setup_token", keys.seal(token))
        store.set_kv("setup_token_hash", crypto.token_hash(token))
        base = os.environ.get("INTERNPILOT_PUBLIC_URL", "").rstrip("/")
        link_file = Path(root) / ".setup_link"  # never in the log: the link creates the administrator
        link_file.write_text(f"{base}/setup?token={token}\n")
        link_file.chmod(0o600)
        print(f"No administrator yet. The one-time setup link is in {link_file} (readable only by this service).",
              flush=True)
    port = int(os.environ.get("INTERNPILOT_GATEWAY_PORT", os.environ.get("INTERNPILOT_DASHBOARD_PORT", "8765")))
    uvicorn.run(app, host=os.environ.get("INTERNPILOT_DASHBOARD_HOST", "127.0.0.1"), port=port,
                proxy_headers=True, forwarded_allow_ips=os.environ.get("FORWARDED_ALLOW_IPS", "127.0.0.1"),
                log_level="info", access_log=False)
    return 0
