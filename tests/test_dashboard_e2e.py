"""The built React dashboard in a real browser, driving a real (dry-run) agent.

The agent runs `run_forever` in a background thread against the simulated portal. The test resumes it from the
agent menu and watches results arrive over the live stream without reloading. It then:

- searches Explore, opens a posting, and queues one internship with Apply selected;
- follows the batch to completion;
- answers the agent's question in Needs Attention, which resumes that application;
- reads exactly what was entered in Applications;
- checks that Auto Submit is off in Settings (so all of it was a dry run) and visits the diagnostics pages;
- presses emergency stop.

Refreshing and closing the page must never interrupt the agent.

Needs the production bundle (cd web && npm run build). Set INTERNPILOT_SCREENSHOTS=<dir> to save a screenshot of
each page (synthetic example profile only)."""
import os
import re
import threading
import time
from pathlib import Path

import pytest
from conftest import LiveDashboard

from internpilot.dashboard.app import DIST
from internpilot.models import JobStatus

pytestmark = pytest.mark.timeout(300)

if not (DIST / "index.html").exists():
    if os.environ.get("CI"):
        raise RuntimeError("dashboard bundle missing: CI must run `npm run build` in web/ before the tests")
    pytest.skip("dashboard bundle not built (cd web && npm run build)", allow_module_level=True)

from playwright.sync_api import Page, expect, sync_playwright  # noqa: E402

SHOTS = os.environ.get("INTERNPILOT_SCREENSHOTS")
TERMINAL = {JobStatus.DRY_RUN_OK, JobStatus.NEEDS_INPUT, JobStatus.NEEDS_HUMAN, JobStatus.FAILED}


def wait_for(pred, timeout=90.0, what="condition"):
    end = time.time() + timeout
    while time.time() < end:
        if pred():
            return
        time.sleep(0.2)
    raise AssertionError(f"timed out waiting for {what}")


def shot(page: Page, name: str) -> None:
    if SHOTS:
        Path(SHOTS).mkdir(parents=True, exist_ok=True)
        page.wait_for_timeout(400)  # let animations and charts settle
        page.screenshot(path=str(Path(SHOTS) / f"{name}.png"), full_page=False)


def seed_synthetic_logos(c) -> None:
    """For documentation screenshots only: simple generated marks for the simulated companies (the simulated portal
    publishes none, so the app would show initials), stored the way the logo cache stores real ones."""
    from PIL import Image, ImageDraw

    from internpilot.logos import LogoInfo, LogoStore, company_key
    st = LogoStore(c.settings.data_path / "logos")
    marks = {"Acme Robotics": ("#ff5a1f", "tri"), "Nimbus AI": ("#5b5bf0", "dot"), "Guarded Systems": ("#0f766e", "bar"),
             "Megacorp": ("#111111", "ring"), "Siliconix": ("#e11d48", "tri"), "Wobbly Cloud": ("#0ea5e9", "dot")}
    for name, (color, kind) in marks.items():
        im = Image.new("RGBA", (128, 128), color)
        d = ImageDraw.Draw(im)
        if kind == "tri":
            d.polygon([(64, 30), (100, 96), (28, 96)], fill="white")
        elif kind == "dot":
            d.ellipse([36, 36, 92, 92], fill="white")
        elif kind == "bar":
            d.rectangle([30, 54, 98, 74], fill="white")
        else:
            d.ellipse([34, 34, 94, 94], outline="white", width=10)
        key = company_key(name)
        im.save(st.root / f"{key}.png")
        st.index[key] = LogoInfo(key=key, ok=True, name=name, file=f"{key}.png", source="synthetic", width=128,
                                 height=128, tile="none")
    st._save()


def nav(page: Page):
    return page.get_by_role("navigation", name="Main")


def agent_menu(page: Page):
    page.get_by_role("button", name="Agent", exact=True).click()
    return page.get_by_role("dialog", name="Agent")


def rows(page: Page):
    return page.get_by_role("table", name="Internships").get_by_role("row")


