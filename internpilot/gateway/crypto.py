"""Passwords, tokens and keys for the gateway.

* Passwords: Argon2id (OWASP's first choice; m=19 MiB, t=2, p=1, the OWASP minimum that suits a small server).
  Hashes from the earlier single-user sign-in (scrypt) still verify and are upgraded on the next sign-in.
* Tokens (sessions, invitations, verification and reset links): 256 random bits; only their SHA-256 is stored, so a
  copy of the database cannot be used to sign in or redeem anything.
* Invitation codes: 12 characters from a 31-letter alphabet (about 59 bits), shown grouped as XXXX-XXXX-XXXX.
* Keys: one master key (INTERNPILOT_SECRET_KEY) encrypts authenticator secrets and derives a separate key for each
  person's agent (HKDF), so no agent can decrypt another's secrets file.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import re
import secrets

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError
from cryptography.fernet import Fernet, InvalidToken
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from ..dashboard.auth import check_password as _check_scrypt

_PH = PasswordHasher(time_cost=2, memory_cost=19 * 1024, parallelism=1, hash_len=32, salt_len=16)
# Verified against when the email is unknown, so a missing account takes as long as a wrong password.
_DUMMY = _PH.hash(secrets.token_hex(16))
CODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"  # no 0/O, 1/I
MIN_PASSWORD, MAX_PASSWORD = 12, 256


def hash_password(password: str) -> str:
    return _PH.hash(password)


def verify_password(password: str, stored: str | None) -> bool:
    if not stored:
        try:
            _PH.verify(_DUMMY, password)
        except VerificationError:
            pass
        return False
    if stored.startswith("scrypt$"):
        return _check_scrypt(password, stored)
    try:
        return _PH.verify(stored, password)
    except (VerifyMismatchError, VerificationError, InvalidHashError):
        return False


def needs_rehash(stored: str) -> bool:
    if stored.startswith("scrypt$"):
        return True
    try:
        return _PH.check_needs_rehash(stored)
    except InvalidHashError:
        return True


COMMON = {"password", "passw0rd", "internpilot", "qwerty", "letmein", "welcome", "iloveyou", "admin", "123456",
          "12345678", "123456789", "1234567890", "abc123", "football", "baseball", "dragon", "monkey", "sunshine"}


def password_problem(password: str, email: str = "") -> str | None:
    """Why a new password is refused (NIST 800-63B style: length, not composition rules), or None."""
    if len(password) < MIN_PASSWORD:
        return f"Use at least {MIN_PASSWORD} characters. A short sentence works well."
    if len(password) > MAX_PASSWORD:
        return f"Use at most {MAX_PASSWORD} characters."
    low = password.lower()
    base = re.sub(r"^[\d\W_]+|[\d\W_]+$", "", low)  # "Password1234!" is still "password"
    if low in COMMON or base in COMMON or (low.isdigit() and len(set(low)) < 6):
        return "That password is too common. Pick something only you would think of."
    if len(set(password)) < 5:
        return "That password repeats too few characters."
    local = email.split("@")[0].lower()
    if local and len(local) >= 4 and local in low:
        return "Don't build the password from your email address."
    return None


def new_token() -> str:
    return secrets.token_urlsafe(32)


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def new_code() -> str:
    raw = "".join(secrets.choice(CODE_ALPHABET) for _ in range(12))
    return f"{raw[:4]}-{raw[4:8]}-{raw[8:]}"


def normalize_code(code: str) -> str:
    raw = "".join(ch for ch in code.upper() if ch.isalnum())
    return f"{raw[:4]}-{raw[4:8]}-{raw[8:12]}" if len(raw) == 12 else raw


def safe_equal(a: str, b: str) -> bool:
    return hmac.compare_digest(a.encode(), b.encode())


class Keys:
    """The master key's uses: encrypting small secrets in gateway.db and deriving per-agent keys."""

    def __init__(self, master: str) -> None:
        if len(master) < 32:
            raise ValueError("INTERNPILOT_SECRET_KEY must be at least 32 characters")
        self._master = master.encode()
        self._fernet = Fernet(self._derive(b"gateway-db-v1"))

    def _derive(self, info: bytes) -> bytes:
        raw = HKDF(algorithm=hashes.SHA256(), length=32, salt=b"internpilot-gateway", info=info).derive(self._master)
        return base64.urlsafe_b64encode(raw)

    def agent_key(self, user_id: str) -> str:
        """The INTERNPILOT_SECRET_KEY one person's agent gets: its own, never the master."""
        return self._derive(b"agent:" + user_id.encode()).decode()

    def seal(self, text: str) -> str:
        return self._fernet.encrypt(text.encode()).decode()

    def open(self, sealed: str | None) -> str | None:
        if not sealed:
            return None
        try:
            return self._fernet.decrypt(sealed.encode()).decode()
        except InvalidToken:
            return None
