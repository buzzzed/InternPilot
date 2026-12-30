"""Form-filling faults seen on real Greenhouse boards on 2026-12-30: a page that rebuilds its form just after showing
it, a school search that answers after the old fixed wait, and headings whose real question is in the help text."""
import asyncio
import time

import pytest
from playwright.async_api import async_playwright
from test_candidate_intelligence import job, pa, transfer_profile  # noqa: F401 - fixtures
from test_confidence_flow import make

from internpilot.ats.forms import SCAN_JS, settle_start

pytestmark = pytest.mark.timeout(60)

FORM = """<label for=first>First Name *</label><input id=first required>
<label for=last>Last Name *</label><input id=last required>
<label for=mail>Email *</label><input id=mail required>"""


def on_page(html, use):
    async def go():
        async with async_playwright() as p:
            b = await p.chromium.launch()
            try:
                page = await b.new_page()
                await page.set_content(html)
                return await use(page)
            finally:
                await b.close()
    return asyncio.run(go())


HELD = "() => Object.fromEntries([...document.querySelectorAll('input')].map(e => [e.id, e.value]))"
# What React does when it takes over a server-rendered page: every element is replaced, and what was typed is gone.
REBUILD = "<script>window.rebuild = () => { const f = document.querySelector('form'); f.innerHTML = window.src; };" \
          "window.src = document.querySelector('form').innerHTML;</script>"


def test_a_form_rebuilt_during_filling_is_filled_again(pa, db):  # noqa: F811
    ff = make(pa, db, mode=None)

    async def use(page):
        fields = await page.evaluate(SCAN_JS)
        rep = await ff.fill(page, job(), fields)
        await page.evaluate("() => window.rebuild()")
        assert (await page.evaluate(HELD))["first"] == ""
        lost = await ff.refill(page, job(), rep)
        return rep, lost, await page.evaluate(HELD)

    rep, lost, held = on_page(f"<form>{FORM}</form>{REBUILD}", use)
    assert lost == [] and all(held[k] for k in ("first", "last", "mail"))
    assert held["first"] == rep.filled["First Name *"]


def test_a_form_that_keeps_clearing_itself_is_reported(pa, db):  # noqa: F811
    ff = make(pa, db, mode=None)
    eat = "<script>document.addEventListener('input', e => setTimeout(() => { e.target.value = ''; }, 50))</script>"

    async def use(page):
        rep = await ff.fill(page, job(), await page.evaluate(SCAN_JS))
        await page.wait_for_timeout(150)
        return await ff.refill(page, job(), rep)

    assert "First Name *" in on_page(f"<form>{FORM}</form>{eat}", use)


def test_an_untouched_form_is_not_filled_twice(pa, db):  # noqa: F811
    ff = make(pa, db, mode=None)
    count = "<script>window.n = 0; document.addEventListener('input', () => { window.n++; })</script>"

    async def use(page):
        rep = await ff.fill(page, job(), await page.evaluate(SCAN_JS))
        n = await page.evaluate("window.n")
        assert await ff.refill(page, job(), rep) == []
        return n, await page.evaluate("window.n")

    before, after = on_page(f"<form>{FORM}</form>{count}", use)
    assert before == after


def test_filling_waits_for_the_page_to_finish_starting():
    async def use(page):
        await page.evaluate("() => { setTimeout(() => window.rebuild(), 350); setTimeout(() => { window.rebuild();"
                            " window.done = true; }, 700); }")
        await settle_start(page)
        late = await page.evaluate("window.done === true")
        t = time.perf_counter()
        await settle_start(page)
        return late, time.perf_counter() - t

    late, idle = on_page(f"<form>{FORM}</form>{REBUILD}", use)
    assert late and idle < 1.2


