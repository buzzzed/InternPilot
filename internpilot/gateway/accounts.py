"""Accounts: invitation-only registration, sign-in, sessions, authenticator codes, verification and resets.

Every rule is enforced here, server-side; the web pages only call it. Messages that could reveal whether an email
has an account are the same either way (sign-in, password reset, waitlist).
"""
from __future__ import annotations

import json
import os
import secrets
import threading
import time
from collections import deque
from dataclasses import dataclass
from typing import Any

from sqlalchemy import delete, func, insert, select, update

from ..dashboard.auth import otpauth_uri, qr_svg_data_uri, totp_match, totp_secret
from . import crypto
from .store import Store, invitations, kv, new_id, owner_sessions, redemptions, sessions, tokens, users, waitlist

SESSION_DAYS, IDLE_DAYS = 30, 14
# The disciplines the request-access form offers (the homepage lists the same ones).
WAITLIST_FIELDS = ("Aerospace", "Biomedical", "Chemical", "Civil", "Computer / Software", "Electrical", "Environmental",
                   "Industrial", "Manufacturing", "Materials", "Mechanical", "Nuclear", "Other engineering")
VERIFY_HOURS, RESET_MINUTES = 48, 30
TERMS_VERSION = "beta-2026-12"
INVALID_LOGIN = "That email and password don't match an account."
INVALID_INVITE = "This invitation isn't valid. It may have expired, been used, or been revoked."


class AuthError(Exception):
    def __init__(self, message: str, status: int = 400, code: str = "") -> None:
        super().__init__(message)
        self.status, self.code = status, code


class Limiter:
    """Sliding-window limits kept in memory (one gateway process). Keys are things like 'login-ip:1.2.3.4'."""

    def __init__(self) -> None:
        self.hits: dict[str, deque[float]] = {}
        self.lock = threading.Lock()

    def hit(self, key: str, limit: int, window_s: int) -> bool:
        """Count one attempt; False when the key is over its limit."""
        now = time.time()
        with self.lock:
            q = self.hits.setdefault(key, deque())
            while q and q[0] < now - window_s:
                q.popleft()
            if len(q) >= limit:
                return False
            q.append(now)
            if len(self.hits) > 50_000:  # bounded memory under a flood of distinct keys
                for k in list(self.hits)[:10_000]:
                    self.hits.pop(k, None)
            return True

    def clear(self, key: str) -> None:
        with self.lock:
            self.hits.pop(key, None)


@dataclass
class Session:
    id: str
    user: dict[str, Any]
    mfa: bool
    google_workspace: bool = False


def pinned_owner(user: dict[str, Any], email: str | None) -> bool:
    if (user["role"] != "admin" or user["status"] != "active" or not user["email_verified"]
            or not user["totp_enabled"] or not isinstance(email, str) or email.lower() != user["email"]
            or not email.lower().endswith("@gmail.com")):
        return False
    pin = crypto.token_hash("|".join((user["id"], user["email"], user["password_hash"])))
    return secrets.compare_digest(pin, os.getenv("INTERNPILOT_GOOGLE_OWNER_PIN", ""))


def owner_login_enabled() -> bool:
    return os.getenv("INTERNPILOT_GOOGLE_OWNER_LOGIN") == "on"


def _email(raw: str) -> str:
    e = (raw or "").strip().lower()
    if len(e) > 254 or "@" not in e or e.startswith("@") or e.endswith("@") or " " in e or "." not in e.split("@")[-1]:
        raise AuthError("Enter a valid email address.")
    return e


