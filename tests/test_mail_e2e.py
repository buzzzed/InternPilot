"""Settings › Email and Needs Attention in a real browser, against a fake Microsoft (no real mailbox).

Set up the app registration, start the device-code sign-in (the code is shown, nothing is typed for you), then, once
connected and synced, see the matched emails and a verification code next to the application paused on it.
Needs the production bundle (cd web && npm run build)."""
import os
import re
import time
from pathlib import Path

import httpx
import pytest
from conftest import LiveDashboard
from test_mail import CONFIRM, GH_CODE, INTERVIEW, DictTokens, FakeMicrosoft, applied

from internpilot.container import build
from internpilot.dashboard.app import DIST
from internpilot.llm import FakeLLM
from internpilot.mail import Mail
from internpilot.models import JobStatus

pytestmark = pytest.mark.timeout(180)

if not (DIST / "index.html").exists():
    if os.environ.get("CI"):
        raise RuntimeError("dashboard bundle missing: CI must run `npm run build` in web/ before the tests")
    pytest.skip("dashboard bundle not built (cd web && npm run build)", allow_module_level=True)

from playwright.sync_api import expect, sync_playwright  # noqa: E402

SHOTS = os.environ.get("INTERNPILOT_SCREENSHOTS")
CLIENT_ID = "11111111-2222-3333-4444-555555555555"


def shot(page, name):
    if SHOTS:
        Path(SHOTS).mkdir(parents=True, exist_ok=True)
        page.wait_for_timeout(300)
        page.screenshot(path=str(Path(SHOTS) / f"{name}.png"), full_page=True)


def test_connect_outlook_and_see_matched_emails(settings):
    settings.mail.client_id = ""
    c = build(settings, llm=FakeLLM(), sources=[])
    ms = FakeMicrosoft()
    ms.pending_polls = 10**9  # stays "waiting" until the test connects it by hand
    tokens = DictTokens()
    c.mail = Mail(settings, c.db, None, http=httpx.Client(transport=httpx.MockTransport(ms.handler)), tokens=tokens,
                  notifier=lambda t, m: None, sleep=lambda s: time.sleep(0.2))
    confirmed = applied(c, "Acme Robotics", "Firmware Engineering Intern", JobStatus.SUBMIT_UNCERTAIN, 60)
    paused = applied(c, "Initech", "Hardware Intern", JobStatus.NEEDS_HUMAN, 20)
    ms.add("m1", "Acme Robotics Hiring Team", "no-reply@us.greenhouse-mail.io", "Thank you for applying to Acme Robotics",
           CONFIRM, 30)
    ms.add("s1", "Initech", "no-reply@us.greenhouse-mail.io", "Security code for your application to Initech",
           GH_CODE.replace("Acme Robotics", "Initech"), 5)
    ms.add("i1", "Acme Robotics Recruiting", "talent@acme-robotics.example", "Interview: Firmware Engineering Intern",
           INTERVIEW.replace("Hardware Intern", "Firmware Engineering Intern"), 3)
    dash = LiveDashboard(c)
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch()
            page = browser.new_page(viewport={"width": 1280, "height": 900})
            page.goto(f"{dash.base}/settings/email")
            expect(page.get_by_text("New registration")).to_be_visible()
            expect(page.get_by_text("What InternPilot reads")).to_be_visible()
            expect(page.get_by_text("Read-only: it cannot send, move or delete mail")).to_be_visible()
            shot(page, "email-setup")
            page.get_by_label("Application (client) ID").fill(CLIENT_ID)
            page.get_by_role("button", name="Save").click()
            page.get_by_role("button", name="Connect Outlook").click()
            expect(page.get_by_label("Sign-in code")).to_have_text("ABCD-EFGH")
            expect(page.get_by_role("link", name="Open microsoft.com/devicelogin")).to_have_attribute(
                "href", "https://microsoft.com/devicelogin")
            shot(page, "email-sign-in")
            page.get_by_role("button", name="Cancel").click()
            expect(page.get_by_role("button", name="Connect Outlook")).to_be_visible()

            # As if Microsoft had finished the sign-in: a refresh token in the (fake) Keychain, then a sync.
            tokens.value = "RT"
            c.db.set_state("mail_account", "student@example.edu")
            page.reload()
            page.get_by_role("button", name="Sync now").click()
            expect(page.get_by_text("Connected as")).to_be_visible()
            expect(page.get_by_text("marked Submitted (was submit uncertain)")).to_be_visible()
            expect(page.get_by_text("Interview: Firmware Engineering Intern")).to_be_visible()
            shot(page, "email-connected")
            assert c.db.get_job(confirmed.id).status == JobStatus.SUBMITTED

            page.goto(f"{dash.base}/applications")
            row = page.get_by_role("row").filter(has_text="Firmware Engineering Intern")
            expect(row.get_by_text("Interview invitation")).to_be_visible()  # the latest email on that application
            shot(page, "applications-email")
            row.click()
            expect(page.get_by_text("From your email · 2")).to_be_visible()
            shot(page, "application-emails")

            page.goto(f"{dash.base}/attention")
            expect(page.get_by_text("From your email")).to_be_visible()
            item = page.locator(f'[data-job="{paused.id}"]').filter(has=page.get_by_role("button", name="Copy code"))
            expect(item.locator("code")).to_have_text("Xk7pQm2R")
            shot(page, "attention-code")
            browser.close()
    finally:
        dash.stop()
        c.db.close()


def test_gmail_setup_and_google_sign_in_link(settings, monkeypatch):
    """Switch to Gmail, save the OAuth client (the secret goes to the Keychain), and get Google's sign-in link."""
    stored: dict[str, str] = {}
    monkeypatch.setattr("internpilot.secrets.store_secret", lambda k, v: stored.__setitem__(k, v))
    monkeypatch.setattr("internpilot.secrets.get_secret", lambda env, account: stored.get(account))
    settings.mail.client_id = ""
    c = build(settings, llm=FakeLLM(), sources=[])
    c.mail = Mail(settings, c.db, None, tokens=DictTokens(), notifier=lambda t, m: None)
    dash = LiveDashboard(c)
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch()
            page = browser.new_page(viewport={"width": 1280, "height": 900})
            page.goto(f"{dash.base}/settings/email")
            page.get_by_role("radio", name="Gmail").click()
            expect(page.get_by_text("Gmail sign-in goes through a Google Cloud project")).to_be_visible()
            page.get_by_label("Google client ID").fill(
                "123456789012-abcdefghijklmnopqrstuvwxyz012345.apps.googleusercontent.com")
            page.get_by_label("Google client secret").fill("GOCSPX-e2e-secret")
            shot(page, "gmail-setup")
            page.get_by_role("button", name="Save").click()
            page.get_by_role("button", name="Connect Gmail").click()
            link = page.get_by_role("link", name="Open Google sign-in")
            expect(link).to_have_attribute("href", re.compile(r"^https://accounts\.google\.com/o/oauth2/v2/auth\?"))
            assert "gmail.readonly" in (link.get_attribute("href") or "")
            shot(page, "gmail-sign-in")
            page.get_by_role("button", name="Cancel").click()
            expect(page.get_by_role("button", name="Connect Gmail")).to_be_visible()
            assert stored == {"gmail_client_secret": "GOCSPX-e2e-secret"}
            assert settings.mail.provider == "gmail"
            browser.close()
    finally:
        c.mail.cancel_sign_in()
        dash.stop()
        c.db.close()
