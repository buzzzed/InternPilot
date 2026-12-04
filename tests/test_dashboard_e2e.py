"""Phase 4: the built React dashboard in a real browser, driving a real (dry-run) agent.

The agent runs `run_forever` in a background thread against the simulated portal. The test starts it from the
dashboard, watches results arrive over the live stream without reloading, answers the agent's question in the
action center (which resumes that application), visits every page, checks the live-submission gate holds, and
presses emergency stop. Refreshing and closing the page must never interrupt the agent.

Needs the production bundle (cd web && npm run build). Set INTERNPILOT_SCREENSHOTS=<dir> to save a screenshot of
each page (synthetic example profile only)."""
import os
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
        page.wait_for_timeout(400)  # let charts finish their first layout
        page.screenshot(path=str(Path(SHOTS) / f"{name}.png"), full_page=False)


def nav(page: Page):
    return page.get_by_role("navigation", name="Main")


def stat(page: Page, label: str):
    return page.get_by_role("group", name=label, exact=True).locator(".num").first


def test_dashboard_drives_a_dry_run_end_to_end(container):
    c = container
    assert c.settings.application.dry_run and not c.settings.application.auto_submit
    c.settings.discovery.interval_minutes = 60
    c.supervisor.set_mode("paused")
    agent = threading.Thread(target=c.supervisor.run_forever, name="agent", daemon=True)
    agent.start()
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

            # Connected, dry run, agent paused, nothing discovered yet.
            expect(page.get_by_test_id("connection")).to_have_text("Live", timeout=15_000)
            expect(page.get_by_text("◌ DRY RUN")).to_be_visible()
            expect(page.get_by_text("Agent paused")).to_be_visible(timeout=15_000)
            expect(stat(page, "Discovered")).to_have_text("0")

            # Start the agent from the dashboard, then refresh mid-cycle: the agent must not notice.
            page.get_by_role("button", name="Resume").click()
            expect(page.get_by_text("Agent running")).to_be_visible(timeout=15_000)
            page.reload()
            expect(page.get_by_test_id("connection")).to_have_text("Live", timeout=15_000)

            # Results arrive over the stream: no reload from here on.
            expect(stat(page, "Discovered")).to_have_text("12", timeout=90_000)
            wait_for(lambda: c.db.get_job(_id(c, "Acme Robotics")).status == JobStatus.DRY_RUN_OK, what="Acme dry run")
            wait_for(lambda: c.db.get_job(_id(c, "Siliconix")).status == JobStatus.NEEDS_INPUT, what="Siliconix question")
            expect(stat(page, "Verified submissions")).to_have_text("0")  # dry run: nothing is ever submitted
            shot(page, "01-overview")

            # Human action center: answer the agent's question; that application resumes by itself.
            nav(page).get_by_role("link", name="Action center").click()
            expect(page.get_by_role("tab").filter(has_text="Questions")).to_be_visible()
            q = page.locator("input[placeholder='Your answer'], select").first
            expect(q).to_be_visible(timeout=15_000)
            shot(page, "04-action-center")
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
            page.get_by_role("tab").filter(has_text="Uncertain submissions").click()
            expect(page.get_by_text("Nothing here")).to_be_visible()

            # Explorer: server-side search, then the score explanation.
            nav(page).get_by_role("link", name="Internships").click()
            expect(page.get_by_role("table", name="Internships")).to_be_visible()
            shot(page, "02-internships")
            page.get_by_label("Search").fill("Acme")
            expect(page.get_by_role("row").filter(has_text="Maple Tech")).to_have_count(0, timeout=10_000)
            acme = page.get_by_role("row").filter(has_text="Acme Robotics")
            expect(acme.first).to_be_visible()  # the posting and its cross-listed duplicate
            # The debounced search re-renders in steps: wait until every data row matches, not just one.
            wait_for(lambda: all("Acme" in t for t in page.get_by_role("row").all_inner_texts()[1:]),
                     what="search results limited to Acme")
            acme.first.click()
            expect(page.get_by_role("dialog")).to_be_visible()
            expect(page.get_by_role("dialog").get_by_text("Skills", exact=False).first).to_be_visible()
            shot(page, "02b-job-detail")
            page.keyboard.press("Escape")

            # Pipeline: all 17 states and the application attempts.
            nav(page).get_by_role("link", name="Pipeline").click()
            expect(page.get_by_role("list", name="Lifecycle states").get_by_role("listitem")).to_have_count(17)
            expect(page.get_by_role("table", name="Applications").get_by_role("row").nth(1)).to_be_visible()
            shot(page, "03-pipeline")
            page.get_by_role("table", name="Applications").get_by_role("row").nth(1).click()
            expect(page.get_by_text("Fields completed")).to_be_visible()
            page.keyboard.press("Escape")

            nav(page).get_by_role("link", name="Live monitor").click()
            expect(page.get_by_test_id("log")).to_contain_text("DRY_RUN_OK: Firmware Engineering Intern", timeout=15_000)
            shot(page, "05-monitor")

            nav(page).get_by_role("link", name="Analytics").click()
            expect(page.get_by_text("Applications over time · 60 days")).to_be_visible()
            expect(page.locator(".recharts-surface").first).to_be_visible()
            shot(page, "06-analytics")

            nav(page).get_by_role("link", name="Profile").click()
            expect(page.get_by_text("Identity (read-only)")).to_be_visible()
            shot(page, "07-profile")

            # Settings: the live-submission gate cannot be passed without the typed phrase.
            nav(page).get_by_role("link", name="Settings").click()
            enable = page.get_by_role("button", name="Enable live submissions")
            expect(enable).to_be_disabled()
            shot(page, "08-settings")
            box = page.get_by_label("Confirmation phrase")
            if box.is_enabled():
                box.fill("enable live submissions please")
                expect(enable).to_be_disabled()
            assert c.settings.application.dry_run is True

            # Emergency stop from the header; the dashboard (and the agent process) stay up.
            page.get_by_role("button", name="Emergency stop").first.click()
            page.get_by_role("button", name="Confirm stop").click()
            expect(page.get_by_text("Agent stopped")).to_be_visible(timeout=15_000)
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
