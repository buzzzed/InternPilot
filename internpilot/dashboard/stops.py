"""Why an application stopped, in the student's words: what happened, what they need to do (if anything), and what
happens next. Pure (unit-tested in tests/test_application_reliability.py); the dashboard attaches it to Needs
Attention items and to the Applications drawer.

The agent's own error strings stay as they are (they are the record); this module only reads them.
"""
from __future__ import annotations

import re
from datetime import datetime
from typing import Any

PORTALS = {"greenhouse": "Greenhouse", "lever": "Lever", "ashby": "Ashby", "smartrecruiters": "SmartRecruiters",
           "workday": "Workday", "icims": "iCIMS"}


def _portal(ats: str | None) -> str:
    return PORTALS.get((ats or "").lower(), "The portal")


def _clean(err: str) -> str:
    """The agent's error without internal prefixes and retry bookkeeping."""
    e = re.sub(r"^(transient|permanent|duplicate):\s*", "", err or "").strip()
    e = re.sub(r"\s*\((retry \d+/\d+[^)]*|dead letter[^)]*)\)\s*$", "", e)
    return e[:1].upper() + e[1:] if e else e


def _when(iso: str | None) -> str:
    if not iso:
        return "soon"
    try:
        return f"at {datetime.fromisoformat(str(iso)).strftime('%H:%M')} UTC"
    except ValueError:
        return "soon"


