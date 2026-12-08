"""Signing in when the dashboard is reachable from the internet (the cloud server).

Locally the dashboard trusts whoever can reach 127.0.0.1 and hands its session cookie out with the page. With
INTERNPILOT_PUBLIC_URL set (https://...) that stops: every page, API call and live stream needs a session that
was started by signing in with a password and a six-digit code from an authenticator app (TOTP, RFC 6238).

* First visit: the server writes a single-use setup token to data/.setup_token (readable only by the server
  account). /setup?token=... lets the owner choose a password and enrol the authenticator; the token is then gone.
* Passwords are stored as scrypt hashes; codes are accepted once (a replayed code is refused).
* Sessions: a random 256-bit token in an HttpOnly, Secure, SameSite=Lax cookie; only its SHA-256 is stored.
  They end after 30 days, or 14 days unused, or at Sign out.
* Failed sign-ins: at most 5 per address per 15 minutes and 20 overall per hour; each failure is slowed down.

Everything lives in data/.login.json (mode 0600), so a backup restores the account with the data.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import html
import json
import os
import secrets
import struct
import tempfile
import threading
import time
from collections import deque
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlparse

SESSION_DAYS = 30
IDLE_DAYS = 14
MIN_PASSWORD = 12
PER_IP_FAILURES, PER_IP_WINDOW = 5, 15 * 60
GLOBAL_FAILURES, GLOBAL_WINDOW = 20, 60 * 60
ISSUER = "InternPilot"


# ------------------------------------------------------------ primitives
def hash_password(password: str, salt: bytes | None = None) -> str:
    salt = salt or os.urandom(16)
    n, r, p = 2**15, 8, 1
    h = hashlib.scrypt(password.encode(), salt=salt, n=n, r=r, p=p, maxmem=64 * 1024 * 1024, dklen=32)
    return f"scrypt${n}${r}${p}${salt.hex()}${h.hex()}"


def check_password(password: str, stored: str) -> bool:
    try:
        _, n, r, p, salt, want = stored.split("$")
        h = hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt), n=int(n), r=int(r), p=int(p),
                           maxmem=64 * 1024 * 1024, dklen=32)
    except (ValueError, TypeError):
        return False
    return hmac.compare_digest(h.hex(), want)


def totp_secret() -> str:
    return base64.b32encode(os.urandom(20)).decode().rstrip("=")


def totp_code(secret: str, step: int) -> str:
    key = base64.b32decode(secret + "=" * (-len(secret) % 8))
    digest = hmac.new(key, struct.pack(">Q", step), hashlib.sha1).digest()
    o = digest[-1] & 0x0F
    return f"{(struct.unpack('>I', digest[o:o + 4])[0] & 0x7FFFFFFF) % 1_000_000:06d}"


def totp_match(secret: str, code: str, now: float | None = None) -> int | None:
    """The time step the code belongs to (allowing one step of clock drift either way), or None."""
    code = "".join(ch for ch in code if ch.isdigit())
    if len(code) != 6:
        return None
    step = int((now if now is not None else time.time()) // 30)
    for s in (step, step - 1, step + 1):
        if hmac.compare_digest(totp_code(secret, s), code):
            return s
    return None


def otpauth_uri(secret: str, account: str) -> str:
    return (f"otpauth://totp/{quote(ISSUER)}:{quote(account)}?secret={secret}&issuer={quote(ISSUER)}"
            "&algorithm=SHA1&digits=6&period=30")


def qr_svg_data_uri(text: str) -> str:
    try:
        import qrcode
        import qrcode.image.svg
    except ImportError:  # the code can still be typed in by hand
        return ""
    img = qrcode.make(text, image_factory=qrcode.image.svg.SvgPathFillImage, box_size=8, border=2)
    return "data:image/svg+xml;base64," + base64.b64encode(img.to_string()).decode()


def _write_private(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=path.name + ".")
    with os.fdopen(fd, "w") as f:
        f.write(text)
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)


class TooManyAttempts(Exception):
    pass


# ------------------------------------------------------------ the account
class CloudAuth:
    COOKIE = "ip_session"

    def __init__(self, data_dir: Path, public_url: str) -> None:
        u = urlparse(public_url)
        if u.scheme not in ("https", "http") or not u.hostname:
            raise ValueError(f"INTERNPILOT_PUBLIC_URL must be an https:// URL, not {public_url!r}")
        self.public_url = public_url.rstrip("/")
        self.origin = f"{u.scheme}://{u.netloc}".lower()
        self.hostname = u.hostname.lower()
        self.secure = u.scheme == "https"
        self.path = Path(data_dir) / ".login.json"
        self.setup_path = Path(data_dir) / ".setup_token"
        self.lock = threading.Lock()
        self.failures: dict[str, deque[float]] = {}
        self.all_failures: deque[float] = deque()
        if not self.configured():
            self.ensure_setup_token()

    # -------------------------------------------------------- storage
    def _load(self) -> dict[str, Any]:
        try:
            return json.loads(self.path.read_text())
        except (FileNotFoundError, ValueError):
            return {}

    def _save(self, data: dict[str, Any]) -> None:
        _write_private(self.path, json.dumps(data, indent=1))

    def configured(self) -> bool:
        d = self._load()
        return bool(d.get("password") and d.get("totp"))

    # -------------------------------------------------------- first-time setup
    def ensure_setup_token(self) -> str:
        try:
            pending = json.loads(self.setup_path.read_text())
            if pending.get("token") and pending.get("totp"):
                return pending["token"]
        except (FileNotFoundError, ValueError):
            pass
        pending = {"token": secrets.token_urlsafe(24), "totp": totp_secret(), "created": time.time()}
        _write_private(self.setup_path, json.dumps(pending))
        return pending["token"]

    def pending_setup(self, token: str) -> dict[str, Any] | None:
        if self.configured():
            return None
        try:
            pending = json.loads(self.setup_path.read_text())
        except (FileNotFoundError, ValueError):
            return None
        if not token or not hmac.compare_digest(str(pending.get("token", "")), token):
            return None
        return pending

    def complete_setup(self, token: str, password: str, password2: str, code: str, ip: str) -> str:
        """Returns a new session token. Raises ValueError with a message the page can show."""
        with self.lock:
            self._throttle(ip)
            pending = self.pending_setup(token)
            if pending is None:
                self._failed(ip)
                raise ValueError("This setup link is no longer valid.")
            if len(password) < MIN_PASSWORD:
                raise ValueError(f"Use at least {MIN_PASSWORD} characters.")
            if password != password2:
                raise ValueError("The two passwords don't match.")
            step = totp_match(pending["totp"], code)
            if step is None:
                self._failed(ip)
                raise ValueError("That code didn't match. Check the authenticator app's clock and try the newest code.")
            self._save({"password": hash_password(password), "totp": pending["totp"], "last_step": step,
                        "created": time.time(), "sessions": {}})
            self.setup_path.unlink(missing_ok=True)
            return self._new_session_locked("setup")

    # -------------------------------------------------------- sign in / sessions
    def _throttle(self, ip: str) -> None:
        now = time.time()
        q = self.failures.setdefault(ip, deque())
        while q and now - q[0] > PER_IP_WINDOW:
            q.popleft()
        while self.all_failures and now - self.all_failures[0] > GLOBAL_WINDOW:
            self.all_failures.popleft()
        if len(q) >= PER_IP_FAILURES or len(self.all_failures) >= GLOBAL_FAILURES:
            raise TooManyAttempts("Too many attempts. Wait 15 minutes and try again.")

    def _failed(self, ip: str) -> None:
        now = time.time()
        self.failures.setdefault(ip, deque()).append(now)
        self.all_failures.append(now)

    def sign_in(self, password: str, code: str, ip: str, agent: str = "") -> str:
        with self.lock:
            self._throttle(ip)
            d = self._load()
            ok_pw = bool(d.get("password")) and check_password(password, d["password"])
            step = totp_match(d.get("totp", ""), code) if d.get("totp") else None
            if not ok_pw or step is None or step <= int(d.get("last_step", -1)):
                self._failed(ip)
                time.sleep(0.4)
                raise ValueError("Wrong password or code.")
            d["last_step"] = step
            self._save(d)
            return self._new_session_locked(agent)

    def _new_session_locked(self, agent: str) -> str:
        d = self._load()
        token = secrets.token_urlsafe(32)
        now = time.time()
        sessions = {k: v for k, v in d.get("sessions", {}).items() if self._alive(v, now)}
        sessions[hashlib.sha256(token.encode()).hexdigest()] = {"created": now, "seen": now, "agent": agent[:120]}
        d["sessions"] = sessions
        self._save(d)
        return token

    @staticmethod
    def _alive(s: dict[str, Any], now: float) -> bool:
        return now - s.get("created", 0) < SESSION_DAYS * 86400 and now - s.get("seen", 0) < IDLE_DAYS * 86400

    def check(self, token: str | None) -> bool:
        if not token:
            return False
        key = hashlib.sha256(token.encode()).hexdigest()
        with self.lock:
            d = self._load()
            s = d.get("sessions", {}).get(key)
            now = time.time()
            if not s or not self._alive(s, now):
                return False
            if now - s.get("seen", 0) > 3600:  # write at most hourly
                s["seen"] = now
                self._save(d)
            return True

    def sign_out(self, token: str | None, everywhere: bool = False) -> None:
        with self.lock:
            d = self._load()
            if everywhere:
                d["sessions"] = {}
            elif token:
                d.get("sessions", {}).pop(hashlib.sha256(token.encode()).hexdigest(), None)
            self._save(d)

    def sessions(self) -> list[dict[str, Any]]:
        now = time.time()
        return [{"created": v["created"], "seen": v["seen"], "agent": v.get("agent", "")}
                for v in self._load().get("sessions", {}).values() if self._alive(v, now)]

    def cookie_kwargs(self) -> dict[str, Any]:
        return {"key": self.COOKIE, "httponly": True, "secure": self.secure, "samesite": "lax", "path": "/",
                "max_age": SESSION_DAYS * 86400}


# ------------------------------------------------------------ pages (no scripts: the CSP allows none inline)
_STYLE = """
:root{color-scheme:dark}*{box-sizing:border-box}
body{margin:0;min-height:100vh;display:grid;place-items:center;background:#0c0c0c;color:#ededed;
font:14px/1.5 Inter,ui-sans-serif,system-ui,-apple-system,"Segoe UI",sans-serif;-webkit-font-smoothing:antialiased}
main{width:min(380px,calc(100vw - 32px))}
.mark{display:flex;align-items:center;gap:8px;margin-bottom:28px;font-size:15px;font-weight:600;letter-spacing:-.03em}
h1{font-size:22px;font-weight:500;letter-spacing:-.03em;margin:0 0 6px}
p{color:#a1a1a1;margin:0 0 20px}
label{display:block;font-size:12.5px;color:#a1a1a1;margin:14px 0 6px}
input{width:100%;height:40px;border-radius:10px;border:1px solid rgba(255,255,255,.1);background:rgba(255,255,255,.04);
color:#ededed;padding:0 12px;font:inherit;outline:none}
input:focus{border-color:rgba(255,255,255,.35)}
button{margin-top:22px;width:100%;height:40px;border:0;border-radius:10px;background:#ededed;color:#0c0c0c;
font:inherit;font-weight:500;cursor:pointer}
button:hover{background:#fff}
.err{margin-top:14px;padding:10px 12px;border-radius:10px;background:rgba(229,72,77,.12);color:#ff9592;font-size:13px}
.qr{display:block;width:180px;height:180px;margin:6px 0 10px;border-radius:12px;background:#fff;padding:6px}
code{font:12px ui-monospace,SFMono-Regular,Menlo,monospace;color:#ededed;word-break:break-all}
small{display:block;color:#707070;font-size:12px;margin-top:18px}
"""

_LOGO = ('<svg width="20" height="20" viewBox="0 0 32 32" aria-hidden="true">'  # the mark from web/src/components/Logo.tsx
         '<path d="M28 4 4 15.6l11.2 3Z" fill="#ededed"/><path d="M28 4 17.2 20.4 14.6 28Z" fill="#ededed" opacity=".62"/></svg>')


def _page(title: str, body: str) -> str:
    return (f'<!doctype html><html lang="en"><head><meta charset="utf-8">'
            f'<meta name="viewport" content="width=device-width,initial-scale=1"><meta name="robots" content="noindex">'
            f"<title>{html.escape(title)} · InternPilot</title><style>{_STYLE}</style></head><body><main>"
            f'<div class="mark">{_LOGO}InternPilot</div>{body}</main></body></html>')


def login_page(error: str | None = None) -> str:
    err = f'<div class="err" role="alert">{html.escape(error)}</div>' if error else ""
    return _page("Sign in", f"""
<h1>Sign in</h1><p>Your agent keeps working while you're away.</p>
<form method="post" action="/login">
<label for="pw">Password</label><input id="pw" name="password" type="password" autocomplete="current-password" required autofocus>
<label for="code">Authenticator code</label><input id="code" name="code" inputmode="numeric" autocomplete="one-time-code" pattern="[0-9 ]*" maxlength="7" required>
{err}<button type="submit">Sign in</button></form>""")


def setup_page(auth: CloudAuth, token: str, error: str | None = None) -> str:
    pending = auth.pending_setup(token)
    if pending is None:
        return _page("Setup", "<h1>This link has expired</h1><p>The account is already set up. "
                              '<a href="/login" style="color:#ededed">Sign in</a>.</p>')
    uri = otpauth_uri(pending["totp"], auth.hostname)
    qr = qr_svg_data_uri(uri)
    qr_html = f'<img class="qr" src="{qr}" alt="QR code for your authenticator app">' if qr else ""
    err = f'<div class="err" role="alert">{html.escape(error)}</div>' if error else ""
    return _page("Set up", f"""
<h1>Set up your account</h1><p>Only you can sign in. Choose a password, then add InternPilot to an authenticator
app (iPhone Passwords, Google Authenticator, 1Password…).</p>
<form method="post" action="/setup">
<input type="hidden" name="token" value="{html.escape(token)}">
<label for="pw">Password (at least {MIN_PASSWORD} characters)</label>
<input id="pw" name="password" type="password" autocomplete="new-password" minlength="{MIN_PASSWORD}" required autofocus>
<label for="pw2">Repeat password</label>
<input id="pw2" name="password2" type="password" autocomplete="new-password" minlength="{MIN_PASSWORD}" required>
<label>Scan with your authenticator app</label>{qr_html}
<small style="margin-top:0">On this phone? <a href="{html.escape(uri)}" style="color:#ededed">Add to authenticator</a>.
Or enter the key by hand: <code>{pending["totp"]}</code></small>
<label for="code">Code shown by the app</label>
<input id="code" name="code" inputmode="numeric" autocomplete="one-time-code" pattern="[0-9 ]*" maxlength="7" required>
{err}<button type="submit">Create account</button></form>""")