def lookup(after_ms, empty="No options"):
    """A dropdown that searches as you type and answers after `after_ms`."""
    return f"""<form><label for=school>School *</label>
<input id=school role=combobox aria-required=true aria-controls=lb autocomplete=off><div id=lb></div></form>
<script>
const box = document.getElementById('school'), lb = document.getElementById('lb');
const all = ['Aalto University', 'Abilene University', 'State Technical University'];
const show = l => {{ lb.innerHTML = l.length ? l.map(o => `<div role=option>${{o}}</div>`).join('')
                                            : '<div class=notice>{empty}</div>'; }};
let t; box.addEventListener('input', () => {{ lb.innerHTML = '<div>Loading...</div>'; clearTimeout(t);
  t = setTimeout(() => show(all.filter(o => o.toLowerCase().includes(box.value.toLowerCase()))), {after_ms}); }});
box.addEventListener('click', () => show(all.slice(0, 2)));
lb.addEventListener('click', e => {{ window.picked = e.target.innerText; }});
</script>"""


@pytest.mark.parametrize("after_ms", [100, 1800])
def test_a_slow_school_search_is_waited_for(pa, db, after_ms):  # noqa: F811
    from internpilot.agents.profile import Answer

    ff = make(pa, db, mode=None)

    async def use(page):
        got = await ff._combobox(page, page.locator("#school"), Answer("State Technical University", "profile"))
        return got, await page.evaluate("window.picked")

    assert on_page(lookup(after_ms), use) == ("State Technical University",) * 2


def test_a_search_that_finds_nothing_does_not_wait_the_longest_time(pa, db):  # noqa: F811
    from internpilot.agents.profile import Answer

    ff = make(pa, db, mode=None)

    async def use(page):
        t = time.perf_counter()
        got = await ff._combobox(page, page.locator("#school"), Answer("Nowhere College", "profile"))
        return got, time.perf_counter() - t

    got, took = on_page(lookup(100), use)
    assert got is None and took < 3.0


def described(label, text):
    return f"""<form><label for=q1>{label}<span>*</span></label><select id=q1 required>
<option value=''>Select...</option><option>Yes</option><option>No</option></select>
<div id=q1-description class=question-description><p>{text}</p></div></form>"""


@pytest.mark.parametrize("label, text, want", [
    ("HISTORY WITH ACME", "Have you previously applied to a position at Acme?",
     "HISTORY WITH ACME*: Have you previously applied to a position at Acme?"),
    ("Conflict of Interest", "In the last 5 years, have you overseen Acme's contracts for the government?",
     "Conflict of Interest*: In the last 5 years, have you overseen Acme's contracts for the government?"),
    ("Do you need sponsorship?", "See our policy. Any questions?", "Do you need sponsorship?*"),   # already a question
    ("Phone", "Which number should we call?", "Phone*"),
    ("LOCATION PREFERENCE", "We review these weekly.", "LOCATION PREFERENCE*"),      # the help asks nothing
])
def test_a_heading_carries_the_question_in_its_help_text(label, text, want):
    async def use(page):
        return (await page.evaluate(SCAN_JS))[0]

    f = on_page(described(label, text), use)
    assert f["label"].replace(" *", "*") == want and f["required"]


def test_the_application_log_answers_a_heading_about_past_applications(pa, db):  # noqa: F811
    from internpilot.agents import autonomy
    from internpilot.agents.resolver import Question
    from internpilot.models import Application, AppStatus

    q = Question("HISTORY WITH ACME*: Have you previously applied to a position at Acme?", "select", ["Yes", "No"], True)
    assert autonomy.settle(q, pa, db, "Acme").answer.value == "No"
    j = job()
    j.company = "Acme"
    db.save_job(j)
    a = Application(job_id=j.id, dry_run=False)
    a.status = AppStatus.SUBMITTED
    db.save_application(a)
    assert autonomy.settle(q, pa, db, "Acme").answer.value == "Yes"


def test_a_cancel_stops_the_second_pass(pa, db):  # noqa: F811
    """Cancelled between filling and reading back: what the page lost stays lost, and it is not called a failure."""
    ff = make(pa, db, mode=None)

    async def use(page):
        rep = await ff.fill(page, job(), await page.evaluate(SCAN_JS))
        await page.evaluate("() => window.rebuild()")
        ff.stop = lambda: True
        return await ff.refill(page, job(), rep), await page.evaluate(HELD)

    lost, held = on_page(f"<form>{FORM}</form>{REBUILD}", use)
    assert lost == [] and not any(held.values())