def test_dashboard_drives_a_dry_run_end_to_end(container):
    c = container
    c.settings.application.autonomy = "ask"      # answering a question in the page is part of this journey
    assert c.settings.application.dry_run and not c.settings.application.auto_submit
    c.settings.discovery.interval_minutes = 60
    c.supervisor.set_mode("paused")
    agent = threading.Thread(target=c.supervisor.run_forever, name="agent", daemon=True)
    agent.start()
    if SHOTS:
        seed_synthetic_logos(c)
    dash = LiveDashboard(c, poll_s=0.25)
    errors: list[str] = []
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch()
            ctx = browser.new_context(viewport={"width": 1440, "height": 900}, color_scheme="dark")
            page = ctx.new_page()
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.on("console", lambda m: m.type == "error" and errors.append(m.text))
            page.goto(dash.base + "/")

            expect(page.get_by_role("heading", name="Application map")).to_be_visible()
            nav(page).get_by_role("link", name="Explore").click()
            # Explore in dry run, agent paused, event stream connected.
            expect(page.get_by_role("table", name="Internships")).to_be_visible()
            expect(page.get_by_role("link", name="Dry run")).to_be_visible()
            expect(page.get_by_test_id("agent-state")).to_have_text("Paused", timeout=15_000)
            menu = agent_menu(page)
            expect(menu.get_by_test_id("connection")).to_have_text("Live", timeout=15_000)

            # Resume from the agent menu, then refresh mid-cycle: the agent must not notice.
            menu.get_by_role("button", name="Resume").click()
            expect(page.get_by_test_id("agent-state")).to_have_text("Running", timeout=15_000)
            page.reload()
            expect(page.get_by_test_id("agent-state")).to_have_text("Running", timeout=15_000)

            # Results arrive over the stream: no reload from here on.
            wait_for(lambda: c.db.get_job(_id(c, "Acme Robotics")).status == JobStatus.DRY_RUN_OK, what="Acme dry run")
            wait_for(lambda: c.db.get_job(_id(c, "Siliconix")).status == JobStatus.NEEDS_INPUT, what="Siliconix question")
            acme = rows(page).filter(has_text="Acme Robotics")
            expect(acme.filter(has_text="Filled · not submitted").first).to_be_visible(timeout=15_000)
            table = page.get_by_role("table", name="Internships")
            expect(table.get_by_text("Submitted", exact=True)).to_have_count(0)  # dry run: nothing is ever submitted
            expect(nav(page).get_by_role("link", name=re.compile(r"Needs Attention\s*\d+"))).to_be_visible()
            expect(page.get_by_test_id("apply-all")).to_have_text(re.compile(r"Apply all \d+"))
            shot(page, "01-explore")

            # Server-side search, then the posting with its score explanation.
            search = page.get_by_role("textbox", name="Search")
            search.fill("Acme")
            # Split-flap tiles can change case visually. Check the accessible company name.
            results = page.get_by_role("rowgroup").get_by_role("checkbox")
            expect(results.first).to_have_accessible_name(re.compile("Select Acme"), timeout=10_000)
            expect(page.get_by_role("rowgroup").get_by_role("checkbox",
                    name=re.compile(r"^Select (?!Acme)"))).to_have_count(0, timeout=10_000)
            acme.first.get_by_role("cell").nth(2).click()
            expect(page.get_by_role("dialog")).to_be_visible()
            expect(page.get_by_role("dialog").get_by_text("Why it matches")).to_be_visible()
            shot(page, "02-posting")
            page.keyboard.press("Escape")

            # Apply selected queues exactly the picked internship; the batch indicator follows it to the end.
            pick = _pick_unapplied(c)
            job = c.db.get_job(pick)
            search.fill(job.title)
            row = rows(page).filter(has_text=job.title).filter(has_text=job.company).first
            expect(row).to_be_visible(timeout=10_000)
            row.get_by_role("checkbox").check()
            page.get_by_role("button", name=re.compile(r"Apply selected\s*1")).click()
            expect(page.get_by_role("status")).to_contain_text("Queued 1 application", timeout=10_000)
            wait_for(lambda: c.db.get_job(pick).status in TERMINAL, what="the selected application to finish")
            expect(page.get_by_test_id("batch-progress")).to_have_text(re.compile(r"1\s*/\s*1"), timeout=20_000)
            page.get_by_role("button", name="Application progress").click()
            expect(page.get_by_role("dialog", name="Application progress")).to_contain_text("Batch complete")
            expect(page.get_by_role("dialog", name="Application progress")).to_contain_text("never submitted")
            shot(page, "03-batch")
            page.keyboard.press("Escape")

            # Needs Attention: answer the agent's questions; that application resumes by itself.
            nav(page).get_by_role("link", name=re.compile("Needs Attention")).click()
            expect(page.get_by_role("heading", name="Needs Attention")).to_be_visible()
            expect(page.get_by_text("Siliconix").first).to_be_visible(timeout=15_000)
            shot(page, "04-needs-attention")
            for _ in range(10):  # answer every open question for Siliconix
                field = page.locator("input[placeholder='Your answer'], select").first
                if not field.count():
                    break
                if field.evaluate("e => e.tagName") == "SELECT":
                    field.select_option(index=1)
                else:
                    field.fill("Yes")
                page.get_by_role("button", name="Save").first.click()
                page.wait_for_timeout(400)
            wait_for(lambda: c.db.get_job(_id(c, "Siliconix")).status == JobStatus.DRY_RUN_OK, what="resumed dry run")

            # Applications: exactly what was entered, and "filled" is never shown as "submitted".
            nav(page).get_by_role("link", name="Applications").click()
            app_row = page.get_by_role("row").filter(has_text="Acme Robotics").first
            expect(app_row).to_be_visible(timeout=15_000)
            shot(page, "05-applications")
            app_row.click()
            sheet = page.get_by_role("dialog")
            expect(sheet.get_by_text("Filled, not submitted")).to_be_visible()
            expect(sheet.get_by_text(re.compile("What InternPilot entered"))).to_be_visible()
            shot(page, "06-application-detail")
            page.keyboard.press("Escape")

            page.get_by_role("button", name=re.compile(r"Clear drafts \(\d+\)")).click()
            expect(app_row).to_have_count(0)
            page.get_by_role("button", name=re.compile(r"Cleared \(\d+\)")).click()
            expect(app_row).to_be_visible()
            page.get_by_role("button", name="Restore all", exact=True).click()
            expect(page.get_by_text("Drafts restored.")).to_be_visible()
            expect(app_row).to_be_visible()

            # Settings: the Auto Submit switch is the submission mode; it is off, so everything above was a dry run.
            page.get_by_role("link", name="Settings").click()
            expect(page.get_by_role("heading", name="General")).to_be_visible()
            expect(page.get_by_role("switch", name="Auto Submit")).to_have_attribute("aria-checked", "false")
            shot(page, "07-settings")
            assert c.settings.application.dry_run is True and not c.db.authorized_ids([pick])

            # My Profile: its own tab, sections that open in place and save as you type.
            page.get_by_role("navigation", name="Main").get_by_role("link", name="Profile").click()
            expect(page.get_by_role("heading", name="My Profile")).to_be_visible()
            page.get_by_role("button", name="Personal information").click()
            first = page.get_by_role("textbox", name="Legal first name")
            expect(first).to_be_visible()
            first.fill("Alexandra")
            expect(page.get_by_role("status")).to_have_text("Saved", timeout=10_000)
            assert c.profile.p.personal.first_name == "Alexandra"
            shot(page, "08-profile")
            page.get_by_role("link", name="Settings").click()
            settings_nav = page.get_by_role("navigation", name="Settings")

            # Diagnostics keep the technical views out of the main app.
            settings_nav.get_by_role("link", name="Diagnostics").click()
            expect(page.get_by_test_id("log")).to_contain_text("DRY_RUN_OK: Firmware Engineering Intern", timeout=15_000)
            shot(page, "09-diagnostics")
            page.get_by_role("link", name="Pipeline", exact=True).click()
            expect(page.get_by_role("list", name="Lifecycle states").get_by_role("listitem")).to_have_count(17)
            page.get_by_role("link", name="Analytics", exact=True).click()
            expect(page.get_by_text("Applications over time · 60 days")).to_be_visible()
            expect(page.locator(".recharts-surface").first).to_be_visible()

            # Emergency stop from the agent menu; the dashboard (and the agent process) stay up.
            menu = agent_menu(page)
            menu.get_by_role("button", name="Emergency stop").click()
            menu.get_by_role("button", name="Confirm stop").click()
            expect(page.get_by_test_id("agent-state")).to_have_text("Stopped", timeout=15_000)
            assert c.db.get_state("halt_inflight") == "1"

            # Closing the dashboard never stops the agent.
            ctx.close()
            browser.close()
        time.sleep(2.5)
        assert agent.is_alive()
        assert c.supervisor.mode == "stopped"
        assert errors == [], errors
    finally:
        c.settings.stop_file.write_text("stop")  # the CLI stop: run_forever returns
        c.supervisor._wake.set()
        agent.join(30)
        dash.stop()
    assert not agent.is_alive()


