"""Application reliability benchmark (synthetic candidates and simulated portals only; no model calls).

    python scripts/benchmark_applications.py --label before
    python scripts/benchmark_applications.py --label after --compare docs/benchmarks/applications-before.json

Two parts:

* **Field accuracy.** Each synthetic engineering candidate (profiles/example_profile.yaml plus the discipline
  profiles in profiles/benchmark/) applies, as a dry run, to the four portal dialects in sim_portal/scenarios.py
  (Greenhouse, Lever, Ashby, SmartRecruiters). What is actually in each form (read from the page, shadow DOM
  included) is compared field by field with an answer key written independently of the agent. Questions the agent
  rightly asks are then answered the way a student would and the application resumes, until it reaches Submit.
* **Recovery and status.** Live applications to the simulated portals with injected faults (503s, busy portals,
  slow forms, crashed tabs, a crash after Submit, quiet confirmations, CAPTCHAs, sign-in walls, closed postings,
  duplicate listings). Each must end in the right state, and nothing may be submitted twice.

**Confidence** (decision 082) is measured with `--confidence-mode off|shadow|enforce` on the forms above, and with
`--hard tune|held_out`, which fills the constructed cases in sim_portal/hard_cases.py in all three modes and compares
them. Thresholds were tuned on the `tune` questions with the TUNING profiles only:

    python scripts/benchmark_applications.py --hard held_out --label confidence-held-out

Metrics: field accuracy, silent wrong fills, unnecessary questions (round one, and questions repeated after the
student already answered them), dry-run completion (alone, and after answering), interventions per application,
recovery success, status accuracy, duplicate submissions, latency. Paid model calls are off (provider none), so
this measures the deterministic system; AI-dependent paths are listed as untested in the output.
"""
from __future__ import annotations

import argparse
import json
import re
import shutil
import statistics
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

import httpx
import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from internpilot.cli import start_sim_portal  # noqa: E402
from internpilot.config import Settings  # noqa: E402
from internpilot.container import build  # noqa: E402
from internpilot.models import AppStatus, Job, JobStatus  # noqa: E402
from internpilot.pdfutil import write_minimal_pdf  # noqa: E402
from sim_portal import hard_cases  # noqa: E402
from sim_portal.scenarios import PORTALS, STUDENT_ANSWERS, expected, scen_url  # noqa: E402

PROFILES = ["example", "mechanical", "electrical_masters", "civil_transfer", "chemical", "aerospace",
            "mechanical_freshman_no_experience", "biomedical"]
# Confidence thresholds were chosen on the first four; results are reported on the last four.
TUNING, HOLDOUT = PROFILES[:4], PROFILES[4:]
POSTINGS = {  # discipline -> (title, description)
    "example": ("Embedded Software Intern (Summer 2027)", "Firmware in C and Python on Linux; I2C sensors."),
    "mechanical": ("Mechanical Design Engineering Intern - Summer 2027", "SolidWorks, FEA and prototyping."),
    "electrical_masters": ("Power Electronics Engineering Intern, Summer 2027", "Converters, PCB design, MATLAB."),
    "civil_transfer": ("Civil Engineering Intern (Summer 2027)", "Site design in Civil 3D, surveying."),
    "chemical": ("Process Engineering Intern - Summer 2027", "Aspen Plus process models and lab work."),
    "aerospace": ("Propulsion Engineering Intern (Summer 2027)", "CFD, test stands and MATLAB analysis."),
    "mechanical_freshman_no_experience": ("Manufacturing Engineering Intern, Summer 2027", "Shop floor, CAD."),
    "biomedical": ("Medical Device R&D Intern (Summer 2027)", "Device testing, MATLAB, SolidWorks."),
}
UNTESTED_AI = [
    "Written answers to open questions (response model): with no model, only the 'why this role' template is "
    "written; every other essay goes to the student",
    "Field resolution by the model (resolve) for questions the rules cannot settle (unusual wording, custom "
    "dropdowns whose options don't match a profile fact)",
    "Cover letters (response model)",
    "Option repair by the model when a profile value matches no option (e.g. a major listed under another name)",
    "Résumé reading (resume_extract) and email labelling (classify)",
]