class Accounts:
    def __init__(self, store: Store, keys: crypto.Keys, hostname: str = "InternPilot") -> None:
        self.store, self.keys, self.hostname = store, keys, hostname
        self.limits = Limiter()

    # ------------------------------------------------------------ rate limits
    def _limit(self, kind: str, ip: str, subject: str = "") -> None:
        # Per address and per account only: a server-wide bucket would let a few addresses lock everyone out.
        rules = {"login": [(f"login-ip:{ip}", 10, 900), (f"login-acct:{subject}", 8, 900)],
                 "register": [(f"reg-ip:{ip}", 10, 3600)],
                 "invite-check": [(f"inv-ip:{ip}", 20, 900)],
                 "forgot": [(f"forgot-ip:{ip}", 5, 3600), (f"forgot-acct:{subject}", 3, 3600)],
                 "waitlist": [(f"wait-ip:{ip}", 5, 3600), ("wait-all", 100, 3600)],
                 "enroll": [(f"enroll-acct:{subject}", 6, 900)],
                 "confirm": [(f"confirm-acct:{subject}", 6, 900)],
                 "mfa": [(f"mfa-acct:{subject}", 6, 900)],
                 "feedback": [(f"fb-acct:{subject}", 20, 3600)],
                 "verify": [(f"verify-ip:{ip}", 20, 3600)],
                 "billing": [(f"bill-acct:{subject}", 20, 3600)]}
        for key, n, window in rules[kind]:
            if not self.limits.hit(key, n, window):
                self.store.security("rate_limited", ip, subject[:80], {"kind": kind})
                raise AuthError(f"Too many attempts. Try again in {window // 60} minutes.", 429, "rate_limited")

    # ------------------------------------------------------------ invitations
    def create_invitation(self, actor: str, email: str | None = None, max_uses: int = 1, days: int | None = None,
                          note: str = "", waitlist_id: int | None = None) -> dict[str, Any]:
        """Returns the link token and the code once; only their hashes are kept."""
        if not 1 <= max_uses <= 50:
            raise AuthError("An invitation can be used 1 to 50 times.")
        days = days if days is not None else int(self.store.setting("invite_days"))
        if not 1 <= days <= 90:
            raise AuthError("An invitation lasts 1 to 90 days.")
        em = _email(email) if email else None
        token, code = crypto.new_token(), crypto.new_code()
        now = int(time.time())
        with self.store.tx() as conn:
            if waitlist_id is not None:
                row = conn.execute(select(waitlist).where(waitlist.c.id == waitlist_id)).mappings().first()
                if not row:
                    raise AuthError("Not found.", 404)
                if row["status"] in {"invited", "joined"}:
                    # Never replay the token or queue another email after a lost response.
                    return {"id": row["invitation_id"], "already_approved": True}
                if row["status"] != "pending":
                    raise AuthError("This request was declined.", 409)
                em, max_uses = row["email"], 1
            iid = conn.execute(insert(invitations).values(
                token_hash=crypto.token_hash(token), code_hash=crypto.token_hash(code), email=em, note=note[:200],
                max_uses=max_uses, uses=0, expires_at=now + days * 86400, created_by=actor, created_at=now,
                waitlist_id=waitlist_id)).inserted_primary_key[0]  # type: ignore[index]
            if waitlist_id is not None:
                conn.execute(update(waitlist).where(waitlist.c.id == waitlist_id).values(
                    status="invited", invitation_id=iid, decided_at=now))
        return {"id": iid, "token": token, "code": code, "email": em, "expires_at": now + days * 86400,
                "max_uses": max_uses}

    def deny_waitlist(self, wid: int) -> bool:
        """Serialize with approval and redemption. Preserve joined accounts and close legacy duplicates."""
        now = int(time.time())
        with self.store.tx() as conn:
            status = conn.execute(select(waitlist.c.status).where(waitlist.c.id == wid)).scalar()
            if status is None:
                raise AuthError("Not found.", 404)
            revoked = conn.execute(update(invitations).where(
                invitations.c.waitlist_id == wid, invitations.c.revoked_at.is_(None),
                invitations.c.uses < invitations.c.max_uses).values(revoked_at=now)).rowcount
            if status in {"denied", "joined"}:
                return bool(revoked)
            conn.execute(update(waitlist).where(waitlist.c.id == wid).values(status="denied", decided_at=now))
            return True

    def _find_invitation(self, conn: Any, invite: str) -> dict[str, Any] | None:
        invite = (invite or "").strip()
        if not invite or len(invite) > 100:
            return None
        h_tok, h_code = crypto.token_hash(invite), crypto.token_hash(crypto.normalize_code(invite))
        row = conn.execute(select(invitations).where(
            (invitations.c.token_hash == h_tok) | (invitations.c.code_hash == h_code))).first()
        if row and row.waitlist_id is not None:
            # Older gateways could leave duplicate or denied invitations unrevoked.
            current = conn.execute(select(waitlist.c.invitation_id).where(
                waitlist.c.id == row.waitlist_id, waitlist.c.status == "invited")).scalar()
            if current != row.id:
                return None
        return dict(row._mapping) if row else None

    @staticmethod
    def _usable(inv: dict[str, Any] | None, now: int) -> bool:
        return inv is not None and not inv["revoked_at"] and inv["expires_at"] > now and inv["uses"] < inv["max_uses"]

    def check_invitation(self, invite: str, ip: str) -> dict[str, Any]:
        """What the registration page may show before the form: whether it's valid and the email it is for."""
        self._limit("invite-check", ip)
        with self.store.engine.connect() as conn:
            inv = self._find_invitation(conn, invite)
        if not self._usable(inv, int(time.time())):
            self.store.security("invite_rejected", ip, "", {"stage": "check"})
            raise AuthError(INVALID_INVITE, 404, "invalid_invite")
        assert inv is not None
        return {"valid": True, "email": inv["email"], "registration_open": self._registration_open()}

    def _registration_open(self) -> bool:
        return bool(self.store.setting("registration_enabled"))

    def revoke_invitation(self, iid: int) -> bool:
        return self.store.run(update(invitations).where(invitations.c.id == iid, invitations.c.revoked_at.is_(None))
                              .values(revoked_at=int(time.time()))) > 0

    # ------------------------------------------------------------ registration
    def register(self, invite: str, email: str, password: str, name: str, accepted_terms: bool,
                 ip: str) -> dict[str, Any]:
        self._limit("register", ip)
        if not accepted_terms:
            raise AuthError("Please accept the beta terms and privacy notice to continue.")
        em = _email(email)
        problem = crypto.password_problem(password, em)
        if problem:
            raise AuthError(problem)
        name = " ".join((name or "").split())[:80]
        if not self._registration_open():
            raise AuthError("New accounts are paused right now. Try again later.", 403, "registration_closed")
        pw_hash = crypto.hash_password(password)  # before the transaction: it takes a moment
        now = int(time.time())
        uid = new_id()
        try:
            uid, inv = self._redeem(invite, em, pw_hash, name, now, uid)
        except AuthError as e:
            if e.code in {"invalid_invite", "invite_email", "full"}:
                self.store.security("invite_rejected", ip, "", {"reason": e.code})
            raise
        self.store.audit(uid, "account.created", uid, {"invitation": inv["id"]}, ip)
        return self.store.user(uid) or {}

    def _redeem(self, invite: str, em: str, pw_hash: str, name: str, now: int,
                uid: str) -> tuple[str, dict[str, Any]]:
        with self.store.tx() as conn:
            inv = self._find_invitation(conn, invite)
            if not self._usable(inv, now):
                raise AuthError(INVALID_INVITE, 400, "invalid_invite")
            assert inv is not None
            if inv["email"] and inv["email"] != em:
                raise AuthError("This invitation was sent to a different email address. Use that address.", 400,
                                "invite_email")
            if conn.execute(select(users.c.id).where(users.c.email == em)).first():
                # Same answer whether or not the address has an account would need email; the invitation holder
                # already proved they were invited, so a plain message is acceptable here.
                raise AuthError("An account with this email already exists. Sign in instead.", 409, "exists")
            cap = int(self.store.setting("max_users"))
            if self.store.beta_user_count(conn) >= cap:
                raise AuthError("The beta is full right now. Your invitation still works once a place opens.", 403,
                                "full")
            # The single statement that spends a use: it only succeeds while uses < max_uses, so two requests
            # racing for the last use cannot both win (and the transaction is BEGIN IMMEDIATE besides).
            spent = conn.execute(update(invitations).where(
                invitations.c.id == inv["id"], invitations.c.uses < invitations.c.max_uses,
                invitations.c.revoked_at.is_(None), invitations.c.expires_at > now,
            ).values(uses=invitations.c.uses + 1, last_used_at=now)).rowcount
            if spent != 1:
                raise AuthError(INVALID_INVITE, 400, "invalid_invite")
            verified = bool(inv["email"] and inv["emailed"])  # the link reached this inbox
            status = "pending" if self.store.setting("require_approval") else "active"
            conn.execute(insert(users).values(
                id=uid, email=em, name=name, password_hash=pw_hash, email_verified=int(verified), role="user",
                status=status, invitation_id=inv["id"], created_at=now, terms_version=TERMS_VERSION))
            conn.execute(insert(redemptions).values(invitation_id=inv["id"], user_id=uid, at=now))
            if inv["waitlist_id"]:
                conn.execute(update(waitlist).where(waitlist.c.id == inv["waitlist_id"]).values(status="joined"))
        return uid, inv

    # ------------------------------------------------------------ owner bootstrap
    def create_admin(self, email: str, password: str, name: str, user_id: str | None = None) -> dict[str, Any]:
        em = _email(email)
        problem = crypto.password_problem(password, em)
        if problem:
            raise AuthError(problem)
        uid = user_id or new_id()
        with self.store.tx() as conn:
            if conn.execute(select(users.c.id).where(users.c.role == "admin")).first():
                raise AuthError("An administrator already exists.", 409)
            conn.execute(insert(users).values(
                id=uid, email=em, name=" ".join(name.split())[:80], password_hash=crypto.hash_password(password),
                email_verified=1, role="admin", status="active", created_at=int(time.time()),
                terms_version=TERMS_VERSION))
        return self.store.user(uid) or {}

    # ------------------------------------------------------------ sign-in and sessions
    def login(self, email: str, password: str, code: str, ip: str, agent: str) -> tuple[str, dict[str, Any]]:
        em = (email or "").strip().lower()[:254]
        self._limit("login", ip, em)
        u = self.store.user_by_email(em) if em else None
        ok = crypto.verify_password(password or "", u["password_hash"] if u else None)
        if not ok or u is None:
            self.store.security("login_failed", ip, crypto.token_hash(em)[:16], {})
            time.sleep(0.4)
            raise AuthError(INVALID_LOGIN, 401, "invalid_login")
        if u["totp_enabled"]:
            if not code:
                raise AuthError("Enter the 6-digit code from your authenticator app.", 401, "mfa_required")
            self._check_second_factor(u, code, ip)
        if u["status"] == "suspended":
            raise AuthError("This account is suspended. Contact the beta administrator.", 403, "suspended")
        if crypto.needs_rehash(u["password_hash"]):
            self.store.update_user(u["id"], password_hash=crypto.hash_password(password))
        self.limits.clear(f"login-acct:{em}")
        self.store.update_user(u["id"], last_login_at=int(time.time()))
        token = self._new_session(u["id"], ip, agent, mfa=bool(u["totp_enabled"]))
        self.store.audit(u["id"], "session.signed_in", u["id"], {}, ip)
        return token, u

    def _check_second_factor(self, u: dict[str, Any], code: str, ip: str) -> None:
        self._limit("mfa", ip, u["id"])
        digits = "".join(ch for ch in code if ch.isdigit())
        secret = self.keys.open(u["totp_secret"])
        if len(digits) == 6 and secret:
            step = totp_match(secret, digits)
            if step is not None and self.store.run(update(users).where(
                users.c.id == u["id"], users.c.totp_secret == u["totp_secret"],
                func.coalesce(users.c.totp_last_step, 0) < step).values(totp_last_step=step)):
                return
        # A recovery code (single use)
        rc = crypto.normalize_code(code)
        hashes = json.loads(u["recovery_codes"] or "[]")
        h = crypto.token_hash(rc)
        if h in hashes:
            hashes.remove(h)
            if not self.store.run(update(users).where(
                    users.c.id == u["id"], users.c.recovery_codes == u["recovery_codes"]
            ).values(recovery_codes=json.dumps(hashes))):
                raise AuthError("Use a fresh recovery code.", 401, "mfa_invalid")
            self.store.audit(u["id"], "mfa.recovery_code_used", u["id"], {"left": len(hashes)}, ip)
            return
        self.store.security("mfa_failed", ip, u["id"], {})
        raise AuthError("That code didn't work. Use the newest code from your app.", 401, "mfa_invalid")

    def _new_session(self, user_id: str, ip: str, agent: str, mfa: bool, *,
                     workspace_key: str | None = None, step_up: Session | None = None) -> str:
        """A fresh random token every sign-in (no session fixation); only its hash is stored."""
        token = crypto.new_token()
        now = int(time.time())
        sid = crypto.token_hash(token)
        with self.store.tx() as conn:
            if step_up:
                # Consume the less-privileged session in the same write as its replacement.
                # Concurrent logout, unlink or password changes must invalidate the upgrade.
                u = conn.execute(select(users).where(users.c.id == user_id)).mappings().first()
                if (not mfa or not step_up.google_workspace or not u or not pinned_owner(dict(u), u["email"])
                        or u["password_hash"] != step_up.user["password_hash"]
                        or not conn.execute(delete(sessions).where(sessions.c.id == step_up.id,
                                                                   sessions.c.user_id == user_id)).rowcount):
                    raise ValueError
            conn.execute(insert(sessions).values(id=sid, user_id=user_id, created_at=now, seen_at=now,
                         expires_at=now + SESSION_DAYS * 86400, ip=ip[:64], agent=(agent or "")[:160], mfa=int(mfa)))
            if workspace_key:
                conn.execute(insert(owner_sessions).values(session_id=sid, identity_key=workspace_key))
        return token

    def session(self, token: str | None) -> Session | None:
        if not token or len(token) > 100:
            return None
        sid = crypto.token_hash(token)
        row = self.store.one(select(sessions).where(sessions.c.id == sid))
        now = int(time.time())
        if not row or row["expires_at"] <= now or row["seen_at"] < now - IDLE_DAYS * 86400:
            if row:
                self.store.run(delete(sessions).where(sessions.c.id == sid))
            return None
        u = self.store.user(row["user_id"])
        if not u or u["status"] == "suspended":
            return None
        workspace = False
        if not row["mfa"]:
            link = self.store.one(select(owner_sessions).where(owner_sessions.c.session_id == sid))
            if link:
                key = link["identity_key"]
                if not (owner_login_enabled() and pinned_owner(u, u["email"])
                        and key.startswith("identity:google:") and self.store.get_kv(key) == u["id"]):
                    return None
                workspace = True
            elif u["totp_enabled"]:
                return None
        if now - row["seen_at"] > 300:
            self.store.run(update(sessions).where(sessions.c.id == sid).values(seen_at=now))
        return Session(sid, u, bool(row["mfa"]), workspace)

    def sign_out(self, token: str | None, everywhere: bool = False) -> None:
        s = self.session(token)
        if not s:
            return
        if everywhere:
            self.revoke_all(s.user["id"])
        else:
            self.store.run(delete(sessions).where(sessions.c.id == s.id))

    def list_sessions(self, user_id: str, current: str | None = None) -> list[dict[str, Any]]:
        rows = self.store.all(select(sessions).where(sessions.c.user_id == user_id).order_by(sessions.c.seen_at.desc()))
        return [{"id": r["id"][:16], "created_at": r["created_at"], "seen_at": r["seen_at"], "ip": r["ip"],
                 "agent": r["agent"], "current": r["id"] == current} for r in rows]

    def revoke_session(self, user_id: str, short_id: str) -> bool:
        if len(short_id) != 16 or any(ch not in "0123456789abcdef" for ch in short_id):
            return False
        with self.store.tx() as conn:
            removed = conn.execute(delete(sessions).where(sessions.c.user_id == user_id,
                                   sessions.c.id.like(short_id + "%"))).rowcount
            if removed:
                conn.execute(delete(kv).where(kv.c.key == "google-device:" + user_id))
            return bool(removed)

    def revoke_all(self, user_id: str, keep: str | None = None) -> int:
        stmt = delete(sessions).where(sessions.c.user_id == user_id)
        if keep:
            stmt = stmt.where(sessions.c.id != keep)
        with self.store.tx() as conn:
            conn.execute(delete(kv).where(kv.c.key == "google-device:" + user_id))
            return conn.execute(stmt).rowcount

    # ------------------------------------------------------------ password
    def change_password(self, user_id: str, current: str, new: str, keep_session: str | None, ip: str) -> None:
        u = self.store.user(user_id)
        if not u or not crypto.verify_password(current, u["password_hash"]):
            self.store.security("password_change_failed", ip, user_id, {})
            raise AuthError("Your current password isn't right.", 401)
        problem = crypto.password_problem(new, u["email"])
        if problem:
            raise AuthError(problem)
        self.store.update_user(user_id, password_hash=crypto.hash_password(new))
        self.revoke_all(user_id, keep=keep_session)  # every other device signs in again
        self.store.audit(user_id, "password.changed", user_id, {}, ip)

    def _one_time(self, purpose: str, user_id: str, email: str, seconds: int) -> str:
        token = crypto.new_token()
        now = int(time.time())
        with self.store.tx() as conn:
            conn.execute(delete(tokens).where(tokens.c.user_id == user_id, tokens.c.purpose == purpose,
                                              tokens.c.used_at.is_(None)))
            conn.execute(insert(tokens).values(hash=crypto.token_hash(token), purpose=purpose, user_id=user_id,
                                               email=email, created_at=now, expires_at=now + seconds))
        return token

    def _spend(self, purpose: str, token: str) -> dict[str, Any]:
        now = int(time.time())
        h = crypto.token_hash((token or "").strip()[:100])
        with self.store.tx() as conn:
            row = conn.execute(select(tokens).where(tokens.c.hash == h, tokens.c.purpose == purpose)).first()
            if not row or row.used_at or row.expires_at <= now:
                raise AuthError("This link has expired or was already used. Ask for a new one.", 400, "bad_token")
            conn.execute(update(tokens).where(tokens.c.hash == h).values(used_at=now))
            return dict(row._mapping)

    def reset_token(self, user_id: str) -> str:
        u = self.store.user(user_id) or {}
        return self._one_time("reset", user_id, u.get("email", ""), RESET_MINUTES * 60)

    def forgot(self, email: str, ip: str) -> tuple[dict[str, Any], str] | None:
        """(user, token) when a reset email should go out; None otherwise. The caller answers the same either way."""
        em = (email or "").strip().lower()[:254]
        self._limit("forgot", ip, em)
        u = self.store.user_by_email(em) if em else None
        if not u or not u["email_verified"] or u["status"] == "suspended":
            return None
        return u, self.reset_token(u["id"])

    def reset(self, token: str, password: str, ip: str) -> dict[str, Any]:
        row = self._spend("reset", token)
        u = self.store.user(row["user_id"])
        if not u or u["email"] != row["email"]:
            raise AuthError("This link has expired or was already used. Ask for a new one.", 400, "bad_token")
        problem = crypto.password_problem(password, u["email"])
        if problem:
            raise AuthError(problem)
        self.store.update_user(u["id"], password_hash=crypto.hash_password(password))
        self.revoke_all(u["id"])
        self.store.audit(u["id"], "password.reset", u["id"], {}, ip)
        return u

    def verify_token(self, user_id: str) -> str:
        u = self.store.user(user_id) or {}
        return self._one_time("verify", user_id, u.get("email", ""), VERIFY_HOURS * 3600)

    def verify(self, token: str, ip: str) -> dict[str, Any]:
        self._limit("verify", ip)
        row = self._spend("verify", token)
        u = self.store.user(row["user_id"])
        if not u or u["email"] != row["email"]:
            raise AuthError("This link has expired or was already used. Ask for a new one.", 400, "bad_token")
        self.store.update_user(u["id"], email_verified=1)
        self.store.audit(u["id"], "email.verified", u["id"], {}, ip)
        return u

    # ------------------------------------------------------------ authenticator app
    def mfa_begin(self, session: Session, password: str, ip: str) -> dict[str, Any]:
        u = session.user
        user_id = u["id"]
        self._limit("enroll", ip, user_id)
        if u["totp_enabled"]:
            raise AuthError("An authenticator is already active. Sign in again.", 409)
        if not crypto.verify_password(password, u["password_hash"]):
            self.store.security("mfa_password_failed", ip, user_id, {})
            raise AuthError("Enter the current InternPilot password for this signed-in account.", 401)
        secret = totp_secret()
        pending = json.dumps([session.id, int(time.time()) + 600, secret])
        self.store.set_kv(f"pending_totp:{user_id}", self.keys.seal(pending))
        uri = otpauth_uri(secret, u["email"])
        return {"secret": secret, "uri": uri, "qr": qr_svg_data_uri(uri)}

    def mfa_enable(self, session: Session, code: str, ip: str) -> tuple[list[str], str]:
        user_id = session.user["id"]
        self._limit("confirm", ip, user_id)
        key = f"pending_totp:{user_id}"
        sealed = self.store.get_kv(key)
        pending = self.keys.open(sealed)
        expired = AuthError("Setup expired or restarted. Start again in this tab.", 409, "setup_expired")
        if not pending or not pending.startswith("["):  # discard legacy, unbound challenges
            raise expired
        sid, expires, secret = json.loads(pending)
        if sid != session.id or expires <= time.time():
            raise expired
        step = totp_match(secret, code)
        if step is None:
            raise AuthError("That code didn't match. Check the app shows InternPilot and try the newest code.")
        codes = [crypto.new_code() for _ in range(8)]
        token = crypto.new_token()
        # Commit enrollment and rotate the cookie together. Losing the race must never replace the factor.
        with self.store.tx() as conn:
            if not conn.execute(delete(kv).where(kv.c.key == key, kv.c.value == sealed)).rowcount:
                raise expired
            if not conn.execute(update(sessions).where(sessions.c.id == sid, sessions.c.user_id == user_id)
                                .values(id=crypto.token_hash(token), mfa=1)).rowcount:
                raise expired
            if not conn.execute(update(users).where(users.c.id == user_id, users.c.totp_enabled == 0,
                                                    users.c.password_hash == session.user["password_hash"]).values(
                    totp_secret=self.keys.seal(secret), totp_enabled=1, totp_last_step=step,
                    recovery_codes=json.dumps([crypto.token_hash(c) for c in codes]))).rowcount:
                raise expired
            conn.execute(delete(sessions).where(sessions.c.user_id == user_id, sessions.c.id != crypto.token_hash(token)))
        self.store.audit(user_id, "mfa.enabled", user_id, {}, ip)
        return codes, token

    def mfa_disable(self, user_id: str, password: str, ip: str) -> None:
        u = self.store.user(user_id)
        if not u or not crypto.verify_password(password, u["password_hash"]):
            raise AuthError("Your password isn't right.", 401)
        if u["role"] == "admin":
            raise AuthError("Administrators always use an authenticator app.", 403)
        self.store.update_user(user_id, totp_secret=None, totp_enabled=0, totp_last_step=None, recovery_codes=None)
        self.store.audit(user_id, "mfa.disabled", user_id, {}, ip)

    # ------------------------------------------------------------ waitlist
    def join_waitlist(self, email: str, name: str, school: str, note: str, ip: str, field: str = "",
                      trap: str = "") -> None:
        """Adds a request for an invitation. It grants nothing: the administrator approves or declines it.

        `field` is the person's engineering discipline (one of WAITLIST_FIELDS, kept at the head of the note so the
        admin sees it). `trap` is a form field people never see: a request that fills it is answered like any other
        and not kept."""
        self._limit("waitlist", ip)
        if not self.store.setting("waitlist_enabled"):
            raise AuthError("The waitlist is closed right now.", 403)
        em = _email(email)
        if field and field not in WAITLIST_FIELDS:
            raise AuthError("Choose your field from the list.")
        if trap.strip():
            self.store.security("waitlist_trap", ip, "", {})
            return
        exists = self.store.one(select(waitlist.c.id).where(waitlist.c.email == em))
        if exists or self.store.user_by_email(em):
            return  # same answer: no way to learn who has asked or has an account
        text = note.strip()
        if field:
            text = f"Field: {field}" + (f"\n{text}" if text else "")
        self.store.run(insert(waitlist).prefix_with("OR IGNORE").values(email=em, name=" ".join(name.split())[:80],
                                               school=" ".join(school.split())[:120], note=text[:700],
                                               status="pending", created_at=int(time.time())))

    def counts(self) -> dict[str, int]:
        with self.store.engine.connect() as c:
            def n(stmt: Any) -> int:
                return int(c.execute(stmt).scalar() or 0)
            return {"users": n(select(func.count()).select_from(users).where(users.c.role != "admin")),
                    "sessions": n(select(func.count()).select_from(sessions)),
                    "waitlist": n(select(func.count()).select_from(waitlist).where(waitlist.c.status == "pending"))}
