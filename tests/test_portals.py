"""End-to-end browser tests against the simulated employer portals."""
import pytest
from conftest import live_apply

from internpilot.models import AppStatus, Job, JobStatus

pytestmark = pytest.mark.timeout(120)


def mkjob(c, base, path, title="Software Engineering Intern (Summer 2027)", company="Acme Robotics"):
    j = Job(source="test", external_id=path, company=company, title=title, location="Austin, TX",
            description="Python, C++, Linux, REST APIs. Raspberry Pi and LLM agents a plus.",
            apply_url=f"{base}{path}", ats="sim")
    c.db.save_job(j)
    return j


def test_greenhouse_style_submit(container, submissions):
    c = container
    j = mkjob(c, c.settings.discovery.fixture_url.rsplit("/api", 1)[0], "/gh/1")
    app = live_apply(c, j)
    assert app.status == AppStatus.SUBMITTED, app.error
    assert app.confirmation and app.confirmation.startswith("SIM-")
    assert app.receipt_path and app.screenshots
    sub = submissions()[-1]["data"]
    assert sub["first_name"] == "Alex" and sub["last_name"] == "Rivera" and sub["auth"] == "Yes"
    assert sub["sponsor"] == "no" and sub["resume"] == "resume.pdf" and sub["gender"] == "Female"
    assert sub["veteran"] == "I am not a protected veteran"
    assert sub["race"] == "Decline To Self Identify"          # not provided -> decline
    assert len(sub["why"]) > 40                               # generated essay
    assert "newsletter" not in sub                            # optional opt-in left alone
    assert c.db.get_job(j.id).status == JobStatus.SUBMITTED


def test_dry_run_never_submits(container, submissions):
    c = container
    base = c.settings.discovery.fixture_url.rsplit("/api", 1)[0]
    before = len(submissions())
    app = c.application.apply(mkjob(c, base, "/gh/2"), submit=False)
    assert app.status == AppStatus.DRY_RUN_OK and app.dry_run
    assert len(submissions()) == before
    assert app.answers.get("First Name *") == "Alex"


def test_a_clean_retry_closes_questions_left_by_an_earlier_attempt(container, submissions):
    from internpilot.models import PendingQuestion

    c = container
    base = c.settings.discovery.fixture_url.rsplit("/api", 1)[0]
    j = mkjob(c, base, "/gh/2")
    c.db.add_question(PendingQuestion(job_id=j.id, question="Old question this attempt answers", field_type="text",
                                      reason="unknown"))
    app = c.application.apply(j, submit=False)
    assert app.status == AppStatus.DRY_RUN_OK, app.error
    assert c.db.open_question_count(j.id) == 0


def test_lever_landing_then_apply(container, submissions):
    c = container
    base = c.settings.discovery.fixture_url.rsplit("/api", 1)[0]
    app = live_apply(c, mkjob(c, base, "/lever/2", title="AI Engineering Intern - Summer 2027", company="Nimbus AI"))
    assert app.status == AppStatus.SUBMITTED, app.error
    data = submissions()[-1]["data"]
    assert data["name"] == "Alex Rivera" and data["py"] == "Yes"


def test_multistep_is_finished_without_asking_and_says_what_it_accepted(container, submissions):
    """"I certify this is accurate" is a statement every applicant accepts: no pause, and the receipt marks it."""
    c = container
    base = c.settings.discovery.fixture_url.rsplit("/api", 1)[0]
    j = mkjob(c, base, "/multi/3", title="Firmware Engineering Intern, Summer 2027", company="Siliconix")
    app = live_apply(c, j)
    assert app.status == AppStatus.SUBMITTED, app.error
    assert len(submissions()) == 1 and not c.db.list_questions("open")
    seen = next(i for i in app.evidence["confidence"]["answers"] if "certify" in i["question"].lower())
    assert seen["level"] == "medium" and seen["reasons"]