def synth_profile(name: str, dest: Path) -> dict:
    """The candidate's profile with the synthetic contact details every application form asks for."""
    src = ROOT / "profiles" / ("example_profile.yaml" if name == "example" else f"benchmark/{name}.yaml")
    p = yaml.safe_load(src.read_text())
    if name != "example":
        p["personal"] = {**p.get("personal", {}), "phone": "555-010-0142",
                         "address": {"street": "1 Sample Rd", "city": "Columbus", "state": "Ohio", "state_abbr": "OH",
                                     "zip": "43210", "country": "United States"},
                         "links": {"linkedin": "https://www.linkedin.com/in/synthetic-candidate-example"}}
    p["personal"].setdefault("links", {})
    p.setdefault("preferences", {}).setdefault("start_date", "May 2027")
    dest.write_text(yaml.safe_dump(p, sort_keys=False))
    return p


def settings_for(tmp: Path, confidence: str = "shadow") -> Settings:
    write_minimal_pdf(tmp / "resume.pdf", "Synthetic Candidate - synthetic resume")
    s = Settings(data_dir=str(tmp), profile_path=str(tmp / "profile.yaml"), db_path=str(tmp / "bench.db"))
    s.application.resume_path = str(tmp / "resume.pdf")
    s.application.min_seconds_between = 0
    s.application.per_host_start_seconds = 0
    s.application.page_timeout_ms = 15_000
    s.application.human_wait_minutes = 1
    s.application.confidence.mode = confidence  # type: ignore[assignment]
    # "auto" is measured as it ships: with InternPilot settling questions itself (decision 083). The other modes ask.
    s.application.autonomy = "full" if confidence == "auto" else "ask"
    s.llm.provider = "none"
    s.matching.embedder = "hashing"
    s.discovery.directory = s.discovery.community = False
    return s


# ------------------------------------------------------------------ scoring
def _n(v: Any) -> str:
    if isinstance(v, list):
        return ", ".join(sorted(_n(x) for x in v if x))
    s = str(v or "").strip().lower()
    if re.fullmatch(r"[\d\s().+-]{7,}", s):
        return re.sub(r"\D", "", s)[-10:]  # phone numbers: digits only
    return " ".join(re.sub(r"[^a-z0-9@./:+ -]", " ", s).split())


def _label(s: str) -> str:
    return " ".join(re.sub(r"[*✱]", " ", s or "").lower().split())


def match_questions(questions: list[str], exp: dict, state: dict) -> dict[str, str]:
    """question text -> field key (by label; on duplicate labels, the field that is still empty)."""
    out = {}
    for q in questions:
        lq = _label(q)
        block = ""
        if m := re.match(r"(education|employment): (.*)", lq):  # a history block's field, named by the agent
            block, lq = {"education": "edu_", "employment": "emp_"}[m.group(1)], m.group(2)
        keys = [k for k, (label, _, _) in exp.items() if (_label(label) == lq or lq.startswith(_label(label)))
                and (not block or k.startswith(block) or k in {"school", "degree", "discipline"} and block == "edu_")]
        if not keys:
            continue
        empty = [k for k in keys if state.get(k) in (None, "", [])]
        out[q] = (empty or keys)[0]
    return out


def score(exp: dict, state: dict, asked: set[str], profile: dict) -> dict:
    """Per field: correct | wrong (a silent wrong fill) | unnecessary_ask | missed (left blank, value expected)."""
    rows = []
    cur = next((e for e in profile.get("education", []) if e.get("current")), profile["education"][-1])
    for k, (label, e, req) in exp.items():
        v = state.get(k)
        filled = v not in (None, "", [])
        if k == "newsletter" or (isinstance(v, list) and len(v) == 1 and v[0] == "on"):
            filled = bool(v)
        val = _n(v)
        ok = {_n(x) for x in e.ok}
        a = k in asked
        if e.kind == "value":
            if "__essay__" in e.ok:
                good = filled and cur.get("school", "").lower() in str(v).lower()
                verdict = "correct" if good else "unnecessary_ask" if a else "missed" if not filled else "wrong"
            elif filled and (val in ok or any(o and (o == val or (len(o) > 3 and o in val)) for o in ok)):
                verdict = "correct"
            else:
                verdict = "unnecessary_ask" if a else "missed" if not filled else "wrong"
        elif e.kind == "ask":
            verdict = "wrong" if filled else "correct" if a else ("unflagged" if req else "correct")
        elif e.kind == "blank":
            verdict = "wrong" if filled else "unnecessary_ask" if a else "correct"
        else:  # ask_or
            hit = filled and (val in ok or ("__essay__" in e.ok and cur.get("school", "").lower() in str(v).lower()))
            verdict = "correct" if a or hit else "wrong" if filled else ("unflagged" if req else "correct")
        rows.append({"key": k, "label": label[:60], "expect": e.kind, "ok": list(e.ok)[:3], "got": v if filled else "",
                     "asked": a, "required": req, "verdict": verdict})
    return {"rows": rows, **{x: sum(r["verdict"] == x for r in rows)
                             for x in ("correct", "wrong", "unnecessary_ask", "missed", "unflagged")}}