def _id(c, company: str) -> str:
    return next(j.id for j in c.db.list_jobs(limit=100) if j.company == company)


def _pick_unapplied(c) -> str:
    """An eligible internship the agent left for the person (below the auto-apply score) on a fillable portal."""
    jobs = c.db.list_jobs(limit=100)
    for j in jobs:
        if j.status == JobStatus.QUEUED_REVIEW and "/gh/" in (j.apply_url or ""):
            return j.id
    raise AssertionError(f"no unapplied Greenhouse posting: {[(j.company, j.status.value) for j in jobs]}")


def test_auto_submit_from_explore_to_submitted_with_evidence(container, submissions):
    """Auto Submit in a real browser: switch it on in Explore, press Apply selected, and the running agent fills,
    checks, submits and verifies that one internship; Applications shows it under Submitted with its evidence."""
    c = container
    c.settings.matching.auto_queue = False  # only what is picked here is applied to
    c.settings.discovery.interval_minutes = 60
    c.supervisor.run_cycle(apply=False)
    acme = _id(c, "Acme Robotics")
    c.db._exec("UPDATE jobs SET status='queued_review' WHERE id=:i", {"i": acme})
    assert c.application.apply(c.db.get_job(acme), submit=False).status.value == "dry_run_ok"  # tested first
    agent = threading.Thread(target=c.supervisor.run_forever, name="agent", daemon=True)
    agent.start()
    dash = LiveDashboard(c, poll_s=0.25)
    errors: list[str] = []
    before = len(submissions())
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch()
            page = browser.new_page(viewport={"width": 1440, "height": 900}, color_scheme="dark")
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.goto(dash.base + "/explore")
            switch = page.get_by_role("switch", name="Auto Submit")
            expect(switch).to_have_attribute("aria-checked", "false", timeout=15_000)
            switch.click()
            expect(switch).to_have_attribute("aria-checked", "true", timeout=10_000)
            assert c.settings.application.auto_submit and not c.settings.application.dry_run

            page.get_by_role("textbox", name="Search").fill("Acme")
            row = rows(page).filter(has_text="Acme Robotics").first
            expect(row).to_be_visible(timeout=10_000)
            row.get_by_role("checkbox").check()
            page.get_by_role("button", name=re.compile(r"Apply selected\s*1")).click()
            expect(page.get_by_role("status")).to_contain_text("Auto Submit on", timeout=10_000)
            wait_for(lambda: c.db.get_job(acme).status == JobStatus.SUBMITTED, timeout=120, what="Acme submitted")
            shot(page, "09-auto-submit-explore")

            nav(page).get_by_role("link", name="Applications").click()
            page.get_by_role("group", name="Filter applications").get_by_role("button", name="Submitted", exact=True).click()
            app_row = page.get_by_role("row").filter(has_text="Acme Robotics").first
            expect(app_row).to_be_visible(timeout=15_000)
            app_row.click()
            sheet = page.get_by_role("dialog")
            expect(sheet.get_by_text("Submission record")).to_be_visible()
            expect(sheet.get_by_text(re.compile("Confirmation message on the page"))).to_be_visible()
            expect(sheet.get_by_text(re.compile(r"SIM-\d+")).first).to_be_visible()
            shot(page, "10-submitted-evidence")
            page.keyboard.press("Escape")

            # Off again: back to dry run.
            nav(page).get_by_role("link", name="Explore").click()
            page.get_by_role("switch", name="Auto Submit").click()
            expect(page.get_by_role("switch", name="Auto Submit")).to_have_attribute("aria-checked", "false", timeout=10_000)
            assert c.settings.application.dry_run is True
            browser.close()
        assert [s["variant"] for s in submissions()[before:]] == ["gh"]
        assert errors == [], errors
    finally:
        c.settings.stop_file.write_text("stop")
        c.supervisor._wake.set()
        agent.join(30)
        dash.stop()