def test_multistep_pauses_on_attestation_then_resumes(container, submissions):
    c = container
    c.settings.application.autonomy = "ask"      # the pause-and-resume path (decision 083 answers this itself)
    base = c.settings.discovery.fixture_url.rsplit("/api", 1)[0]
    j = mkjob(c, base, "/multi/3", title="Firmware Engineering Intern, Summer 2027", company="Siliconix")
    app = live_apply(c, j)
    assert app.status == AppStatus.NEEDS_INPUT, app.error
    qs = c.db.list_questions("open")
    assert any("certify" in q.question.lower() for q in qs)
    for q in qs:
        c.db.answer_question(q.id, "Yes")
    c.profile.invalidate_kb()
    app2 = live_apply(c, j)
    assert app2.status == AppStatus.SUBMITTED, app2.error
    data = submissions()[-1]["data"]
    assert data["degree"] == "Bachelor's Degree" and data["exp"] == "Yes" and data["att"] == "on"


def test_captcha_pauses_for_human(container, submissions):
    c = container
    base = c.settings.discovery.fixture_url.rsplit("/api", 1)[0]
    before = len(submissions())
    app = live_apply(c, mkjob(c, base, "/captcha/4"))
    assert app.status == AppStatus.NEEDS_HUMAN and len(submissions()) == before


def test_login_wall_pauses(container):
    c = container
    base = c.settings.discovery.fixture_url.rsplit("/api", 1)[0]
    app = live_apply(c, mkjob(c, base, "/login/5"))
    assert app.status == AppStatus.NEEDS_LOGIN and "sign-in required" in app.error


def test_flaky_portal_recovers(container, submissions):
    c = container
    base = c.settings.discovery.fixture_url.rsplit("/api", 1)[0]
    app = live_apply(c, mkjob(c, base, "/flaky/10", title="Cloud Infrastructure Intern (Summer 2027)", company="Wobbly Cloud"))
    assert app.status == AppStatus.SUBMITTED, app.error
    assert any("retry" in e["message"] for e in c.db.events())


def test_expired_posting(container):
    c = container
    base = c.settings.discovery.fixture_url.rsplit("/api", 1)[0]
    app = live_apply(c, mkjob(c, base, "/expired/11"))
    assert app.status == AppStatus.EXPIRED


def test_never_applies_twice(container, submissions):
    c = container
    base = c.settings.discovery.fixture_url.rsplit("/api", 1)[0]
    j = mkjob(c, base, "/gh/1")
    assert live_apply(c, j).status == AppStatus.SUBMITTED
    n = len(submissions())
    second = live_apply(c, j)
    assert second.status == AppStatus.FAILED and "already applied" in second.error and len(submissions()) == n


def test_modern_portal_real_world_quirks(container, submissions):
    """Regression test for problems found on live Greenhouse/Ashby forms (dry runs, Dec 2026)."""
    c = container
    base = c.settings.discovery.fixture_url.rsplit("/api", 1)[0]
    app = live_apply(c, mkjob(c, base, "/modern/1", company="Skyward Autonomy"))
    assert app.status == AppStatus.SUBMITTED, (app.error, app.answers)
    d = submissions()[-1]["data"]
    assert d["cookie"] == "necessary"                    # privacy-preserving cookie choice
    assert d["resume"] == "resume.pdf"                   # hidden file input behind an "Attach" button
    assert d["degree"] == "Bachelor's Degree"            # late-loading dropdown, not the phone-country list
    assert d["grad_year"] == "2029"                      # never a fuzzy guess like 2024
    assert d["export"] == "citizen"                      # required-by-CSS-class radio
    assert d["auth"] == "Yes" and d["tsm"] == "No"       # Yes/No button pairs
    assert d["race"] == "Decline To Self Identify"       # field revealed only after answering Hispanic/Latino
    assert not d.get("sponsor_type")                     # optional "If yes…" follow-up left blank
    assert not any(k.startswith("o_") for k in d)        # a yes/no fact never becomes a city choice
    assert not d.get("high_school")                      # no high school on file: never the university
    assert "Example Institute" not in d.get("accomplishments", "")


def test_assist_mode_clicks_submit_itself(container, submissions):
    c = container
    base = c.settings.discovery.fixture_url.rsplit("/api", 1)[0]
    before = len(submissions())
    app = live_apply(c, mkjob(c, base, "/gh/7", title="Software Developer Intern (Summer 2027)", company="Maple Tech"),
                     human=True)
    assert app.status == AppStatus.SUBMITTED, app.error
    assert len(submissions()) == before + 1


