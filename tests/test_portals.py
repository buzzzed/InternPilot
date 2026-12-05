"""End-to-end browser tests against the simulated employer portals."""
import pytest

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
    app = c.application.apply(j, submit=True)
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


def test_lever_landing_then_apply(container, submissions):
    c = container
    base = c.settings.discovery.fixture_url.rsplit("/api", 1)[0]
    app = c.application.apply(mkjob(c, base, "/lever/2", company="Nimbus AI"), submit=True)
    assert app.status == AppStatus.SUBMITTED, app.error
    data = submissions()[-1]["data"]
    assert data["name"] == "Alex Rivera" and data["py"] == "Yes"


def test_multistep_pauses_on_attestation_then_resumes(container, submissions):
    c = container
    base = c.settings.discovery.fixture_url.rsplit("/api", 1)[0]
    j = mkjob(c, base, "/multi/3", title="Firmware Engineering Intern, Summer 2027", company="Siliconix")
    app = c.application.apply(j, submit=True)
    assert app.status == AppStatus.NEEDS_INPUT, app.error
    qs = c.db.list_questions("open")
    assert any("certify" in q.question.lower() for q in qs)
    for q in qs:
        c.db.answer_question(q.id, "Yes")
    c.profile.invalidate_kb()
    app2 = c.application.apply(j, submit=True)
    assert app2.status == AppStatus.SUBMITTED, app2.error
    data = submissions()[-1]["data"]
    assert data["degree"] == "Bachelor's Degree" and data["exp"] == "Yes" and data["att"] == "on"


def test_captcha_pauses_for_human(container, submissions):
    c = container
    base = c.settings.discovery.fixture_url.rsplit("/api", 1)[0]
    before = len(submissions())
    app = c.application.apply(mkjob(c, base, "/captcha/4"), submit=True)
    assert app.status == AppStatus.NEEDS_HUMAN and len(submissions()) == before


def test_login_wall_pauses(container):
    c = container
    base = c.settings.discovery.fixture_url.rsplit("/api", 1)[0]
    app = c.application.apply(mkjob(c, base, "/login/5"), submit=True)
    assert app.status == AppStatus.NEEDS_LOGIN and "sign-in required" in app.error


def test_flaky_portal_recovers(container, submissions):
    c = container
    base = c.settings.discovery.fixture_url.rsplit("/api", 1)[0]
    app = c.application.apply(mkjob(c, base, "/flaky/10"), submit=True)
    assert app.status == AppStatus.SUBMITTED, app.error
    assert any("retry" in e["message"] for e in c.db.events())


def test_expired_posting(container):
    c = container
    base = c.settings.discovery.fixture_url.rsplit("/api", 1)[0]
    app = c.application.apply(mkjob(c, base, "/expired/11"), submit=True)
    assert app.status == AppStatus.EXPIRED


def test_never_applies_twice(container, submissions):
    c = container
    base = c.settings.discovery.fixture_url.rsplit("/api", 1)[0]
    j = mkjob(c, base, "/gh/1")
    assert c.application.apply(j, submit=True).status == AppStatus.SUBMITTED
    n = len(submissions())
    second = c.application.apply(j, submit=True)
    assert second.status == AppStatus.FAILED and "already applied" in second.error and len(submissions()) == n


def test_modern_portal_real_world_quirks(container, submissions):
    """Regression test for problems found on live Greenhouse/Ashby forms (dry runs, Dec 2026)."""
    c = container
    base = c.settings.discovery.fixture_url.rsplit("/api", 1)[0]
    app = c.application.apply(mkjob(c, base, "/modern/1", company="Skyward Autonomy"), submit=True)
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
    app = c.application.apply(mkjob(c, base, "/gh/7", company="Assist Co"), submit=True, human=True)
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