def stop_reason(status: str, app: dict[str, Any] | None = None, *, ats: str | None = None, questions: int = 0,
                next_attempt_at: str | None = None, retry_count: int = 0) -> dict[str, str]:
    """{kind, title, why, need, next}. `need` is empty when nothing is waiting on the person."""
    app = app or {}
    err = str(app.get("error") or "")
    ev = app.get("evidence") or {}
    ch = ev.get("challenge") or {}
    portal = _portal(ats or app.get("ats"))
    low = err.lower()

    def out(kind: str, title: str, why: str, need: str, nxt: str) -> dict[str, str]:
        return {"kind": kind, "title": title, "why": why, "need": need, "next": nxt}

    if status == "needs_input":
        n = questions or 1
        return out("questions", "Waiting for your answers",
                   "One answer needs your review." if n == 1 else f"{n} answers need your review.",
                   "Answer it once in Profile. Employer-specific answers stay with that employer.",
                   "The form resumes after you save the last answer.")
    if status == "needs_login":
        return out("sign_in", "Sign-in needed",
                   f"{portal} asks you to sign in to an account before you can apply.",
                   "Open the browser and sign in yourself. InternPilot never types passwords or creates accounts.",
                   "The application continues from where it stopped once you're signed in.")
    if status == "submit_uncertain":
        return out("unconfirmed", "Submission unconfirmed",
                   "Submit was clicked, but the portal showed no confirmation, so InternPilot can't tell whether it "
                   "went through.",
                   "Check your email or the portal, then tell InternPilot whether it was submitted.",
                   "Until you do, this role is locked so it can never be submitted twice.")
    if status == "retry_scheduled":
        why = ("The portal asked to try again later" if "try again" in low or "unavailable" in low
               else f"A temporary problem stopped it ({_clean(err)[:120]})" if err else "A temporary problem stopped it")
        return out("retrying", "Retrying automatically", why + ". Nothing was submitted.", "",
                   f"InternPilot tries again {_when(next_attempt_at)} (attempt {retry_count + 1}). Nothing for you "
                   "to do.")
    if status == "dry_run_ok":
        why = ("It was filled to the Submit button and stopped there: this application was not in an Apply batch "
               "made with Auto Submit on." if "authoriz" in low or "auto submit" in low else
               "It was filled to the Submit button and stopped there (a dry run): nothing was sent.")
        return out("filled", "Filled, not submitted", why, "",
                   "Review what was entered. To send it, turn Auto Submit on and press Apply.")
    if status == "needs_human":
        kind = str(ch.get("kind") or "")
        if low.startswith("agree to the notice on"):
            return out("verify", "A notice for you to accept",
                       f"{portal} asks you to accept its privacy notice before it takes your résumé. Nothing was sent.",
                       "Open the browser, read the notice and accept it if you agree.",
                       "InternPilot fills in the form again, then stops there until you answer the notice.")
        if low.startswith("confirm your email on"):
            return out("verify", "Confirm your email to start",
                       f"{portal} shows the form only after you accept its terms and confirm your email address. "
                       "Nothing was sent.",
                       "Open the browser, enter your email, accept the terms if you agree, and type any code it "
                       "emails you.",
                       "InternPilot fills in the form once it appears.")
        if ch.get("stage") == "after_submit" or "challenge after submit" in low:
            return out("verify", "Verification appeared after Submit",
                       "The employer asked for another check after the Submit click. No confirmation was recorded.",
                       "Check your inbox or employer portal before continuing. If already received, do not retry.",
                       "If the employer still needs verification, open the browser and complete it yourself.")
        if kind == "emailed security code" or "emailed security code" in low or "verification code" in low:
            return out("verify", "Verification code needed",
                       "The portal emailed you a code to confirm you're a person before it accepts the "
                       "application. The form is filled; nothing was sent yet.",
                       "Open the browser and type the code from your email (it's shown here when it arrives).",
                       "InternPilot submits as soon as the code is in.")
        if ch.get("stage") == "expected" or "ready to submit" in low:
            return out("verify", "Ready for you to verify and submit",
                       "This site answered a recent application with a CAPTCHA, so InternPilot fills the form but "
                       "doesn't set the check off again unattended. Nothing was sent.",
                       "Open the browser and complete the check when it appears.",
                       "InternPilot submits right after; it never solves these checks itself.")
        if kind or "captcha" in low or "recaptcha" in low or "hcaptcha" in low or "security check" in low:
            what = kind or ("a security check" if "security check" in low else "a CAPTCHA")
            return out("verify", "Human check needed",
                       f"{what[:1].upper() + what[1:]} stopped the form. "
                       + ("Everything is filled; nothing was sent." if app.get("answers") else "Nothing was sent."),
                       "Open the browser and complete the check yourself.",
                       "InternPilot continues and submits once it's done; it never bypasses these checks.")
        if "assist window closed" in low or "not submitted within the wait window" in low:
            return out("review", "Browser closed before Submit",
                       "The guided browser window closed before the application was submitted. Nothing was sent.",
                       "Open the browser again when you have a minute.", "It picks up the filled form again.")
        if "paused before submit" in low:
            checks = (ev.get("checks") or {}).get("problems") or []
            kinds = {p.get("kind") for p in checks}
            msgs = "; ".join(p.get("message", "") for p in checks)[:300] or _clean(err.split(":", 1)[-1])[:300]
            if "manual" in kinds:
                why = f"{portal} applications are submitted by you, not automatically."
            elif "assessment" in kinds:
                why = "The form includes an employer assessment you need to complete yourself."
            else:
                why = f"A safety check stopped it before Submit: {msgs}."
            return out("review", "Your review needed before Submit", why + " Nothing was sent.",
                       "Open the browser, look the form over, and submit it yourself if it's right.",
                       "If you submit, InternPilot records the confirmation.")
        return out("review", "Needs you", _clean(err) or "The application stopped for something only you can do.",
                   "Open the browser to finish it.", "Nothing was sent.")
    if status == "failed":
        if "no application form" in low:
            return out("failed", "No application form found",
                       "InternPilot couldn't find an application form on the posting's page (it may have moved to "
                       "another site or closed). Nothing was submitted.",
                       "Open the posting to check it. Retry looks again; Skip removes it from your list.",
                       "Nothing happens until you choose.")
        if "resume not found" in low:
            return out("failed", "Résumé missing", "Your résumé file couldn't be found.",
                       "Upload your résumé in My Profile, then Retry.", "Nothing was submitted.")
        if "dead letter" in low:
            return out("failed", "Kept failing",
                       f"The portal kept failing after {retry_count or 'several'} automatic retries "
                       f"({_clean(err)[:120]}). Nothing was submitted.",
                       "Retry tries again now, or open the browser to apply yourself.", "Nothing happens until you choose.")
        if "duplicate" in low or "already applied" in low:
            return out("duplicate", "Already applied",
                       "You already applied to this role (or the same role from another listing), so it was not "
                       "sent again.", "", "Nothing to do.")
        if "stopped by the user" in low:
            return out("stopped", "Stopped", "You stopped it before Submit.", "", "It's back in the queue.")
        return out("failed", "Couldn't finish",
                   f"Something went wrong while filling the form: {_clean(err)[:200] or 'no details recorded'}. "
                   "Nothing was submitted.", "Retry, or open the browser to finish it yourself.",
                   "Nothing happens until you choose.")
    if status == "cancelled":
        return out("cancelled", "Cancelled", "You cancelled it before Submit. Nothing was sent.", "",
                   "Press Apply if you change your mind.")
    if status == "expired":
        return out("closed", "Posting closed", "The employer took this posting down or stopped accepting "
                   "applications.", "", "Nothing to do.")
    if status == "submitted":
        conf = app.get("confirmation")
        return out("submitted", "Submitted", "The portal confirmed it" + (f" (reference {conf})." if conf else "."),
                   "", "Replies from the employer appear here when they reach your inbox.")
    if status in {"queued_auto", "applying"}:
        return out("active", "In progress", "It's in the queue or being filled now.", "",
                   "You'll see the result here; anything InternPilot can't answer comes to Needs Attention.")
    return out("other", "", "", "", "")