def test_upload_settle_waits_for_rerender_but_not_longer(reset_portal, tmp_path):
    """The adaptive post-upload wait outlasts a resume-parsing re-render and returns well before the old fixed 1.5 s."""
    import asyncio
    import time

    from playwright.async_api import async_playwright

    from internpilot.ats.forms import settle

    f = tmp_path / "resume.pdf"
    f.write_bytes(b"%PDF-1.4\n%%EOF\n")

    async def run():
        out = {}
        async with async_playwright() as p:
            b = await p.chromium.launch()
            try:
                pg = await b.new_page()
                for path in ("/gh/1", "/modern/1"):
                    await pg.goto(reset_portal + path)
                    await pg.locator("input[type=file]").first.set_input_files(str(f))
                    t = time.perf_counter()
                    await settle(pg)
                    out[path] = (time.perf_counter() - t, await pg.evaluate("window.rerendered || false"))
            finally:
                await b.close()
        return out

    out = asyncio.run(run())
    assert out["/modern/1"][1] is True        # the 300 ms re-render happened before settle returned
    assert out["/gh/1"][0] < 1.2 and out["/modern/1"][0] < 1.2


# ---- structures seen on real boards during the 2026-12 audit -------------------------------------------------
def test_lever_question_labels_come_from_the_question_not_its_options(container):
    """Lever puts each option in its own <label>; the question text is in .application-label. A long legal
    question must not collapse to its required marker."""
    from playwright.sync_api import sync_playwright

    from internpilot.ats.forms import SCAN_JS
    base = container.settings.discovery.fixture_url.rsplit("/api", 1)[0]
    with sync_playwright() as pw:
        b = pw.chromium.launch()
        page = b.new_page()
        page.goto(f"{base}/fixtures/lever-real/1")
        fields = page.evaluate(SCAN_JS)
        b.close()
    labels = [f["label"] for f in fields]
    assert any(lbl.startswith("What timeframe are you looking to intern") for lbl in labels), labels
    assert any(lbl.startswith("Are you a U.S. person") for lbl in labels), labels
    assert not any(lbl.strip() in {"✱", "*", "Summer 2027", "Yes"} for lbl in labels), labels


def test_lever_real_structure_dry_run(container, submissions):
    """Checkbox groups, a legal yes/no, and a radio whose direct click is swallowed by an overlay."""
    c = container
    base = c.settings.discovery.fixture_url.rsplit("/api", 1)[0]
    before = len(submissions())
    app = c.application.apply(mkjob(c, base, "/fixtures/lever-real/1", company="Lever Real"), submit=False)
    assert app.status == AppStatus.DRY_RUN_OK, (app.error, c.db.list_questions("open"))
    assert len(submissions()) == before
    entered = app.answers
    assert "Summer 2027" in repr(entered)
    sponsor = next(v for k, v in entered.items() if k.startswith("Will you now or in the future require"))
    us_person = next(v for k, v in entered.items() if k.startswith("Are you a U.S. person"))
    enrolled = next(v for k, v in entered.items() if k.startswith("Will you be enrolled"))
    assert (sponsor, us_person, enrolled) == ("No", "Yes", "Yes")


def test_lever_real_structure_submits_every_required_answer(container, submissions):
    c = container
    base = c.settings.discovery.fixture_url.rsplit("/api", 1)[0]
    app = live_apply(c, mkjob(c, base, "/fixtures/lever-real/2", company="Lever Real"))
    assert app.status == AppStatus.SUBMITTED, app.error
    data = submissions()[-1]["data"]
    assert data["cards[c][field2]"] == "No" and data["cards[b][field1]"] == "Yes"
    assert data["cards[d][field3]"] == "Yes" and data["cards[a][field0]"] == "Summer 2027"


def test_security_check_interstitial_needs_a_person(container, submissions):
    """A Cloudflare-style 403 page is a person's job, not a failure and not a retry."""
    c = container
    base = c.settings.discovery.fixture_url.rsplit("/api", 1)[0]
    app = c.application.apply(mkjob(c, base, "/fixtures/challenge/2"), submit=False)
    assert app.status == AppStatus.NEEDS_HUMAN, app.error
    assert "security check" in app.error


