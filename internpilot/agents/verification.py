"""Verification Agent: decides whether a submission succeeded and saves receipts."""
from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

SUCCESS_RX = re.compile(
    r"(thank(s| you) (for|you for) (applying|your application|your interest)|application (has been |was )?"
    r"(received|submitted|complete)|we('ve| have) received your application|successfully (submitted|applied)|"
    r"your application is (in|complete)|you('ve| have) (successfully )?applied)", re.I)
ERROR_RX = re.compile(
    r"(this field is required|is required|please (fill|complete|enter|select|upload)|can'?t be blank|"
    r"invalid|there (was|were) (an )?errors?|fix the errors)", re.I)
EXPIRED_RX = re.compile(
    r"(no longer (accepting|available|open)|position (has been )?(filled|closed)|job (is )?(closed|not found)|"
    r"posting (has )?(expired|closed)|page (you|you're) looking for (doesn'?t|does not) exist|404)", re.I)
CAPTCHA_TEXT_RX = re.compile(r"(verify (that )?you are (a )?human|are you a robot|complete the (captcha|security check)|"
                             r"press (&|and) hold|checking your browser|verification code (was|has been) sent|"
                             r"enter the [\w -]{0,20}code to confirm you'?re (a )?human|confirm you'?re (a )?human)", re.I)
# An emailed code the portal asks for before it accepts the application (Greenhouse: "A verification code was sent
# to ... enter the 8-character code to confirm you're a human").
EMAILED_CODE_RX = re.compile(r"(verification|security) code (was|has been) sent|enter the [\w -]{0,20}code to confirm", re.I)
# The portal itself saying "not now": a temporary refusal (Ashby rate-limits bursts of applications this way), never a
# missing form. Retried later, and the host gets a short cool-down so the rest of the batch does not hit it too.
PORTAL_BUSY_RX = re.compile(
    r"(submission is unavailable at this time|application (form )?is (temporarily )?unavailable|"
    r"temporarily unavailable|too many requests|rate limit(ed)?|service unavailable|"
    r"something went wrong[.!,]? please (try again|refresh)|we('re| are) experiencing (technical )?(issues|difficulties)|"
    r"(please )?try again (later|in a few minutes))", re.I)
# A form still being rendered client-side ("Fetching application form" on Ashby): wait, it is not missing.
LOADING_RX = re.compile(r"(fetching application form|loading (the )?application|^\s*loading(\.\.\.|\u2026)?\s*$)",
                        re.I | re.M)
CONF_RX = re.compile(r"(?:confirmation|reference|application|submission)\s*(?:number|no\.?|#|id|code)\s*[:#]?\s*"
                     r"([A-Z0-9][A-Z0-9-]{3,})", re.I)

CAPTCHA_JS = r"""
() => {
  const sel = 'iframe[src*="hcaptcha"], iframe[src*="turnstile"], iframe[src*="challenges.cloudflare"],'
            + 'iframe[src*="arkoselabs"], iframe[src*="funcaptcha"], iframe[src*="recaptcha/api2/bframe"],'
            + 'iframe[src*="recaptcha/enterprise/bframe"], iframe[src*="recaptcha/api2/anchor"],'
            + 'iframe[src*="recaptcha/enterprise/anchor"], iframe[title*="captcha" i], .h-captcha, .cf-turnstile';
  for (const el of document.querySelectorAll(sel)) {
    if (el.closest('.grecaptcha-badge')) continue;           // invisible reCAPTCHA badge: not a challenge
    const r = el.getBoundingClientRect(), st = getComputedStyle(el);
    if (!(r.width > 30 && r.height > 30 && st.visibility !== 'hidden' && st.display !== 'none')) continue;
    const src = (el.getAttribute('src') || '') + ' ' + (el.className || '');
    if (/hcaptcha|h-captcha/i.test(src)) return 'hCaptcha';
    if (/turnstile|challenges\.cloudflare/i.test(src)) return 'Cloudflare check';
    if (/arkoselabs|funcaptcha/i.test(src)) return 'Arkose puzzle';
    if (/recaptcha\/(api2|enterprise)\/bframe/i.test(src)) return 'reCAPTCHA image challenge';
    if (/recaptcha/i.test(src)) return "reCAPTCHA (“I'm not a robot”)";
    return 'CAPTCHA';
  }
  return null;
}
"""

# A checkbox widget (reCAPTCHA, hCaptcha, Turnstile) stays on the page after the person completes it. The widget
# writes its answer token into the form when it is done, so read that instead of waiting for the widget to vanish.
# An image challenge still open means the person is not finished.
SOLVED_JS = r"""
() => {
  const open = [...document.querySelectorAll('iframe[src*="recaptcha/api2/bframe"], iframe[src*="recaptcha/enterprise/bframe"]')]
    .some(el => { const r = el.getBoundingClientRect(), st = getComputedStyle(el);
                  return r.width > 30 && r.height > 30 && st.visibility !== 'hidden' && st.display !== 'none'; });
  if (open) return false;
  const tokens = document.querySelectorAll('textarea[name="g-recaptcha-response"], textarea[name="h-captcha-response"],'
                                           + 'input[name="cf-turnstile-response"]');
  return [...tokens].some(t => (t.value || '').length >= 20);
}
"""


