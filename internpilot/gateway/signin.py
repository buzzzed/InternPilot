"""Optional bound sign-in methods. Never register or grant access based on provider email."""
from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import secrets
import time
from threading import Lock
from urllib.parse import urlencode, urlsplit

import httpx
import jwt
from fastapi import Request
from fastapi.responses import JSONResponse, RedirectResponse
from sqlalchemy import delete, insert, select, update
from webauthn import (
    generate_authentication_options,
    generate_registration_options,
    options_to_json,
    verify_authentication_response,
    verify_registration_response,
)
from webauthn.helpers.structs import AuthenticatorSelectionCriteria, ResidentKeyRequirement, UserVerificationRequirement

from . import crypto
from .accounts import AuthError, owner_login_enabled, pinned_owner
from .store import kv, owner_sessions, sessions

MS = "https://login.microsoftonline.com"
LI = "https://www.linkedin.com"
PROVIDERS = {
    "google": ("https://accounts.google.com/o/oauth2/v2/auth", "https://oauth2.googleapis.com/token",
               "https://www.googleapis.com/oauth2/v3/certs", "https://accounts.google.com"),
    "microsoft": (MS + "/common/oauth2/v2.0/authorize", MS + "/common/oauth2/v2.0/token",
                  MS + "/common/discovery/v2.0/keys", MS + "/{tenant}/v2.0"),
    "linkedin": (LI + "/oauth/v2/authorization", LI + "/oauth/v2/accessToken",
                 LI + "/oauth/openid/jwks", LI + "/oauth"),
}


def _identity(provider, code, flow, redirect):
    _, token, jwks, issuer = PROVIDERS[provider]
    prefix = "INTERNPILOT_LOGIN_" + provider.upper()
    client = os.environ[prefix + "_ID"]
    res = httpx.post(token, data={"client_id": client, "client_secret": os.environ[prefix + "_SECRET"],
                     "grant_type": "authorization_code", "redirect_uri": redirect, "code": code,
                     "code_verifier": flow["verifier"]}, timeout=10)
    res.raise_for_status()
    raw = res.json()["id_token"]
    key = jwt.PyJWKClient(jwks, timeout=8).get_signing_key_from_jwt(raw)
    if provider == "microsoft":
        tenant = jwt.decode(raw, options={"verify_signature": False})["tid"]
        if not re.fullmatch(r"[a-fA-F0-9]{8}(?:-[a-fA-F0-9]{4}){3}-[a-fA-F0-9]{12}", tenant):
            raise ValueError
        issuer = issuer.format(tenant=tenant)
    claims = jwt.decode(raw, key.key, algorithms=["RS256"], issuer=issuer, audience=client,
                        options={"require": ["exp", "iat", "sub", "nonce"]})
    if claims["nonce"] != flow["nonce"] or claims.get("azp", client) != client or not claims["sub"]:
        raise ValueError
    email = claims.get("email") if provider == "google" and claims.get("email_verified") is True else None
    return crypto.token_hash(json.dumps([issuer, claims["sub"]])), email