def test_security_check_resumes_once_the_person_passes_it(container, submissions):
    """With the person at the browser, the agent waits for the check to clear, then fills the form."""
    c = container
    base = c.settings.discovery.fixture_url.rsplit("/api", 1)[0]
    import asyncio

    from internpilot.browser.manager import AsyncBrowserManager
    job = mkjob(c, base, "/fixtures/challenge/3?clears_after_ms=3000")

    async def run():  # `human` decides the waiting; the window itself can stay headless here
        bm = AsyncBrowserManager(c.settings.storage_state_path, headless=True)
        try:
            return await c.application.apply_async(job, bm, submit=False, human=True)
        finally:
            await bm.stop()

    app = asyncio.run(run())
    assert app.status == AppStatus.DRY_RUN_OK, app.error


# ---- obstacles: recover alone, park only real human verification, never block the batch -------------------------

def _human(c, job):
    """A guided session (the person at the window); the window itself can stay headless here."""
    import asyncio

    from internpilot.browser.manager import AsyncBrowserManager

    c.db.authorize([job.id], "test-batch", "test")

    async def run():
        bm = AsyncBrowserManager(c.settings.storage_state_path, headless=True)
        try:
            return await c.application.apply_async(job, bm, submit=True, human=True)
        finally:
            await bm.stop()

    return asyncio.run(run())


def test_busy_portal_is_reloaded_once_and_the_application_goes_through(container, submissions):
    """Ashby's "Application submission is unavailable at this time" was recorded as "no application form found"."""
    c = container
    base = c.settings.discovery.fixture_url.rsplit("/api", 1)[0]
    before = len(submissions())
    app = live_apply(c, mkjob(c, base, "/fixtures/busy/20?times=1"))
    assert app.status == AppStatus.SUBMITTED, app.error
    assert len(submissions()) == before + 1
    assert any("reloading once" in e["message"] for e in c.db.events())


def test_a_portal_that_keeps_refusing_is_retried_later_and_spares_the_rest_of_the_batch(container, submissions):
    c = container
    base = c.settings.discovery.fixture_url.rsplit("/api", 1)[0]
    first = mkjob(c, base, "/fixtures/busy/21")
    app = live_apply(c, first)
    assert app.status == AppStatus.FAILED and app.error.startswith("transient:"), app.error
    assert "no application form" not in app.error and "unavailable at this time" in app.error
    assert c.db.get_job(first.id).status == JobStatus.RETRY_SCHEDULED
    # The next application on that host waits for the cool-down instead of hitting the same refusal, and doesn't
    # spend one of its retries.
    second = mkjob(c, base, "/gh/22", company="Second Co")
    app2 = live_apply(c, second)
    j2 = c.db.get_job(second.id)
    assert j2.status == JobStatus.RETRY_SCHEDULED and j2.retry_count == 0 and "waiting for" in app2.error
    assert j2.next_attempt_at is not None


def test_a_slow_client_side_form_is_waited_for(container):
    """Ashby's "Fetching application form" outlasted the old 10 s wait (a real "no application form found")."""
    c = container
    base = c.settings.discovery.fixture_url.rsplit("/api", 1)[0]
    app = c.application.apply(mkjob(c, base, "/fixtures/slow/23?after_ms=12000"), submit=False)
    assert app.status == AppStatus.DRY_RUN_OK, app.error


def test_captcha_after_submit_parks_the_filled_application_and_is_not_set_off_again(container, submissions):
    """Real Ashby submissions answered Submit with a reCAPTCHA image challenge. Park it (nothing sent), and don't
    send the next application on that site into the same challenge unattended."""
    c = container
    base = c.settings.discovery.fixture_url.rsplit("/api", 1)[0]
    before = len(submissions())
    j = mkjob(c, base, "/fixtures/gate/24")
    app = live_apply(c, j)
    assert app.status == AppStatus.NEEDS_HUMAN, app.error
    assert "reCAPTCHA image challenge" in app.error and "nothing was sent" in app.error
    assert app.evidence["challenge"]["stage"] == "after_submit"
    assert c.db.intent_state(app.id) == "not_submitted" and len(submissions()) == before
    nxt = mkjob(c, base, "/gh/25", company="Other Co")
    app2 = live_apply(c, nxt)
    assert app2.status == AppStatus.NEEDS_HUMAN and "ready to submit" in app2.error, app2.error
    assert app2.answers and app2.evidence["challenge"]["stage"] == "expected"
    assert c.db.intent_state(app2.id) is None and len(submissions()) == before