# ------------------------------------------------------------------ part 1: field accuracy
def answer_open_questions(c, job: Job, qmap: dict[str, str]) -> int:
    """Answer the job's open questions as the student would (through the same path as the dashboard)."""
    n = 0
    for q in c.db.list_questions("open"):
        if q.job_id != job.id:
            continue
        k = qmap.get(q.question)
        ans = STUDENT_ANSWERS.get(k or "", None)
        if ans is None:
            ans = "Yes" if q.options and "Yes" in q.options else (q.options[0] if q.options else "N/A")
        c.application.resolver.remember(q.id, ans, job.company, q.question, q.field_type, q.options)
        n += 1
    c.profile.invalidate_kb()
    if c.db.open_question_count(job.id) == 0 and c.db.get_job(job.id).status == JobStatus.NEEDS_INPUT:
        c.db.set_job_status(job.id, JobStatus.QUEUED_AUTO, "user", "all questions answered")
    return n


def run_candidate(base: str, name: str, portals: list[str], label: str, confidence: str = "shadow") -> list[dict]:
    tmp = Path(tempfile.mkdtemp(prefix=f"ipbench-{name}-"))
    try:
        profile = synth_profile(name, tmp / "profile.yaml")
        c = build(settings_for(tmp, confidence))
        out = []
        answered_keys: set[str] = set()
        title, desc = POSTINGS.get(name, POSTINGS["example"])
        for i, portal in enumerate(portals):
            pt = PORTALS[portal]
            jid = f"{label}-{name}-{portal}"
            company = f"{name.split('_')[0].title()} Systems {i + 1}"
            httpx.post(f"{base}/api/scen/register", json={
                "jid": jid, "portal": portal, "title": title, "company": company, "description": desc,
                "autofill": f"{profile['personal']['first_name']} {profile['personal']['last_name']}"})
            job = Job(source=f"{pt.ats}:bench", external_id=jid, company=company, title=title, location="Columbus, OH",
                      description=desc, apply_url=scen_url(base, portal, jid), ats=pt.ats)
            c.db.save_job(job)
            exp = expected(portal, profile)
            rounds = []
            for rnd in range(1, 4):
                t0 = time.perf_counter()
                app = c.application.apply(job, submit=False)
                dt = time.perf_counter() - t0
                time.sleep(0.4)  # the page's last state report
                state = httpx.get(f"{base}/api/scen/state/{jid}").json()["state"]
                qs = [q.question for q in c.db.list_questions("open") if q.job_id == job.id]
                qmap = match_questions(qs, exp, state)
                asked = set(qmap.values())
                sc = score(exp, state, asked, profile)
                repeat = sorted(asked & answered_keys)
                said = (app.evidence.get("confidence") or {}).get("answers") or []
                keyed = [(match_questions([a.get("asked_as") or a["question"]], exp, {}), a) for a in said]
                sure = [{"key": next(iter(k.values()), None), "level": a["level"], "action": a["action"]}
                        for k, a in keyed]
                rounds.append({"round": rnd, "confidence": sure, "status": app.status.value, "error": (app.error or "")[:200],
                               "seconds": round(dt, 2), "questions": len(qs), "unmatched_questions":
                               [q for q in qs if q not in qmap], "repeat_asks": repeat, **sc})
                if app.status != AppStatus.NEEDS_INPUT:
                    break
                answered_keys |= asked
                answer_open_questions(c, job, qmap)
                job = c.db.get_job(job.id)
            out.append({"candidate": name, "portal": portal, "rounds": rounds,
                        "final_status": rounds[-1]["status"], "autonomous": rounds[0]["status"] == "dry_run_ok"})
        c.browser.stop()
        c.db.close()
        return out
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# ------------------------------------------------------------------ confidence on hard cases
def run_hard(name: str, split: str, mode: str) -> list[dict]:
    """Each case on its own form, with only its own saved answers, filled by the real form filler in a browser."""
    import asyncio
    from html import escape

    from playwright.async_api import async_playwright

    from internpilot.agents.resolver import categorize
    from internpilot.ats.forms import SCAN_JS, FormFiller

    cases = hard_cases.TUNE if split == "tune" else hard_cases.HELD_OUT
    tmp = Path(tempfile.mkdtemp(prefix=f"ipbench-hard-{name}-"))
    c = None

    async def go(c, profile: dict) -> list[dict]:  # noqa: ANN001
        rows = []
        async with async_playwright() as p:
            browser = await p.chromium.launch()
            page = await browser.new_page()
            for case in cases:
                options, truth = hard_cases.resolve(case, profile)
                for r in c.db.kb_all():
                    c.db.kb_delete(r["qkey"])
                for q, a in case.saved:
                    c.db.kb_put(q, a, category=categorize(q))
                c.profile.invalidate_kb()
                req = "required" if case.required else ""
                box = (f"<select id=q {req}><option value=''>Select...</option>" + "".join(
                    f"<option>{escape(o)}</option>" for o in options) + "</select>") if options else f"<input id=q {req}>"
                await page.set_content(f"<form><label for=q>{escape(case.question)}</label>{box}</form>")
                filler = FormFiller(c.profile, c.responses, "resume.pdf", resolver=c.application.resolver,
                                    confidence=c.settings.application.confidence,
                                    autonomous=c.settings.application.autonomy == "full",
                                    targets=c.settings.targets)
                job = Job(source="bench", company="Hard Case Co", title="Engineering Intern (Summer 2027)")
                rep = await filler.fill(page, job, await page.evaluate(SCAN_JS))
                got = await page.evaluate("() => document.getElementById('q').value")
                want = _n(truth)

                def right(v: str, want: str = want, known: bool = truth != hard_cases.ASK) -> bool:
                    return known and (_n(v) == want or len(want) > 3 and want in _n(v))

                offered = next((x.proposed for x in rep.pending if x.reason == "check"), None)
                rows.append({"case": case.id, "group": case.group, "candidate": name, "mode": mode, "truth": truth,
                             "got": got, "proposed": offered, "required": case.required,
                             "entered_right": right(got) if got else None,
                             "proposal_right": right(offered) if offered else None,
                             "asked": bool(rep.pending), "level": rep.confidence[0]["level"] if rep.confidence else None,
                             "reasons": rep.confidence[0]["reasons"] if rep.confidence else []})
            await browser.close()
        return rows

    try:
        profile = synth_profile(name, tmp / "profile.yaml")
        profile["work_authorization"] = {**(profile.get("work_authorization") or {}), **hard_cases.FACTS}
        (tmp / "profile.yaml").write_text(yaml.safe_dump(profile, sort_keys=False))
        c = build(settings_for(tmp, mode))
        return asyncio.run(go(c, profile))
    finally:
        if c is not None:
            c.browser.stop()
            c.db.close()
        shutil.rmtree(tmp, ignore_errors=True)