def test_verification_popup_continues_same_application(container, submissions):
    """Only the synthetic portal has this test button. The viewer must never launch an Apply action."""
    from conftest import live_apply
    from test_portals import mkjob

    c = container
    views = c.application.remote_views
    base = c.settings.discovery.fixture_url.rsplit("/api", 1)[0]
    job = mkjob(c, base, "/fixtures/gate/950")
    before = len(submissions())
    dash = LiveDashboard(c)
    results = []
    worker = threading.Thread(target=lambda: results.append(live_apply(c, job)), daemon=True)
    c.settings.application.human_wait_minutes = 1
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch()
            page = browser.new_page(viewport={"width": 1280, "height": 850})
            page.goto(dash.base + "/")
            wait_for(views.available, timeout=15, what="dashboard subscription")
            worker.start()
            popup = page.get_by_role("dialog", name="Verify with Acme Robotics")
            image = popup.get_by_alt_text("The application page")
            expect(image).to_be_visible(timeout=30000)
            shot(page, "verification-desktop")
            popup.get_by_role("button", name="Minimize").click()
            page.set_viewport_size({"width": 375, "height": 812})
            page.get_by_role("button", name="Continue verification", exact=False).click()
            expect(image).to_be_visible(timeout=10000)
            popup.get_by_role("button", name="Zoom").click()
            shot(page, "verification-phone")
            assert not c.db.get_state("human_request") and len(submissions()) == before
            frame = views.get(job.id).frame
            box = image.bounding_box()
            # Local fixture's own Confirm synthetic test button, at (240,70) CSS pixels.
            image.click(position={"x": 240 * box["width"] / frame.width, "y": 70 * box["height"] / frame.height})
            expect(popup).not_to_be_visible(timeout=35000)
            worker.join(10)
            assert results[0].status.value == "submitted", results[0].error
            assert len(c.db.list_applications(job.id)) == 1 and len(submissions()) == before + 1
            assert c.db.intent_state(results[0].id) == "confirmed"
            assert page.url == dash.base + "/"
            browser.close()
    finally:
        if worker.is_alive():
            c.application.halted = lambda: True
            worker.join(12)
        dash.stop()