def test_guided_session_submits_once_the_person_clears_the_captcha(container, submissions):
    c = container
    base = c.settings.discovery.fixture_url.rsplit("/api", 1)[0]
    before = len(submissions())
    app = _human(c, mkjob(c, base, "/fixtures/gate/26?solve_ms=6000"))
    assert app.status == AppStatus.SUBMITTED, app.error
    assert len(submissions()) == before + 1


def test_emailed_code_parks_and_the_guided_session_submits_once_the_code_is_typed(container, submissions):
    c = container
    base = c.settings.discovery.fixture_url.rsplit("/api", 1)[0]
    before = len(submissions())
    app = live_apply(c, mkjob(c, base, "/fixtures/code/27"))
    assert app.status == AppStatus.NEEDS_HUMAN and "emailed security code" in app.error, app.error
    # An emailed code is per application: it does not mark the site as "always verify".
    nxt = live_apply(c, mkjob(c, base, "/gh/28", company="Third Co"))
    assert nxt.status == AppStatus.SUBMITTED, nxt.error
    app2 = _human(c, mkjob(c, base, "/fixtures/code/29?type_ms=1500", company="Fourth Co"))
    assert app2.status == AppStatus.SUBMITTED, app2.error
    assert len(submissions()) == before + 2


def test_captcha_on_the_form_is_filled_first_and_a_dry_run_is_not_blocked(container, submissions):
    c = container
    base = c.settings.discovery.fixture_url.rsplit("/api", 1)[0]
    live = live_apply(c, mkjob(c, base, "/captcha/90"))
    assert live.status == AppStatus.NEEDS_HUMAN and "on the form" in live.error and live.answers, live.error
    dry = c.application.apply(mkjob(c, base, "/captcha/91", company="Guarded Dry"), submit=False)
    assert dry.status == AppStatus.DRY_RUN_OK, dry.error


def test_a_browser_hiccup_before_submit_is_recovered_in_a_fresh_tab(container, submissions):
    from internpilot.agents.recovery import TransientError

    c = container
    base = c.settings.discovery.fixture_url.rsplit("/api", 1)[0]
    real = c.application._run
    calls = {"n": 0}

    async def flaky(page, *a, **kw):
        calls["n"] += 1
        if calls["n"] == 1:
            raise TransientError("Page crashed")
        return await real(page, *a, **kw)

    c.application._run = flaky
    app = live_apply(c, mkjob(c, base, "/gh/30", company="Hiccup Co"))
    assert app.status == AppStatus.SUBMITTED, app.error
    assert calls["n"] == 2 and app.evidence["recovered"][0]["error"].startswith("TransientError")


def test_dashboard_verification_on_the_form_finishes_the_same_authorized_application(container, submissions):
    """With the dashboard open, an authorized application waits on its filled form while the person completes the
    checkbox there. The widget stays visible once done; its answer token is what says so. Then one Submit."""
    c = container
    views = c.application.remote_views
    base = c.settings.discovery.fixture_url.rsplit("/api", 1)[0]
    before = len(submissions())
    offers: list[bool] = []
    real_offer = views.offer

    async def offer(*a):
        offers.append(await real_offer(*a))
        if offers[-1]:
            views.get(a[0]).touched = True  # stands in for the person's click on the widget in the dialog
        return offers[-1]

    views.offer = offer
    views.dashboard(True)
    try:
        app = live_apply(c, mkjob(c, base, "/fixtures/checkbox/92?solve_ms=6000", company="Widget Co"))
        dry = c.application.apply(mkjob(c, base, "/fixtures/checkbox/93?solve_ms=1000", company="Widget Dry"), submit=False)
    finally:
        views.dashboard(False)
        del views.offer
    assert app.status == AppStatus.SUBMITTED, app.error
    assert offers == [True], offers  # offered once, for the authorized application only
    assert app.evidence["challenge"]["stage"] == "on_form"
    assert c.db.intent_state(app.id) == "confirmed" and len(c.db.list_applications(app.job_id)) == 1
    assert dry.status == AppStatus.DRY_RUN_OK, dry.error
    assert len(submissions()) == before + 1
    assert views.prompt() is None and not views.active()