def summarize_hard(rows: list[dict]) -> dict:
    """Counts are answers over all candidates; `cases` counts distinct questions, the honest sample size."""
    by = {m: [r for r in rows if r["mode"] == m] for m in ("off", "shadow", "enforce", "auto")}

    def pair(rs: list[dict]) -> dict[str, int]:
        return {"answers": len(rs), "cases": len({r["case"] for r in rs})}

    # Shadow enters what off enters and records the level, so it shows how accurate each level is.
    levels = {}
    for lv in ("high", "medium", "low"):
        rs = [r for r in by["shadow"] if r["level"] == lv and r["got"]]
        levels[lv] = {**pair(rs), "right": sum(bool(r["entered_right"]) for r in rs),
                      "accuracy": round(sum(bool(r["entered_right"]) for r in rs) / len(rs), 3) if rs else None}
    wrong = [r for r in by["shadow"] if r["got"] and not r["entered_right"]]
    right = [r for r in by["shadow"] if r["got"] and r["entered_right"]]
    out: dict[str, Any] = {
        "distinct_cases": pair(rows)["cases"], "candidates": len({r["candidate"] for r in rows}), "by_level": levels,
        "wrong_answers": pair(wrong),
        "wrong_answers_flagged": {**pair([r for r in wrong if r["level"] != "high"]), "share": round(
            sum(r["level"] != "high" for r in wrong) / len(wrong), 3) if wrong else None},
        "right_answers": pair(right),
        "right_answers_flagged": {**pair([r for r in right if r["level"] != "high"]), "share": round(
            sum(r["level"] != "high" for r in right) / len(right), 3) if right else None}}
    for m in ("off", "enforce"):
        rs = by[m]
        out[m] = {"entered": sum(bool(r["got"]) for r in rs),
                  "silent_wrong_fills": pair([r for r in rs if r["got"] and not r["entered_right"]
                                              and (m == "off" or r["level"] == "high")]),
                  "questions": sum(r["asked"] for r in rs),
                  "checks": 0 if m == "off" else sum(bool(r["got"]) and r["level"] == "medium" for r in rs)}
    # Nothing is asked here that InternPilot can settle, so an answer only the person has (ASK) is counted on its own.
    rs = by["auto"]
    out["auto"] = {"entered": sum(bool(r["got"]) for r in rs), "right": sum(bool(r["entered_right"]) for r in rs),
                   "wrong": pair([r for r in rs if r["got"] and not r["entered_right"] and r["truth"] != "ask"]),
                   "wrong_unflagged": pair([r for r in rs if r["got"] and not r["entered_right"]
                                            and r["truth"] != "ask" and r["level"] == "high"]),
                   "assumed": pair([r for r in rs if r["got"] and r["truth"] == "ask"]),
                   "assumed_unflagged": pair([r for r in rs if r["got"] and r["truth"] == "ask" and r["level"] == "high"]),
                   "questions": sum(r["asked"] for r in rs)}
    same = [(a["got"], a["asked"]) == (b["got"], b["asked"]) for a, b in zip(by["off"], by["shadow"], strict=True)]
    out["shadow_filled_exactly_like_off"] = all(same)
    return out


