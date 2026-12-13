"""Outgoing email for invitations, address verification and password resets.

Sent over SMTP with TLS when INTERNPILOT_SMTP_HOST is set (any mailbox that allows SMTP: a Gmail or Outlook account
with an app password, or a transactional provider's SMTP relay). Until then nothing leaves the server: messages are
held in the outbox, and the admin dashboard shows invitation links to copy and send yourself. No paid service is
used unless you configure one.

    INTERNPILOT_SMTP_HOST, INTERNPILOT_SMTP_PORT (587 STARTTLS, or 465 TLS), INTERNPILOT_SMTP_USER,
    INTERNPILOT_SMTP_PASSWORD, INTERNPILOT_MAIL_FROM ("InternPilot <beta@example.com>")
"""
from __future__ import annotations

import logging
import os
import smtplib
import ssl
import threading
import time
from email.message import EmailMessage

from sqlalchemy import insert

from .store import Store, outbox

log = logging.getLogger(__name__)


class Mailer:
    def __init__(self, store: Store) -> None:
        self.store = store
        self.host = os.environ.get("INTERNPILOT_SMTP_HOST", "").strip()
        self.port = int(os.environ.get("INTERNPILOT_SMTP_PORT", "587") or 587)
        self.user = os.environ.get("INTERNPILOT_SMTP_USER", "")
        self.password = os.environ.get("INTERNPILOT_SMTP_PASSWORD", "")
        self.sender = os.environ.get("INTERNPILOT_MAIL_FROM", "") or self.user

    @property
    def configured(self) -> bool:
        return bool(self.host and self.sender)

    def send(self, to: str, subject: str, body: str, sensitive: bool = True, *, wait: bool = False) -> bool:
        """With wait=True, return SMTP acceptance. Otherwise send in the background. Returns whether it will be sent (False: held in the outbox). A message that
        carries a sign-in or reset link is recorded without its body, so the outbox never holds live links."""
        if not self.configured:
            self._record(to, subject, "" if sensitive else body, "held", "email is not set up on the server")
            return False
        if wait:
            return self._deliver(to, subject, body, sensitive)
        threading.Thread(target=self._deliver, args=(to, subject, body, sensitive), daemon=True).start()
        return True

    def _deliver(self, to: str, subject: str, body: str, sensitive: bool) -> bool:
        msg = EmailMessage()
        msg["From"], msg["To"], msg["Subject"] = self.sender, to, subject
        msg.set_content(body)
        try:
            ctx = ssl.create_default_context()
            if self.port == 465:
                with smtplib.SMTP_SSL(self.host, self.port, context=ctx, timeout=20) as s:
                    if self.user:
                        s.login(self.user, self.password)
                    s.send_message(msg)
            else:
                with smtplib.SMTP(self.host, self.port, timeout=20) as s:
                    s.starttls(context=ctx)
                    if self.user:
                        s.login(self.user, self.password)
                    s.send_message(msg)
            self._record(to, subject, "" if sensitive else body, "sent", "")
            return True
        except Exception as e:  # noqa: BLE001 - recorded for the administrator
            log.warning("email to a user failed: %s", type(e).__name__)
            self._record(to, subject, "" if sensitive else body, "failed", f"{type(e).__name__}: {str(e)[:200]}")
            return False

    def _record(self, to: str, subject: str, body: str, status: str, error: str) -> None:
        self.store.run(insert(outbox).values(ts=int(time.time()), to_addr=to, subject=subject, body=body,
                                             status=status, error=error))