def _dashboard_open(c, touch: bool):
    """A visible dashboard tab; with touch, the person uses the viewer as soon as the check is offered."""
    views = c.application.remote_views
    real_offer = views.offer

    async def offer(*a):
        ok = await real_offer(*a)
        if ok and touch:
            views.get(a[0]).touched = True
        return ok

    views.offer = offer
    views.dashboard(True)

    def close():
        views.dashboard(False)
        del views.offer
    return close


def test_a_form_the_person_sends_from_the_dashboard_is_recorded_once_and_never_sent_again(container, submissions):
    c = container
    base = c.settings.discovery.fixture_url.rsplit("/api", 1)[0]
    before = len(submissions())
    close = _dashboard_open(c, touch=True)
    try:
        app = live_apply(c, mkjob(c, base, "/fixtures/checkbox/94?send_ms=4000", company="Self Send Co"))
    finally:
        close()
    assert app.status == AppStatus.SUBMITTED, app.error
    assert len(submissions()) == before + 1


def test_a_token_the_widget_fills_by_itself_is_not_taken_as_the_persons_answer(container, submissions):
    c = container
    base = c.settings.discovery.fixture_url.rsplit("/api", 1)[0]
    before = len(submissions())
    c.settings.application.human_wait_minutes = 0.15
    close = _dashboard_open(c, touch=False)
    try:
        app = live_apply(c, mkjob(c, base, "/fixtures/checkbox/95?solve_ms=500", company="Auto Token Co"))
    finally:
        close()
    assert app.status == AppStatus.NEEDS_HUMAN and "not completed in time" in app.error, app.error
    assert c.db.intent_state(app.id) is None and len(submissions()) == before


def test_a_site_known_to_challenge_is_clicked_only_with_the_dashboard_slot_held(container, submissions):
    """The slot is held before the click, but the form is not shown unless a check follows it: the person never
    holds a second Submit button while the agent waits for its turn to click."""
    c = container
    views = c.application.remote_views
    base = c.settings.discovery.fixture_url.rsplit("/api", 1)[0]
    first = live_apply(c, mkjob(c, base, "/fixtures/gate/96"))  # the sim host now "answers Submit with a CAPTCHA"
    assert first.status == AppStatus.NEEDS_HUMAN, first.error
    before = len(submissions())
    reserved, attached = [], []
    real_reserve, real_attach = views.reserve, views.attach

    def reserve(*a):
        reserved.append(real_reserve(*a))
        return reserved[-1]

    async def attach(*a):
        attached.append(a[0])
        return await real_attach(*a)

    views.reserve, views.attach = reserve, attach
    views.dashboard(True)
    try:
        app = live_apply(c, mkjob(c, base, "/gh/97", company="Watched Co"))
    finally:
        views.dashboard(False)
        del views.reserve, views.attach
    assert app.status == AppStatus.SUBMITTED, app.error
    assert reserved == [True] and attached == []
    assert len(submissions()) == before + 1 and views.prompt() is None and views.available() is False


def test_the_dashboard_prompt_slot_is_single_and_hidden_until_shown():
    from internpilot.remote_view import RemoteViews

    v = RemoteViews()
    assert not v.reserve("j1", 1, "A")  # no dashboard open
    v.dashboard(True)
    assert v.available() and v.reserve("j1", 1, "A")
    assert v.prompt() is None and not v.available() and not v.reserve("j2", 2, "B")
    v.dashboard(False)
    import asyncio
    assert asyncio.run(v.offer("j1", 1, "A", page=None)) is False  # reserved, but the dashboard closed
    asyncio.run(v.detach("j1"))
    v.dashboard(True)
    assert v.available()