def install(app, origin, accounts, current, ip_of, set_session, err):
    store = accounts.store
    rp = urlsplit(origin).hostname
    enabled = origin.startswith("https://") and bool(rp)
    providers = [p for p in PROVIDERS if enabled and all(
        os.getenv(f"INTERNPILOT_LOGIN_{p.upper()}_{k}") for k in ("ID", "SECRET"))]
    pending: dict[str, tuple[float, str, object]] = {}
    lock = Lock()
    cookie = "__Host-ip_flow"
    device_cookie = "__Host-ip_google_device"
    device_lifetime = 30 * 86400

    def paired(request, user, key):
        value = store.get_kv("google-device:" + user["id"])
        token = request.cookies.get(device_cookie)
        if not value or not token:
            return False
        expires, digest = json.loads(value)
        return expires > time.time() and secrets.compare_digest(digest, crypto.token_hash(key + token))


    def begin(request, kind, data, payload):
        handle = secrets.token_urlsafe(32)
        with lock:
            now = time.monotonic()
            for key in [k for k, v in pending.items() if v[0] <= now]:
                pending.pop(key)
            if len(pending) >= 1024:
                return JSONResponse({"detail": "Try again shortly."}, 429)
            pending[handle] = (now + 300, kind, data)
        response = payload if isinstance(payload, RedirectResponse) else JSONResponse(payload)
        response.set_cookie(cookie, handle, secure=True, httponly=True, samesite="lax", max_age=300, path="/")
        return response

    def consume(request, kind):
        with lock:
            expires, action, data = pending.pop(request.cookies.get(cookie), (0, "", {}))
        if expires <= time.monotonic() or kind != action:
            raise ValueError
        return data

    def authenticated(request, password, *, step_up=False):
        session = current(request)
        if not session or session.user["status"] != "active":
            raise AuthError("Sign in first.", 401)
        if session.google_workspace != step_up:
            raise AuthError("Unlock account settings first.", 403, "step_up")
        accounts._limit("enroll", ip_of(request), session.user["id"])
        if not crypto.verify_password(password, session.user["password_hash"]):
            raise AuthError("Enter your current InternPilot password.", 401)
        return session

    def finish(request, uid, mfa, response, method="provider", *, workspace_key=None, step_up=None):
        user = store.user(uid)
        if not user or user["status"] != "active" or not user["email_verified"]:
            raise ValueError
        if workspace_key:
            if (mfa or not owner_login_enabled() or not pinned_owner(user, user["email"])
                    or not workspace_key.startswith("identity:google:") or store.get_kv(workspace_key) != uid):
                raise ValueError
        elif not mfa and (user["role"] == "admin" or user["totp_enabled"]):
            raise ValueError
        token = accounts._new_session(uid, ip_of(request), request.headers.get("user-agent", ""), mfa=mfa,
                                      workspace_key=workspace_key, step_up=step_up)
        store.update_user(uid, last_login_at=int(time.time()))
        store.audit(uid, "session.signed_in", uid, {"method": method}, ip_of(request))
        set_session(response, token)
        return response

    @app.get("/gw/signin/options")
    def options(request: Request):
        s = current(request)
        return {"passkey": enabled, "providers": providers,
                "registered": bool(s and store.get_kv("passkey:" + s.user["id"]))}

    @app.post("/gw/signin/passkey/begin")
    def challenge(request: Request, body: dict):
        if not enabled:
            return JSONResponse({"detail": "Passkeys require HTTPS."}, 400)
        try:
            uv = UserVerificationRequirement.REQUIRED
            if body.get("register"):
                s = authenticated(request, body.get("password", ""))
                opts = generate_registration_options(rp_id=rp, rp_name="InternPilot", user_id=s.user["id"].encode(),
                    user_name=s.user["email"], authenticator_selection=AuthenticatorSelectionCriteria(
                        resident_key=ResidentKeyRequirement.REQUIRED, user_verification=uv))
                return begin(request, "register", (s.id, opts.challenge), json.loads(options_to_json(opts)))
            accounts._limit("verify", ip_of(request))
            auth = generate_authentication_options(rp_id=rp, user_verification=uv)
            return begin(request, "login", auth.challenge, json.loads(options_to_json(auth)))
        except AuthError as e:
            return err(e)

    @app.post("/gw/signin/passkey/finish")
    def complete(request: Request, body: dict):
        try:
            credential = body["credential"]
            if body.get("register"):
                sid, challenge = consume(request, "register")
                s = current(request)
                if not s or sid != s.id:
                    raise ValueError
                reg = verify_registration_response(credential=credential, expected_challenge=challenge,
                    expected_rp_id=rp, expected_origin=origin, require_user_verification=True)
                uid = s.user["id"]
                store.set_kv("passkey:" + uid, json.dumps([reg.credential_id.hex(),
                             reg.credential_public_key.hex(), reg.sign_count]))
                store.audit(uid, "passkey.registered", uid, {}, ip_of(request))
                return {"ok": True}
            challenge = consume(request, "login")
            from webauthn.helpers import base64url_to_bytes
            uid = base64url_to_bytes(credential["response"]["userHandle"]).decode()
            key = "passkey:" + uid
            original = store.get_kv(key)
            cid, pub, counter = json.loads(original or "[]")
            auth = verify_authentication_response(credential=credential, expected_challenge=challenge,
                expected_rp_id=rp, expected_origin=origin, credential_public_key=bytes.fromhex(pub),
                credential_current_sign_count=counter, require_user_verification=True)
            if auth.credential_id.hex() != cid or not store.run(update(kv).where(
                    kv.c.key == key, kv.c.value == original).values(value=json.dumps([cid, pub, auth.new_sign_count]))):
                raise ValueError
            return finish(request, uid, True, JSONResponse({"ok": True}), "passkey")
        except Exception:
            return JSONResponse({"detail": "Passkey verification failed. Try again or sign in with email."}, 401)

    def can_link(session):
        return (session.user["status"] == "active" and session.user["email_verified"]
                and (session.user["role"] != "admin" or (session.mfa and session.user["totp_enabled"])))

    @app.post("/gw/signin/{provider}/start")
    def start(provider: str, request: Request, body: dict):
        if provider not in providers:
            return JSONResponse({"detail": "Sign-in option unavailable."}, 404)
        try:
            accounts._limit("verify", ip_of(request))
            s = authenticated(request, body.get("password", "")) if body.get("link") else None
            if s and not can_link(s):
                raise AuthError("Finish account verification before linking a provider.", 403)
            if s and provider != "google" and (s.user["role"] == "admin" or s.user["totp_enabled"]):
                raise AuthError("Use a passkey for protected accounts.", 403)
        except AuthError as e:
            return err(e)
        nonce, state, verifier = [secrets.token_urlsafe(48) for _ in range(3)]
        params = dict(client_id=os.environ[f"INTERNPILOT_LOGIN_{provider.upper()}_ID"],
                      redirect_uri=f"{origin}/gw/signin/{provider}/callback", response_type="code",
                      scope="openid profile email", state=state, nonce=nonce, code_challenge_method="S256",
                      code_challenge=base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("="))
        if provider == "google":
            params.update(scope="openid email", prompt="select_account")
        return begin(request, provider, dict(sid=s.id if s else None, state=state, nonce=nonce, verifier=verifier),
                     {"url": PROVIDERS[provider][0] + "?" + urlencode(params)})

    @app.get("/gw/signin/{provider}/callback")
    def callback(provider: str, request: Request, state: str = "", code: str = ""):
        try:
            if provider not in providers or not code:
                raise ValueError
            flow = consume(request, provider)
            if state != flow["state"]:
                raise ValueError
            subject, email = _identity(provider, code, flow, f"{origin}/gw/signin/{provider}/callback")
            key = "identity:" + provider + ":" + subject
            if flow["sid"]:
                s = current(request)
                if not s or s.id != flow["sid"] or not can_link(s):
                    raise ValueError
                store.run(insert(kv).values(key=key, value=s.user["id"]))
                store.audit(s.user["id"], "identity.linked", provider, {}, ip_of(request))
                return RedirectResponse("/account?linked=1", 303)
            uid = store.get_kv(key)
            if provider == "google":
                # Email can suggest an account to link, never authorize it. Only the
                # signed issuer + subject can identify a returning Google user.
                user = store.user(uid) if uid else store.user_by_email(email) if email else None
                if not user or user["status"] != "active" or not user["email_verified"]:
                    raise ValueError
                if user["role"] == "admin" and not user["totp_enabled"]:
                    raise ValueError
                if pinned_owner(user, email):
                    if uid and owner_login_enabled():
                        return finish(request, uid, False, RedirectResponse("/", 303), "google-workspace",
                                      workspace_key=key)
                    if uid and paired(request, user, key):
                        return finish(request, uid, True, RedirectResponse("/", 303), "google-device")
                    step = "device" if uid else "connect"
                    return begin(request, "google-confirm", (user["id"], key, step, user["password_hash"], email),
                                 RedirectResponse("/login?google=" + step, 303))
                if not uid or user["totp_enabled"]:
                    step = "verify" if uid else "link-mfa" if user["totp_enabled"] else "link"
                    return begin(request, "google-confirm", (user["id"], key, step, user["password_hash"], email),
                                 RedirectResponse("/login?google=" + step, 303))
            return finish(request, uid, False, RedirectResponse("/", 303), provider)
        except Exception:
            return RedirectResponse("/login?identity=failed", 303)

    @app.post("/gw/signin/google/confirm")
    def confirm_google(request: Request, body: dict):
        try:
            uid, key, step, password_hash, email = consume(request, "google-confirm")
            user = store.user(uid)
            if (not user or user["status"] != "active" or not user["email_verified"]
                    or user["password_hash"] != password_hash or body.get("step") != step
                    or bool(user["totp_enabled"]) != (step != "link")
                    or (user["role"] == "admin" and not user["totp_enabled"])):
                raise ValueError
            owner = step in ("connect", "device")
            if owner and not pinned_owner(user, email):
                raise ValueError
            linking = step in ("link", "link-mfa", "connect")
            if linking or owner:
                accounts._limit("login", ip_of(request), user["email"])
                if not crypto.verify_password(body.get("password", ""), password_hash):
                    raise ValueError
            if not linking and store.get_kv(key) != uid:
                raise ValueError
            if user["totp_enabled"] and not owner:
                accounts._check_second_factor(user, body.get("code", ""), ip_of(request))
            if linking:
                store.run(insert(kv).values(key=key, value=uid))
                store.audit(uid, "identity.linked", "google", {}, ip_of(request))
            response = finish(request, uid, bool(user["totp_enabled"]), JSONResponse({"ok": True}),
                              "google-password" if owner else "google")
            if owner and body.get("remember") == "on":
                token = secrets.token_urlsafe(32)
                store.set_kv("google-device:" + uid, json.dumps(
                    [int(time.time()) + device_lifetime, crypto.token_hash(key + token)]))
                response.set_cookie(device_cookie, token, max_age=device_lifetime, secure=True,
                                    httponly=True, samesite="lax", path="/")
            return response
        except AuthError as e:
            if e.status == 429:
                return err(e)
        except Exception:
            pass
        return JSONResponse({"detail": "Verification failed or expired. Start again with Google."}, 401)

    @app.post("/gw/signin/google/admin")
    def admin_step_up(request: Request, body: dict):
        # Require the same second proof as the owner pairing flow, only at the admin boundary.
        try:
            s = authenticated(request, body.get("password", ""), step_up=True)
            return finish(request, s.user["id"], True, JSONResponse({"ok": True}), "google-password", step_up=s)
        except AuthError as e:
            return err(e)
        except ValueError:
            return JSONResponse({"detail": "Please sign in again with Google."}, 403)

    @app.post("/gw/signin/remove")
    def remove(request: Request, body: dict):
        try:
            s = authenticated(request, body.get("password", ""))
        except AuthError as e:
            return err(e)
        uid = s.user["id"]
        if body.get("passkey"):
            store.set_kv("passkey:" + uid, None)
        else:
            with store.tx() as conn:
                conn.execute(delete(sessions).where(sessions.c.user_id == uid,
                             sessions.c.id.in_(select(owner_sessions.c.session_id))))
                conn.execute(delete(kv).where(kv.c.key == "google-device:" + uid))
                conn.execute(delete(kv).where(kv.c.key.like("identity:%"), kv.c.value == uid))
        store.audit(uid, "identity.removed", uid, {}, ip_of(request))
        return {"ok": True}
