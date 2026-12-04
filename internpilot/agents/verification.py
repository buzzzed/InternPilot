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
    if (r.width > 30 && r.height > 30 && st.visibility !== 'hidden' && st.display !== 'none') return true;
  }
  return false;
}
"""


@dataclass
class Verdict:
    outcome: str  # success | validation_error | captcha | expired | unknown
    confirmation: str | None = None
    detail: str = ""


class VerificationAgent:
    def __init__(self, receipts_dir: Path):
        self.dir = receipts_dir

    @staticmethod
    async def has_captcha(page) -> bool:
        try:
            if await page.evaluate(CAPTCHA_JS):
                return True
            return bool(CAPTCHA_TEXT_RX.search((await page.inner_text("body"))[:5000]))
        except Exception:  # noqa: BLE001
            return False

    async def check(self, page, form_still_present: bool) -> Verdict:
        try:
            text = await page.inner_text("body")
        except Exception:  # noqa: BLE001
            text = ""
        return self.judge(text, page.url, form_still_present, await self.has_captcha(page))

    @staticmethod
    def judge(text: str, url: str, form_still_present: bool, captcha: bool) -> Verdict:
        """Pure decision on page evidence (unit-testable without a browser)."""
        url = url.lower()
        if SUCCESS_RX.search(text) or re.search(r"(confirmation|thank[-_]?you|/success|submitted)", url):
            m = CONF_RX.search(text)
            s = SUCCESS_RX.search(text)
            return Verdict("success", m.group(1) if m else None, s.group(0) if s else url)
        if captcha:
            return Verdict("captcha", detail="verification challenge after submit")
        if EXPIRED_RX.search(text[:3000]):
            return Verdict("expired", detail=EXPIRED_RX.search(text[:3000]).group(0))
        if form_still_present and ERROR_RX.search(text):
            return Verdict("validation_error", detail=ERROR_RX.search(text).group(0))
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