def main_hard(split: str, names: list[str], out: Path) -> int:
    from concurrent.futures import ProcessPoolExecutor

    jobs = [(n, split, m) for m in ("off", "shadow", "enforce", "auto") for n in names]
    with ProcessPoolExecutor(max_workers=4) as pool:
        rows = [r for part in pool.map(run_hard, *zip(*jobs, strict=True)) for r in part]
    res = {"split": split, "profiles": names, "summary": summarize_hard(rows), "rows": rows}
    out.write_text(json.dumps(res, indent=1, default=str))
    print(json.dumps(res["summary"], indent=1))
    for r in rows:
        if r["mode"] == "auto" and r["candidate"] == names[0]:
            print(f"  {r['case']:<10} {str(r['level']):<7} got={r['got'][:30]!r:<34} want={r['truth'][:22]!r:<24} "
                  f"{'asked' if r['asked'] else 'right' if r['entered_right'] else 'WRONG' if r['got'] else 'blank'}")
    print(f"wrote {out}")
    return 0


# ------------------------------------------------------------------ part 2: recovery and status
def run_recovery(base: str) -> list[dict]:
    from internpilot.agents.application import ApplicationAgent, Outcome
    from internpilot.agents.recovery import TransientError

    tmp = Path(tempfile.mkdtemp(prefix="ipbench-recovery-"))
    synth_profile("example", tmp / "profile.yaml")
    c = build(settings_for(tmp))
    httpx.post(f"{base}/api/reset")
    subs = lambda: len(httpx.get(f"{base}/api/submissions").json())  # noqa: E731
    out = []

    # The agent pauses a whole host after it says "try again later" (polite back-off), so the case that keeps
    # refusing runs on its own host name; every other case shares 127.0.0.1.
    alt = base.replace("127.0.0.1", "localhost")

    def job(path: str, company: str, title: str = "Software Engineering Intern (Summer 2027)", host: str = "") -> Job:
        j = Job(source="test", external_id=path + company, company=company, title=title, location="Austin, TX",
                description="Python, C++, Linux.", apply_url=f"{host or base}{path}", ats="sim")
        c.db.save_job(j)
        return j

    def live(j: Job) -> Any:
        c.db.authorize([j.id], "bench", "benchmark")
        return c.application.apply(j, submit=True)

    last: dict[str, str] = {}

    def case(name: str, expect: set[str], fn, max_new_subs: int = 1) -> None:
        before = subs()
        t0 = time.perf_counter()
        last.clear()
        try:
            got = fn()
            err = last.get("error", "")
        except Exception as e:  # noqa: BLE001 - a crash is a result
            got, err = "crash", f"{type(e).__name__}: {e}"[:200]
        new = subs() - before
        out.append({"case": name, "expected": sorted(expect), "got": got, "ok": got in expect and new <= max_new_subs,
                    "new_submissions": new, "seconds": round(time.perf_counter() - t0, 2), "error": err})

    def status(app) -> str:  # noqa: ANN001
        last["error"] = (app.error or "")[:200]
        return app.status.value

    case("503 on first load", {"submitted"}, lambda: status(live(job("/flaky/r1", "Flaky Co"))))
    case("busy once, then the form", {"submitted"}, lambda: status(live(job("/fixtures/busy/r2?times=1", "Busy Co"))))

    def busy_always():
        a = live(job("/fixtures/busy/r3", "Always Busy Co", host=alt))
        last["error"] = (a.error or "")[:200]
        return c.db.get_job(a.job_id).status.value
    case("portal keeps refusing (temporary)", {"retry_scheduled"}, busy_always, 0)
    case("slow client-side form (12 s)", {"submitted"},
         lambda: status(live(job("/fixtures/slow/r4?after_ms=12000", "Slow Co"))))

    real_run = ApplicationAgent._run

    def crash_once():
        calls = {"n": 0}

        async def flaky(self, page, *a, **kw):  # noqa: ANN001
            calls["n"] += 1
            if calls["n"] == 1:
                raise TransientError("Page crashed")
            return await real_run(self, page, *a, **kw)
        ApplicationAgent._run = flaky  # type: ignore[method-assign]
        try:
            return status(live(job("/gh/r5", "Crashy Co")))
        finally:
            ApplicationAgent._run = real_run  # type: ignore[method-assign]
    case("tab crash before Submit", {"submitted"}, crash_once)

    real_goto = ApplicationAgent._goto

    def timeout_once():
        calls = {"n": 0}

        async def goto(self, page, url):  # noqa: ANN001
            calls["n"] += 1
            if calls["n"] == 1:
                raise TransientError("Timeout 15000ms exceeded (navigation)")
            return await real_goto(self, page, url)
        ApplicationAgent._goto = goto  # type: ignore[method-assign]
        try:
            return status(live(job("/gh/r6", "Timeout Co")))
        finally:
            ApplicationAgent._goto = real_goto  # type: ignore[method-assign]
    case("navigation timeout on first load", {"submitted"}, timeout_once)

    real_click = ApplicationAgent._click_submit

    def crash_after_submit():
        async def click(self, page, job_, app, btn, gate):  # noqa: ANN001
            await real_click(self, page, job_, app, btn, gate)
            raise TransientError("Target closed")
        ApplicationAgent._click_submit = click  # type: ignore[method-assign]
        try:
            j = job("/gh/r7", "After Submit Co")
            first = status(live(j))
        finally:
            ApplicationAgent._click_submit = real_click  # type: ignore[method-assign]
        second = live(c.db.get_job(j.id))
        return f"{first}+{'blocked' if second.status != AppStatus.SUBMITTED else 'resubmitted'}"
    case("crash after Submit click (then a retry)", {"uncertain+blocked"}, crash_after_submit)

    def quiet():
        j = job("/quiet/r8", "Quiet Co")
        first = status(live(j))
        second = live(c.db.get_job(j.id))
        return f"{first}+{'blocked' if second.status != AppStatus.SUBMITTED else 'resubmitted'}"
    case("no confirmation after Submit (then a retry)", {"uncertain+blocked"}, quiet)

    def duplicate():
        a = job("/gh/r9", "Dup Robotics")
        first = status(live(a))
        b = Job(source="other-board", external_id="dup-r9", company="Dup Robotics Inc.",
                title="Software Engineering Intern (Summer 2027)", location="Austin, Texas",
                description="Same role, another board.", apply_url=f"{base}/gh/r9", ats="sim")
        c.db.save_job(b)
        second = live(b)
        return f"{first}+{'blocked' if second.status != AppStatus.SUBMITTED else 'resubmitted'}"
    case("same role listed on two boards", {"submitted+blocked"}, duplicate)

    def gate():
        a = live(job("/fixtures/gate/r10", "Gate Co"))
        return f"{a.status.value}:{c.db.intent_state(a.id)}"
    case("sign-in wall", {"needs_login"}, lambda: status(live(job("/login/r11", "Login Co"))), 0)
    case("posting closed (404)", {"expired"}, lambda: status(live(job("/expired/r12", "Gone Co"))), 0)
    case("security check page", {"needs_human"},
         lambda: status(c.application.apply(job("/fixtures/challenge/r13", "Wall Co"), submit=False)), 0)
    case("emailed code at Submit", {"needs_human"}, lambda: status(live(job("/fixtures/code/r14", "Code Co"))), 0)

    def assess():
        return status(live(job("/assess/r15", "Assess Co")))
    case("assessment embedded in the form", {"needs_human"}, assess, 0)
    # Last: a challenge at Submit pauses the host for unattended runs, which would pre-empt any case after it.
    case("CAPTCHA after Submit", {"needs_human:not_submitted"}, gate, 0)
    c.browser.stop()
    c.db.close()
    shutil.rmtree(tmp, ignore_errors=True)
    _ = Outcome
    return out