@dataclass
class Verdict:
    outcome: str  # success | validation_error | captcha | expired | unknown
    confirmation: str | None = None
    detail: str = ""
    # What confirmed a success: confirmation_message (the page says so), reference_number, confirmation_page (URL)
    kinds: tuple[str, ...] = ()


class VerificationAgent:
    def __init__(self, receipts_dir: Path):
        self.dir = receipts_dir

    @staticmethod
    async def challenge(page) -> str | None:
        """What kind of human-verification step the page shows right now, or None. Visible widgets only (an
        invisible reCAPTCHA badge is not a challenge); the text check reads the whole page because Greenhouse puts
        its emailed-code prompt after a long job description."""
        try:
            kind = await page.evaluate(CAPTCHA_JS)
            if kind:
                return str(kind)
            text = await page.inner_text("body")
        except Exception:  # noqa: BLE001
            return None
        if EMAILED_CODE_RX.search(text):
            return "emailed security code"
        return "human verification" if CAPTCHA_TEXT_RX.search(text) else None

    @staticmethod
    async def widget_solved(page) -> bool:
        """The person completed the verification widget on this form (its answer token is filled in)."""
        try:
            return bool(await page.evaluate(SOLVED_JS))
        except Exception:  # noqa: BLE001 - mid-navigation
            return False

    @classmethod
    async def has_captcha(cls, page) -> bool:
        return await cls.challenge(page) is not None

    @classmethod
    async def challenge_page(cls, page) -> bool:
        """A whole page held back by a bot check (Cloudflare "Just a moment…", hCaptcha/Arkose walls). The widget
        often lives in a closed shadow root, so also look at the frame list and the page title. Only used when no
        form is visible, so an invisible Turnstile on a normal form never counts."""
        if await cls.has_captcha(page):
            return True
        try:
            if any(re.search(r"challenges\.cloudflare\.com|hcaptcha\.com|arkoselabs|funcaptcha", f.url or "")
                   for f in page.frames):
                return True
            title = (await page.title() or "").lower()
            if "just a moment" in title or "attention required" in title:
                return True
            body = (await page.inner_text("body"))[:1500]
            return bool(re.search(r"security check", body, re.I) and re.search(r"(support|ray) id", body, re.I))
        except Exception:  # noqa: BLE001
            return False

    async def check(self, page, form_still_present: bool) -> Verdict:
        try:
            text = await page.inner_text("body")
        except Exception:  # noqa: BLE001
            text = ""
        return self.judge(text, page.url, form_still_present, await self.challenge(page))

    @staticmethod
    def judge(text: str, url: str, form_still_present: bool, captcha: bool | str | None) -> Verdict:
        """Pure decision on page evidence (unit-testable without a browser)."""
        url = url.lower()
        page_rx = re.search(r"(confirmation|thank[-_]?you|/success|submitted)", url)
        if SUCCESS_RX.search(text) or page_rx:
            m = CONF_RX.search(text)
            s = SUCCESS_RX.search(text)
            kinds = tuple(k for k, hit in (("confirmation_message", s), ("reference_number", m),
                                           ("confirmation_page", page_rx)) if hit)
            return Verdict("success", m.group(1) if m else None, s.group(0) if s else url, kinds)
        if captcha or CAPTCHA_TEXT_RX.search(text):
            kind = captcha if isinstance(captcha, str) else \
                "emailed security code" if EMAILED_CODE_RX.search(text) else "human verification"
            return Verdict("captcha", detail=f"verification challenge after submit ({kind})", kinds=(kind,))
        if m := EXPIRED_RX.search(text[:3000]):
            return Verdict("expired", detail=m.group(0))
        if form_still_present and (m := ERROR_RX.search(text)):
            return Verdict("validation_error", detail=m.group(0))
        return Verdict("unknown", detail=text[:200])

    async def save_receipt(self, page, app_id: int, label: str = "receipt") -> tuple[str, str]:
        png = self.dir / f"app{app_id}_{label}.png"
        txt = self.dir / f"app{app_id}_{label}.txt"
        try:
            await page.screenshot(path=str(png), full_page=True)
        except Exception:  # noqa: BLE001
            await page.screenshot(path=str(png))
        try:
            txt.write_text(f"URL: {page.url}\n\n" + await page.inner_text("body"))
        except Exception:  # noqa: BLE001
            txt.write_text(f"URL: {page.url}\n")
        return str(png), str(txt)