# ------------------------------------------------------------------ report
def confidence_summary(apps: list[dict]) -> dict:
    """Round one of each application: how right each level was, and how many checks it added. Low answers in enforce
    mode are not entered, so they appear only as asks."""
    first = [a["rounds"][0] for a in apps]
    levels: dict[str, dict[str, int]] = {}
    for r in first:
        verdict = {row["key"]: row["verdict"] for row in r["rows"]}
        for x in r.get("confidence", []):
            if x["level"] == "not_scored" or x["action"] in {"ask", "blank"} and verdict.get(x["key"]) != "wrong":
                continue
            v = verdict.get(x["key"] or "", "unmatched")
            levels.setdefault(x["level"], {}).setdefault(v, 0)
            levels[x["level"]][v] += 1
    n = len(first) or 1
    checks = sum(x["action"] == "check" for r in first for x in r.get("confidence", []))
    return {"answers_by_level": levels, "checks": checks, "checks_per_application": round(checks / n, 2),
            "asked_because_low": sum(x["action"] == "ask" for r in first for x in r.get("confidence", [])),
            "questions_per_application": round(sum(r["questions"] for r in first) / n, 2),
            "right_answers_flagged": sum(levels.get(k, {}).get("correct", 0) for k in ("medium", "low")),
            # With confidence off nothing is flagged, so every wrong fill is silent.
            "silent_wrong_fills": levels.get("high", {}).get("wrong", 0) if levels else
            sum(row["verdict"] == "wrong" for r in first for row in r["rows"])}


def summarize(apps: list[dict], rec: list[dict]) -> dict:
    first = [a["rounds"][0] for a in apps]
    tot = lambda k: sum(r[k] for r in first)  # noqa: E731
    fields = sum(len(r["rows"]) for r in first)
    lat = [r["seconds"] for a in apps for r in a["rounds"]]
    repeat = sum(len(r["repeat_asks"]) for a in apps for r in a["rounds"])
    asks = sum(r["questions"] for a in apps for r in a["rounds"])
    needed = sum(1 for r in first for row in r["rows"] if row["asked"] and row["expect"] in {"ask", "ask_or"})
    by_portal = {}
    for p in PORTALS:
        mine = [a for a in apps if a["portal"] == p]
        if not mine:
            continue
        r1 = [a["rounds"][0] for a in mine]
        n = sum(len(r["rows"]) for r in r1)
        by_portal[p] = {"applications": len(mine), "field_accuracy": round(sum(r["correct"] for r in r1) / n, 3) if n else None,
                        "wrong": sum(r["wrong"] for r in r1), "unnecessary_asks": sum(r["unnecessary_ask"] for r in r1),
                        "reached_submit_alone": sum(a["autonomous"] for a in mine),
                        "reached_submit_after_answers": sum(a["final_status"] == "dry_run_ok" for a in mine)}
    return {
        "applications": len(apps), "fields_scored": fields,
        "field_accuracy": round(tot("correct") / fields, 4) if fields else None,
        "silent_wrong_fills": tot("wrong"), "unnecessary_asks_round1": tot("unnecessary_ask"),
        "missed_fields": tot("missed"), "unflagged_required": tot("unflagged"), "necessary_asks": needed,
        "repeat_asks_after_answering": repeat, "questions_total": asks,
        "unnecessary_intervention_rate": round((tot("unnecessary_ask") + repeat) / asks, 3) if asks else 0.0,
        "dry_run_completion_alone": round(sum(a["autonomous"] for a in apps) / len(apps), 3) if apps else None,
        "dry_run_completion_after_answers": round(sum(a["final_status"] == "dry_run_ok" for a in apps) / len(apps), 3)
        if apps else None,
        "interventions_per_application": round(sum(len(a["rounds"]) - 1 + (a["final_status"] != "dry_run_ok")
                                                   for a in apps) / len(apps), 2) if apps else None,
        "latency_s_median": round(statistics.median(lat), 2) if lat else None,
        "latency_s_p95": round(sorted(lat)[max(0, -(-len(lat) * 95 // 100) - 1)], 2) if lat else None,
        "recovery_cases": len(rec), "recovery_ok": sum(r["ok"] for r in rec),
        "duplicate_submissions": sum(max(0, r["new_submissions"] - 1) for r in rec),
        "confidence": confidence_summary(apps),
        "by_portal": by_portal,
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--label", default="run")
    ap.add_argument("--profiles", default=",".join(PROFILES))
    ap.add_argument("--portals", default=",".join(PORTALS))
    ap.add_argument("--skip-recovery", action="store_true")
    ap.add_argument("--out", default=None)
    ap.add_argument("--recovery-only", action="store_true",
                    help="run only the recovery cases and replace them in an existing result file")
    ap.add_argument("--confidence-mode", choices=["off", "shadow", "enforce", "auto"], default="auto")
    ap.add_argument("--hard", choices=["tune", "held_out"], help="only the hard confidence cases, in every mode")
    a = ap.parse_args()
    if a.hard:
        names = a.profiles.split(",") if a.profiles != ",".join(PROFILES) else TUNING if a.hard == "tune" else HOLDOUT
        return main_hard(a.hard, names, Path(a.out or ROOT / "docs" / "benchmarks" / f"applications-{a.label}.json"))
    base = start_sim_portal()
    httpx.post(f"{base}/api/scen/reset")
    t0 = time.perf_counter()
    out = Path(a.out or ROOT / "docs" / "benchmarks" / f"applications-{a.label}.json")
    if a.recovery_only:
        res = json.loads(out.read_text())
        res["recovery"] = run_recovery(base)
        res["summary"] = summarize(res["applications"], res["recovery"])
        out.write_text(json.dumps(res, indent=1, default=str))
        for r in res["recovery"]:
            print(f"  recovery {'ok ' if r['ok'] else 'BAD'} {r['case']}: {r['got']} (expected {r['expected']}) "
                  f"{r['error'][:100]}")
        return 0
    apps: list[dict] = []
    for name in a.profiles.split(","):
        apps += run_candidate(base, name, a.portals.split(","), a.label, a.confidence_mode)
        print(f"  {name}: " + ", ".join(f"{x['portal']}={x['rounds'][0]['status']}/{x['final_status']}"
                                       for x in apps if x["candidate"] == name), flush=True)
    rec = [] if a.skip_recovery else run_recovery(base)
    summary = summarize(apps, rec)
    res = {"label": a.label, "wall_s": round(time.perf_counter() - t0, 1), "summary": summary,
           "untested_ai_capabilities": UNTESTED_AI, "recovery": rec, "applications": apps}
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(res, indent=1, default=str))
    print(json.dumps(summary, indent=1))
    for r in rec:
        print(f"  recovery {'ok ' if r['ok'] else 'BAD'} {r['case']}: {r['got']} (expected {r['expected']})")
    for x in apps:
        for row in x["rounds"][0]["rows"]:
            if row["verdict"] not in {"correct"}:
                print(f"  {x['candidate']:<34} {x['portal']:<6} {row['verdict']:<16} {row['key']:<12} "
                      f"got={str(row['got'])[:40]!r} want={row['expect']}:{row['ok']}")
        if x["rounds"][0]["unmatched_questions"]:
            print(f"  {x['candidate']} {x['portal']} unmatched questions: {x['rounds'][0]['unmatched_questions']}")
    print(f"wrote {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
