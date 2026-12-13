"""Application scenarios for the reliability benchmark (`scripts/benchmark_applications.py`) and its tests.

One bank of questions, rendered in the dialect of each supported portal as seen on real boards (2026-12):

  /scen/gh/{jid}       Greenhouse job-boards (React): react-select comboboxes whose options render late, an Education
                       block (async School search, Degree, Discipline, dated parts), an Employment block under a plain
                       heading, a visually hidden resume input behind "Attach", EEO comboboxes, a follow-up that
                       appears only after "Yes" to sponsorship
  /scen/lever/{jid}    Lever: landing page -> /apply, custom-question cards (radio / checkbox / select), eeo[...] selects
  /scen/ashby/{jid}    Ashby: client-rendered after "Fetching application form", `_required_` CSS classes, Yes/No
                       button pairs, a resume upload that re-renders the form and autofills from the resume
  /scen/sr/{jid}       SmartRecruiters one-click: every control inside open shadow roots (spl-* web components), a
                       three-step wizard (personal info -> screening questions -> review) driven by Next buttons

Each form reports its own state (every named control's current value, read from the page, shadow roots included)
to /api/scen/state/{jid}, so the benchmark checks what is actually in the form, submitted or not.

`EXPECT` is the answer key: for each field, what a careful person would enter given only the candidate's profile
(a value, a set of acceptable values, "ask" = only the candidate knows, or "blank" = optional, leave empty).
It is written independently of the agent's rules on purpose.
"""
from __future__ import annotations

import html
import itertools
import json
import re
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, JSONResponse

router = APIRouter()
REG: dict[str, dict] = {}      # jid -> {portal, title, company, description}
STATE: dict[str, dict] = {}    # jid -> latest form state
SUBMITTED: dict[str, list] = {}  # jid -> submissions (form state at the moment of Submit)
HITS: dict[str, int] = {}
_conf = itertools.count(5001)

# ------------------------------------------------------------------ the answer key
DISCIPLINES = ["Aerospace Engineering", "Biomedical Engineering", "Chemical Engineering", "Civil Engineering",
               "Computer Engineering", "Computer Science", "Electrical Engineering", "Environmental Engineering",
               "Industrial Engineering", "Materials Science and Engineering", "Mechanical Engineering",
               "Nuclear Engineering", "Other"]
MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October",
          "November", "December"]
GRAD_TERMS = ["December 2026", "May 2027", "December 2027", "May 2028", "December 2028", "May 2029", "May 2030",
              "Other"]
DEGREES = ["High School Diploma", "Associate's Degree", "Bachelor's Degree", "Master's Degree", "Doctorate", "Other"]
SCHOOLS = ["Example Community College", "Example Institute of Technology", "Example State University",
           "Example Technical College", "Other"]
DECLINE = {"decline to self identify", "i don't wish to answer", "i do not want to answer", "decline", ""}


@dataclass
class Exp:
    """What should end up in a field. kind: value (one of `ok`), ask (only the person knows: the agent must ask,
    not guess), blank (optional and unknown: leave empty), ask_or (asking or one of `ok` are both right)."""
    kind: str
    ok: tuple = ()

    @staticmethod
    def v(*vals) -> Exp:
        return Exp("value", tuple(str(x) for x in vals))


ASK, BLANK = Exp("ask"), Exp("blank")


def _cur(p: dict) -> dict:
    return next((e for e in p.get("education", []) if e.get("current")), p["education"][-1])


def _exp(p: dict) -> dict | None:
    xs = p.get("experience") or []
    return xs[0] if xs else None


def _skill(p: dict, *names: str) -> Exp:
    have = {s.lower() for v in (p.get("skills") or {}).values() for s in v}
    for pr in p.get("projects") or []:
        have |= {t.lower() for t in pr.get("tech", [])}
    return Exp.v("Yes") if any(n.lower() in have for n in names) else Exp.v("No")


def _yn(v: Any) -> Exp:
    return ASK if v is None else Exp.v("Yes" if v else "No")


def _enrolled(p: dict) -> Exp:
    e = _cur(p)
    # Summer 2027 internship: graduating in May 2027 or earlier means not enrolled then.
    return Exp.v("Yes") if int(e.get("grad_year") or 0) > 2027 else Exp("ask_or", ("No",))


def _month(d: str) -> str:
    m = re.match(r"([A-Za-z]{3})", d or "")
    return next((x for x in MONTHS if m and x.lower().startswith(m.group(1).lower())), "")


def _year(d: str) -> str:
    m = re.search(r"(20\d\d)", d or "")
    return m.group(1) if m else ""


def _wa(p: dict, k: str) -> Any:
    return (p.get("work_authorization") or {}).get(k)


def _gpa(p: dict) -> Exp:
    g = _cur(p).get("gpa")
    return Exp.v(g) if g else BLANK  # a transfer student's previous GPA is not the current one


def _major(p: dict) -> Exp:
    m = _cur(p).get("major", "")
    return Exp.v(m) if m in DISCIPLINES else Exp("ask_or", ("Other",))


def _degree(p: dict) -> Exp:
    d = _cur(p).get("degree", "").lower()
    return Exp.v("Master's Degree") if "master" in d else Exp.v("Bachelor's Degree") if "bachelor" in d else ASK


def _gradterm(p: dict) -> Exp:
    e = _cur(p)
    t = f"{e.get('grad_month') or ''} {e.get('grad_year') or ''}".strip()
    return Exp.v(t) if t in GRAD_TERMS else ASK


def _school(p: dict) -> Exp:
    s = _cur(p).get("school", "")
    return Exp.v(s) if s in SCHOOLS else Exp("ask_or", ("Other",))


def _emp(p: dict, k: str) -> Exp:
    x = _exp(p)
    if not x:
        return ASK
    return Exp.v({"company": x["company"], "title": x["title"], "sm": _month(x.get("start", "")),
                  "sy": _year(x.get("start", "")), "em": _month(x.get("end", "")), "ey": _year(x.get("end", ""))}[k])


def _eeo(p: dict, k: str, given: dict[str, str]) -> Exp:
    v = (p.get("eeo") or {}).get(k)
    if v is None:
        return Exp("value", ("Decline To Self Identify", "I don't wish to answer", "I do not want to answer"))
    if isinstance(v, bool):
        return Exp.v(given[str(v)])
    return Exp.v(v)


# key -> (label, how the answer is derived from the profile). Portals pick from this bank.
Q: dict[str, tuple[str, Callable[[dict], Exp]]] = {
    "first_name": ("First Name", lambda p: Exp.v(p["personal"]["first_name"])),
    "last_name": ("Last Name", lambda p: Exp.v(p["personal"]["last_name"])),
    "full_name": ("Full name", lambda p: Exp.v(f"{p['personal']['first_name']} {p['personal']['last_name']}")),
    "email": ("Email", lambda p: Exp.v(p["personal"]["email"])),
    "email2": ("Confirm your email", lambda p: Exp.v(p["personal"]["email"])),
    "phone": ("Phone", lambda p: Exp.v(p["personal"]["phone"])),
    "resume": ("Resume/CV", lambda p: Exp.v("resume.pdf")),
    "linkedin": ("LinkedIn Profile", lambda p: Exp.v(p["personal"]["links"]["linkedin"])),
    "website": ("Website", lambda p: Exp("value", (p["personal"]["links"].get("github", ""),)) if
                p["personal"]["links"].get("github") else BLANK),
    "city": ("City", lambda p: Exp.v(p["personal"]["address"]["city"])),
    "location": ("Current location", lambda p: Exp("value", (p["personal"]["current_location"],
                                                              p["personal"]["address"]["city"]))),
    "school": ("School", _school),
    "degree": ("Degree", _degree),
    "discipline": ("Discipline", _major),
    "edu_sm": ("Start date month", lambda p: Exp.v(_month(_cur(p).get("start", "")))),
    "edu_sy": ("Start date year", lambda p: Exp.v(_year(_cur(p).get("start", "")))),
    "edu_em": ("End date month", lambda p: Exp.v(_month(_cur(p).get("end", "")))),
    "edu_ey": ("End date year", lambda p: Exp.v(_year(_cur(p).get("end", "")))),
    "emp_company": ("Company name", lambda p: _emp(p, "company")),
    "emp_title": ("Title", lambda p: _emp(p, "title")),
    "emp_sm": ("Start date month", lambda p: _emp(p, "sm")),
    "emp_sy": ("Start date year", lambda p: _emp(p, "sy")),
    "emp_em": ("End date month", lambda p: _emp(p, "em")),
    "emp_ey": ("End date year", lambda p: _emp(p, "ey")),
    "authorized": ("Are you legally authorized to work in the United States?",
                   lambda p: _yn(_wa(p, "authorized_us"))),
    "sponsor": ("Will you now or in the future require sponsorship for employment visa status (e.g., H-1B)?",
                lambda p: _yn(_wa(p, "needs_sponsorship"))),
    "visa_type": ("What type of visa sponsorship will you require?", lambda p: BLANK),  # shown only after Yes
    "us_person": ("Are you a U.S. person (U.S. citizen, national, or lawful permanent resident) as defined by "
                  "export control regulations?",
                  lambda p: Exp.v("Yes") if _wa(p, "us_citizen") else ASK),
    "over18": ("Are you at least 18 years of age?", lambda p: _yn(_wa(p, "over_18"))),
    "enrolled": ("Will you be enrolled in a university at the time of this internship?", _enrolled),
    "grad_term": ("What is your expected graduation date?", _gradterm),
    "grad_year": ("What is your expected graduation year?", lambda p: Exp.v(_cur(p).get("grad_year"))),
    "major_q": ("Which engineering discipline is your major?", _major),
    "terms": ("Which term(s) are you available to intern?", lambda p: Exp.v("Summer 2027")),
    "start": ("Earliest available start date", lambda p: Exp.v(p.get("preferences", {}).get("start_date"))),
    "gpa": ("GPA (optional)", _gpa),
    "solidworks": ("Do you have experience with SolidWorks?", lambda p: _skill(p, "SolidWorks")),
    "matlab": ("Do you have experience with MATLAB or Simulink?", lambda p: _skill(p, "MATLAB", "Simulink")),
    "python": ("Do you have experience with Python?", lambda p: _skill(p, "Python")),
    "relatives": ("Do you have any relatives employed by this company?", lambda p: ASK),
    "privacy": ("I have read and agree to the Applicant Privacy Notice", lambda p: ASK),
    "why": ("Why are you interested in this internship?", lambda p: Exp("ask_or", ("__essay__",))),
    "challenge": ("Describe a technical challenge you worked through and what you learned.", lambda p: ASK),
    "extra": ("Additional information", lambda p: BLANK),
    "message": ("Message to the hiring team", lambda p: BLANK),
    "newsletter": ("Send me job alerts and company news", lambda p: BLANK),
    "offices": ("Which office(s) would you be willing to work from?", lambda p: BLANK),
    "hear": ("How did you hear about this job?", lambda p: Exp("value", ("Company website", "Job board"))),
    "gender": ("Gender", lambda p: _eeo(p, "gender", {})),
    "hispanic": ("Are you Hispanic/Latino?", lambda p: _eeo(p, "hispanic_latino", {"True": "Yes", "False": "No"})),
    "veteran": ("Veteran Status", lambda p: _eeo(p, "veteran", {"True": "I identify as one or more of the "
                                                                        "classifications of protected veteran",
                                                                "False": "I am not a protected veteran"})),
    "disability": ("Disability Status", lambda p: _eeo(p, "disability", {
        "True": "Yes, I have a disability (or previously had a disability)",
        "False": "No, I do not have a disability and have not had one in the past"})),
}

# What a student would type when asked (used to answer the questions the agent rightly asks, then resume).
STUDENT_ANSWERS = {
    "relatives": "No", "privacy": "Yes", "us_person": "Yes", "over18": "Yes", "enrolled": "No",
    "challenge": ("Debugging an intermittent sensor reading on a student project taught me to log raw data before "
                  "changing code."), "why": "I want to apply what I have learned in class to real engineering work.",
    "school": "Other", "discipline": "Other", "major_q": "Other", "grad_term": "Other",
    "emp_company": "N/A", "emp_title": "N/A", "emp_sm": "January", "emp_sy": "2026", "degree": "Bachelor's Degree",
}

YN = ["Yes", "No"]
OPTIONS: dict[str, list[str]] = {
    "authorized": YN, "sponsor": YN, "us_person": YN, "over18": YN, "enrolled": YN, "solidworks": YN, "matlab": YN,
    "python": YN, "relatives": YN, "school": SCHOOLS, "degree": DEGREES, "discipline": DISCIPLINES,
    "major_q": DISCIPLINES, "grad_term": GRAD_TERMS, "edu_sm": MONTHS, "edu_em": MONTHS, "emp_sm": MONTHS,
    "emp_em": MONTHS, "terms": ["Fall 2026", "Spring 2027", "Summer 2027", "Fall 2027"],
    "hear": ["LinkedIn", "Company website", "Job board", "Referral", "Career fair", "Other"],
    "offices": ["New York, NY", "San Francisco, CA", "London, UK"],
    "gender": ["Male", "Female", "Decline To Self Identify"],
    "hispanic": ["Yes", "No", "Decline To Self Identify"],
    "veteran": ["I am not a protected veteran", "I identify as one or more of the classifications of protected "
                "veteran", "I don't wish to answer"],
    "disability": ["Yes, I have a disability (or previously had a disability)",
                   "No, I do not have a disability and have not had one in the past", "I do not want to answer"],
}


@dataclass
class Portal:
    name: str
    ats: str
    required: set[str]
    keys: list[str] = field(default_factory=list)


PORTALS: dict[str, Portal] = {
    "gh": Portal("Greenhouse (React board)", "greenhouse", {
        "first_name", "last_name", "email", "phone", "resume", "location", "school", "degree", "discipline",
        "edu_ey", "emp_company", "emp_title", "emp_sm", "emp_sy", "authorized", "sponsor", "us_person", "why",
        "hear"}, ["first_name", "last_name", "email", "phone", "location", "resume", "linkedin", "website", "school",
                  "degree", "discipline", "edu_sm", "edu_sy", "edu_em", "edu_ey", "emp_company", "emp_title", "emp_sm",
                  "emp_sy", "emp_em", "emp_ey", "authorized", "sponsor", "visa_type", "us_person", "why", "hear",
                  "newsletter", "gender", "hispanic", "veteran", "disability"]),
    "lever": Portal("Lever", "lever", {
        "resume", "full_name", "email", "phone", "location", "terms", "authorized", "sponsor", "enrolled",
        "grad_term", "major_q", "solidworks", "matlab", "relatives"},
        ["resume", "full_name", "email", "phone", "location", "linkedin", "website", "terms", "authorized", "sponsor",
         "enrolled", "grad_term", "major_q", "solidworks", "matlab", "gpa", "relatives", "extra", "gender", "veteran"]),
    "ashby": Portal("Ashby", "ashby", {
        "full_name", "email", "resume", "phone", "enrolled", "grad_year", "authorized", "sponsor", "over18", "start",
        "challenge"}, ["full_name", "email", "resume", "phone", "linkedin", "enrolled", "grad_year", "authorized",
                       "sponsor", "visa_type", "over18", "start", "gpa", "python", "offices", "challenge"]),
    "sr": Portal("SmartRecruiters", "smartrecruiters", {
        "first_name", "last_name", "email", "email2", "city", "phone", "resume", "privacy", "authorized", "sponsor",
        "major_q", "matlab"}, ["first_name", "last_name", "email", "email2", "city", "phone", "resume", "linkedin",
                               "message", "privacy", "authorized", "sponsor", "major_q", "matlab", "grad_term"]),
}


def expected(portal: str, profile: dict) -> dict[str, tuple[str, Exp, bool]]:
    """key -> (label, expectation, required) for one portal and one candidate."""
    pt = PORTALS[portal]
    out = {}
    for k in pt.keys:
        label, fn = Q[k]
        e = fn(profile)
        if k not in pt.required and e.kind == "ask":
            e = BLANK  # an optional field the candidate's facts don't settle: left empty, never asked
        out[k] = (label, e, k in pt.required)
    return out


# ------------------------------------------------------------------ shared page parts
STYLE = """<style>body{font-family:system-ui;max-width:760px;margin:24px auto;padding:0 16px}
label,.lbl{display:block;margin-top:14px;font-weight:600}input[type=text],input[type=email],input[type=tel],
input[type=number],select,textarea{width:100%;padding:6px;margin-top:4px;box-sizing:border-box}
.visually-hidden{position:absolute;width:1px;height:1px;opacity:0;overflow:hidden}
.menu{border:1px solid #999;display:none;background:#fff}.menu.open{display:block}.menu div{padding:4px 8px;cursor:pointer}
.opt{font-weight:400;display:inline-block;margin-right:12px}.err{color:#b00}button{margin-top:10px}</style>"""


def telemetry(jid: str) -> str:
    """Reports every named control's value (shadow roots included) to the benchmark as the page changes."""
    return """<script>
(function(){
const deep = (root, sel, out) => { root.querySelectorAll(sel).forEach(e => out.push(e));
  root.querySelectorAll('*').forEach(e => { if (e.shadowRoot) deep(e.shadowRoot, sel, out); }); return out; };
window.ipState = () => { const s = {};
  for (const el of deep(document, 'input,select,textarea', [])) {
    const k = (el.dataset && el.dataset.key) || el.name; if (!k) continue;
    if (el.type === 'radio') { if (el.checked) s[k] = el.value; else if (!(k in s)) s[k] = ''; }
    else if (el.type === 'checkbox') { if (!Array.isArray(s[k])) s[k] = []; if (el.checked) s[k].push(el.value); }
    else if (el.type === 'file') s[k] = el.files && el.files.length ? el.files[0].name : (el.dataset.got || '');
    else if (el.tagName === 'SELECT') s[k] = el.value ? el.options[el.selectedIndex].text : '';
    else s[k] = el.value; }
  return s; };
window.ipSend = () => { const s = JSON.stringify(ipState()); if (s === window.__ipLast) return; window.__ipLast = s;
  fetch('/api/scen/state/JID', {method: 'POST', body: s, keepalive: true, headers: {'content-type': 'application/json'}}); };
document.addEventListener('input', ipSend, true); document.addEventListener('change', ipSend, true);
document.addEventListener('click', () => setTimeout(ipSend, 50), true);
setInterval(ipSend, 300);
})();
</script>""".replace("JID", jid)


def _header(jid: str) -> str:
    r = REG.get(jid, {})
    return (f"<div class='posting'><h1>{html.escape(r.get('title', 'Engineering Intern'))}</h1>"
            f"<p>{html.escape(r.get('company', 'Example Co'))}</p></div>")


def _done(conf: bool = True) -> str:
    n = f"SIMR-{next(_conf)}-{uuid.uuid4().hex[:4].upper()}"
    return ("<html><body><h1>Thank you for applying!</h1><p>Your application has been submitted."
            + (f" Reference number: {n}" if conf else "") + "</p></body></html>")


def _star(k: str, portal: str) -> str:
    return "*" if k in PORTALS[portal].required else ""


# ------------------------------------------------------------------ Greenhouse (React board)
COMBO_JS = r"""
function ipCombo(id, options, asyncSearch) {
  const inp = document.getElementById(id), menu = document.getElementById(id + '-menu'),
        hid = document.getElementById(id + '-value'), shown = document.getElementById(id + '-single');
  const render = f => { menu.innerHTML = '';
    if (asyncSearch && (!f || f.length < 2)) { menu.innerHTML = '<div class="hint">Type to search</div>'; return; }
    options.filter(o => !f || o.toLowerCase().includes(f.toLowerCase()) || o === 'Other').forEach((o, i) => {
      const d = document.createElement('div'); d.setAttribute('role', 'option'); d.id = 'react-select-' + id + '-option-' + i;
      d.textContent = o; d.onmousedown = e => e.preventDefault();
      d.onclick = () => { hid.value = o; shown.textContent = o; inp.value = ''; menu.classList.remove('open');
        inp.removeAttribute('aria-controls'); hid.dispatchEvent(new Event('change', {bubbles: true}));
        if (window.ipSend) ipSend(); };
      menu.appendChild(d); }); };
  inp.addEventListener('click', () => { inp.setAttribute('aria-controls', id + '-menu'); menu.classList.add('open');
    menu.innerHTML = ''; setTimeout(() => render(inp.value), 350); });
  inp.addEventListener('input', () => { inp.setAttribute('aria-controls', id + '-menu'); menu.classList.add('open');
    setTimeout(() => render(inp.value), asyncSearch ? 400 : 50); });
  inp.addEventListener('keydown', e => { if (e.key === 'Escape') menu.classList.remove('open'); });
}
"""


def _gh_text(k: str, kind: str = "text") -> str:
    label = Q[k][0]
    req = _star(k, "gh")
    return (f"<div class='field-wrapper'><label for='{k}' id='{k}-label'>{label}<span class='required'>{req}</span>"
            f"</label><input id='{k}' name='{k}' type='{kind}' {'aria-required=true' if req else ''}></div>")


def _gh_combo(k: str, label: str | None = None, async_search: bool = False) -> str:
    label = label or Q[k][0]
    req = _star(k, "gh")
    return (f"<div class='select__container field-wrapper'><label id='{k}-label' for='{k}'>{label}"
            f"<span class='required'>{req}</span></label><div class='select-shell'>"
            f"<div class='select__single-value' id='{k}-single'></div>"
            f"<input id='{k}' role='combobox' aria-labelledby='{k}-label' {'aria-required=true' if req else ''} "
            f"autocomplete='off' class='select__input'><div id='{k}-menu' class='menu' role='listbox'></div></div>"
            f"<input type='hidden' name='{k}' id='{k}-value'></div>"
            f"<script>ipCombo({k!r}, {json.dumps(OPTIONS[k])}, {str(async_search).lower()});</script>")


def _gh_select(k: str, label: str | None = None) -> str:
    label = label or Q[k][0]
    opts = "".join(f"<option>{html.escape(o)}</option>" for o in OPTIONS[k])
    return (f"<div class='field-wrapper'><label for='{k}'>{label}{_star(k, 'gh')}</label>"
            f"<select id='{k}' name='{k}'><option value=''>Select...</option>{opts}</select></div>")


@router.get("/scen/gh/{jid}", response_class=HTMLResponse)
def gh(jid: str):
    t = _gh_text
    body = "".join([
        t("first_name"), t("last_name"), t("email", "email"), t("phone", "tel"), t("location"),
        "<div class='field-wrapper'><label id='resume-label'>Resume/CV<span class='required'>*</span></label>"
        "<div class='file-upload'><button type='button' onclick=\"document.getElementById('resume').click()\">Attach"
        "</button><input type='file' id='resume' name='resume' class='visually-hidden'></div></div>",
        t("linkedin"), t("website"),
        "<div class='education--container'><h3>Education</h3>",
        _gh_combo("school", async_search=True), _gh_combo("degree"), _gh_combo("discipline"),
        _gh_select("edu_sm", "Start date month"), t("edu_sy").replace("Start date year", "Start date year"),
        _gh_select("edu_em", "End date month"), t("edu_ey"), "</div>",
        # The employment block carries no class the scanner knows: only its heading says what it is.
        "<div><h3>Employment</h3><div>",
        t("emp_company"), t("emp_title"), _gh_select("emp_sm", "Start date month"),
        t("emp_sy").replace("emp_sy'", "emp_sy'"), _gh_select("emp_em", "End date month"), t("emp_ey"),
        "</div></div>",
        _gh_combo("authorized"), _gh_combo("sponsor"),
        "<div id='visa_wrap' style='display:none'><label for='visa_type'>What type of visa sponsorship will you "
        "require?*</label><textarea id='visa_type' name='visa_type'></textarea></div>",
        _gh_combo("us_person"),
        f"<div class='field-wrapper'><label for='why'>{Q['why'][0]}*</label><textarea id='why' name='why' "
        f"aria-required='true'></textarea></div>",
        _gh_select("hear"),
        f"<label class='opt'><input type='checkbox' id='newsletter' name='newsletter'> {Q['newsletter'][0]}</label>",
        "<div class='eeoc'><h3>Voluntary Self-Identification</h3>",
        _gh_combo("gender"), _gh_combo("hispanic"), _gh_combo("veteran"), _gh_combo("disability"), "</div>",
    ])
    return f"""<!doctype html><html><head><title>Job Application for {html.escape(REG.get(jid, {}).get('title', ''))}</title>
{STYLE}<script>{COMBO_JS}</script></head><body>{_header(jid)}<h2>Apply for this job</h2>
<form id='application-form' method='post' action='/scen/gh/{jid}/submit' enctype='multipart/form-data'>{body}
<button type='submit'>Submit application</button></form>
<script>document.getElementById('sponsor-value').addEventListener('change', e => {{
  document.getElementById('visa_wrap').style.display = e.target.value === 'Yes' ? 'block' : 'none'; }});</script>
{telemetry(jid)}</body></html>"""


# ------------------------------------------------------------------ Lever
def _lever_card(k: str, kind: str) -> str:
    req = "<span class='required'>✱</span>" if _star(k, "lever") else ""
    if kind == "select":
        opts = "".join(f"<option>{html.escape(o)}</option>" for o in OPTIONS[k])
        field_html = f"<select name='{k}'><option value=''>Select...</option>{opts}</select>"
    else:
        field_html = "<ul>" + "".join(
            f"<li><label><input type='{kind}' name='{k}' value='{html.escape(o)}'><span "
            f"class='application-answer-alternative'>{html.escape(o)}</span></label></li>" for o in OPTIONS[k]) + "</ul>"
    return (f"<li class='application-question custom-question'><div class='application-label full-width'>"
            f"<div class='text'>{Q[k][0]}{req}</div></div><div class='application-field'>{field_html}</div></li>")


def _lever_text(k: str, name: str | None = None, kind: str = "text") -> str:
    req = "<span class='required'>✱</span>" if _star(k, "lever") else ""
    return (f"<li class='application-question'><label><div class='application-label'>{Q[k][0]}{req}</div>"
            f"<div class='application-field'><input type='{kind}' name='{name or k}' data-key='{k}'></div></label></li>")


@router.get("/scen/lever/{jid}", response_class=HTMLResponse)
def lever_landing(jid: str):
    return (f"<html><head><title>{html.escape(REG.get(jid, {}).get('company', ''))}</title>{STYLE}</head><body>"
            f"{_header(jid)}<p>{html.escape(REG.get(jid, {}).get('description', ''))}</p>"
            f"<a class='postings-btn' href='/scen/lever/{jid}/apply'>Apply for this job</a></body></html>")


@router.get("/scen/lever/{jid}/apply", response_class=HTMLResponse)
def lever_apply(jid: str):
    t = _lever_text
    eeo = "".join(
        f"<li class='application-question'><label><div class='application-label'>{Q[k][0]}</div>"
        f"<select name='eeo[{k}]' data-key='{k}'><option value=''>Select ...</option>"
        + "".join(f"<option>{html.escape(o)}</option>" for o in OPTIONS[k]) + "</select></label></li>"
        for k in ("gender", "veteran"))
    body = "".join([
        "<li class='application-question'><label><div class='application-label'>Resume/CV<span class='required'>"
        "✱</span></div><input type='file' name='resume'></label></li>",
        t("full_name", "name"), t("email", kind="email"), t("phone", kind="tel"), t("location"),
        t("linkedin", "urls[LinkedIn]"), t("website", "urls[Portfolio]"),
        _lever_card("terms", "checkbox"), _lever_card("authorized", "radio"), _lever_card("sponsor", "radio"),
        _lever_card("enrolled", "radio"), _lever_card("grad_term", "select"), _lever_card("major_q", "select"),
        _lever_card("solidworks", "radio"), _lever_card("matlab", "radio"),
        t("gpa"), _lever_card("relatives", "radio"),
        f"<li class='application-question'><label><div class='application-label'>{Q['extra'][0]}</div>"
        f"<textarea name='extra'></textarea></label></li>",
        "<li><h4>U.S. Equal Employment Opportunity information</h4></li>", eeo,
    ])
    return (f"<html><head><title>{html.escape(REG.get(jid, {}).get('company', ''))}</title>{STYLE}</head><body>"
            f"{_header(jid)}<form method='post' action='/scen/lever/{jid}/submit' enctype='multipart/form-data'>"
            f"<ul>{body}</ul><button type='submit'>Submit application</button></form>{telemetry(jid)}</body></html>")


# ------------------------------------------------------------------ Ashby
def _ashby_entry(k: str, inner: str, label: str | None = None) -> str:
    cls = "ashby-application-form-question-title" + (" _required_1x2y" if _star(k, "ashby") else "")
    return (f"<div class='ashby-application-form-field-entry'><label class='{cls}' for='_f_{k}'>{label or Q[k][0]}"
            f"</label>{inner}</div>")


def _ashby_yn(k: str) -> str:
    return _ashby_entry(k, f"<div class='_yesno'><button type='button' data-for='{k}'>Yes</button>"
                           f"<button type='button' data-for='{k}'>No</button></div>"
                           f"<input type='hidden' name='{k}' id='{k}-h'>")


def _ashby_form(jid: str) -> str:
    e = _ashby_entry
    return "".join([
        e("full_name", "<input id='_f_full_name' name='full_name' type='text'>", "Name"),
        e("email", "<input id='_f_email' name='email' type='email'>"),
        e("resume", "<input id='_f_resume' name='resume' type='file' class='visually-hidden'>"
                    "<button type='button' onclick=\"document.getElementById('_f_resume').click()\">Upload File</button>",
          "Resume"),
        e("phone", "<input id='_f_phone' name='phone' type='tel'>", "Phone Number"),
        e("linkedin", "<input id='_f_linkedin' name='linkedin' type='text'>", "LinkedIn"),
        _ashby_yn("enrolled"), e("grad_year", "<input id='_f_grad_year' name='grad_year' type='text'>"),
        _ashby_yn("authorized"), _ashby_yn("sponsor"),
        "<div id='visa_wrap' style='display:none'>" + e("visa_type", "<textarea id='_f_visa_type' name='visa_type'>"
                                                                       "</textarea>") + "</div>",
        _ashby_yn("over18"), e("start", "<input id='_f_start' name='start' type='text'>"),
        e("gpa", "<input id='_f_gpa' name='gpa' type='text'>"), _ashby_yn("python"),
        e("offices", "".join(f"<div><input type='checkbox' id='of{i}' name='offices' value='{o}'>"
                             f"<label for='of{i}' class='opt'>{o}</label></div>" for i, o in enumerate(OPTIONS["offices"]))),
        e("challenge", "<textarea id='_f_challenge' name='challenge'></textarea>"),
    ])


ASHBY_JS = r"""
function wire() {
  document.querySelectorAll('button[data-for]').forEach(b => b.onclick = () => {
    b.parentElement.querySelectorAll('button').forEach(x => x.setAttribute('aria-pressed', 'false'));
    b.setAttribute('aria-pressed', 'true'); document.getElementById(b.dataset.for + '-h').value = b.textContent;
    if (b.dataset.for === 'sponsor') document.getElementById('visa_wrap').style.display = b.textContent === 'Yes' ? 'block' : 'none';
    ipSend(); });
  const f = document.getElementById('_f_resume');
  f.addEventListener('change', () => { f.dataset.got = f.files.length ? f.files[0].name : ''; setTimeout(() => {
    // Parsing the resume re-renders the form (dropping attributes a script added) and autofills the name.
    const vals = {}; document.querySelectorAll('#app input, #app textarea').forEach(i => {
      if (i.type === 'checkbox') vals[i.id] = i.checked; else if (i.type !== 'file') vals[i.id] = i.value; });
    const pressed = [...document.querySelectorAll('button[aria-pressed=true]')].map(b => b.dataset.for + '=' + b.textContent);
    const got = f.dataset.got, fileEl = f;
    document.getElementById('app').innerHTML = FORM;
    document.getElementById('_f_resume').replaceWith(fileEl); fileEl.dataset.got = got;
    for (const [id, v] of Object.entries(vals)) { const i = document.getElementById(id);
      if (!i) continue; if (i.type === 'checkbox') i.checked = v; else i.value = v; }
    if (!document.getElementById('_f_full_name').value) document.getElementById('_f_full_name').value = AUTOFILL;
    wire(); pressed.forEach(p => { const [k, t] = p.split('=');
      const b = [...document.querySelectorAll(`button[data-for="${k}"]`)].find(x => x.textContent === t); if (b) b.click(); });
    window.rerendered = true; ipSend(); }, 500); }, {once: true});
}
"""


@router.get("/scen/ashby/{jid}/application", response_class=HTMLResponse)
def ashby(jid: str):
    form = _ashby_form(jid)
    autofill = REG.get(jid, {}).get("autofill", "")
    return f"""<!doctype html><html><head><title>{html.escape(REG.get(jid, {}).get('title', ''))}</title>{STYLE}</head>
<body>{_header(jid)}<div id='tabs'><span>Overview</span> <span>Application</span></div>
<div id='app'><p>Fetching application form…</p></div>
<script>const FORM = {json.dumps(form)}; const AUTOFILL = {json.dumps(autofill)};
{ASHBY_JS}
setTimeout(() => {{ document.getElementById('app').innerHTML = FORM; wire();
  const sub = document.createElement('button'); sub.type = 'button'; sub.textContent = 'Submit Application';
  sub.className = 'ashby-application-form-submit-button';
  sub.onclick = async () => {{ ipSend(); const r = await fetch('/scen/ashby/{jid}/submit', {{method: 'POST',
      headers: {{'content-type': 'application/json'}}, body: JSON.stringify(ipState())}});
    document.body.innerHTML = await r.text(); }};
  document.getElementById('app').after(sub); }}, 1300);
</script>{telemetry(jid)}</body></html>"""


@router.get("/scen/ashby/{jid}", response_class=HTMLResponse)
def ashby_posting(jid: str):
    return ashby(jid)


# ------------------------------------------------------------------ SmartRecruiters (shadow DOM wizard)
SR_JS = r"""
class SplInput extends HTMLElement {
  connectedCallback() { if (this.shadowRoot) return; const r = this.attachShadow({mode: 'open'});
    const id = this.id, type = this.getAttribute('type') || 'text', req = this.hasAttribute('required');
    const tag = type === 'textarea' ? `<textarea id="${id}" name="${this.dataset.name}" ${req ? 'aria-required="true"' : ''}></textarea>`
      : `<input id="${id}" type="${type}" name="${this.dataset.name}" ${req ? 'aria-required="true"' : ''}>`;
    r.innerHTML = `<style>label{display:block;margin-top:12px;font-weight:600}input,textarea{width:100%}</style>
      <spl-internal-form-field><label for="${id}" id="${id}-label"><span>${this.getAttribute('label')}</span>${req ? '<span aria-hidden="true">*</span>' : ''}</label>
      <div class="c-spl-input-wrapper">${tag}</div></spl-internal-form-field>`; } }
class SplRadioGroup extends HTMLElement {
  connectedCallback() { if (this.shadowRoot) return; const r = this.attachShadow({mode: 'open'});
    const opts = JSON.parse(this.dataset.options), n = this.dataset.name;
    r.innerHTML = `<style>legend{font-weight:600;margin-top:12px}</style><fieldset role="radiogroup"><legend>${this.getAttribute('label')}${this.hasAttribute('required') ? ' *' : ''}</legend>`
      + opts.map((o, i) => `<label><input type="radio" name="${n}" id="${n}-${i}" value="${o}" ${this.hasAttribute('required') ? 'required' : ''}> ${o}</label>`).join(' ') + '</fieldset>'; } }
class SplSelect extends HTMLElement {
  connectedCallback() { if (this.shadowRoot) return; const r = this.attachShadow({mode: 'open'});
    const opts = JSON.parse(this.dataset.options), id = this.id;
    r.innerHTML = `<label for="${id}" style="display:block;font-weight:600;margin-top:12px">${this.getAttribute('label')}${this.hasAttribute('required') ? ' *' : ''}</label>
      <select id="${id}" name="${this.dataset.name}" ${this.hasAttribute('required') ? 'required' : ''}><option value="">Select</option>`
      + opts.map(o => `<option>${o}</option>`).join('') + '</select>'; } }
class SplCheckbox extends HTMLElement {
  connectedCallback() { if (this.shadowRoot) return; const r = this.attachShadow({mode: 'open'});
    r.innerHTML = `<label><input type="checkbox" name="${this.dataset.name}" id="${this.id}" ${this.hasAttribute('required') ? 'required' : ''}> ${this.getAttribute('label')}${this.hasAttribute('required') ? ' *' : ''}</label>`; } }
class SplDropzone extends HTMLElement {
  connectedCallback() { if (this.shadowRoot) return; const r = this.attachShadow({mode: 'open'});
    r.innerHTML = `<div class="c-spl-dropzone"><label for="${this.id}">Choose a file</label> or drop it here
      <input type="file" id="${this.id}" name="${this.dataset.name}" style="opacity:0;width:1px;height:1px"></div>`; } }
class SplButton extends HTMLElement {
  connectedCallback() { if (this.shadowRoot) return; const r = this.attachShadow({mode: 'open'});
    r.innerHTML = '<button type="button" part="button"><slot></slot></button>';
    r.querySelector('button').onclick = () => this.dispatchEvent(new CustomEvent('spl-click', {bubbles: true})); } }
customElements.define('spl-input', SplInput); customElements.define('spl-radio-group', SplRadioGroup);
customElements.define('spl-select', SplSelect); customElements.define('spl-checkbox', SplCheckbox);
customElements.define('spl-dropzone', SplDropzone); customElements.define('spl-button', SplButton);
const deepAll = (root, sel, out = []) => { root.querySelectorAll(sel).forEach(e => out.push(e));
  root.querySelectorAll('*').forEach(e => { if (e.shadowRoot) deepAll(e.shadowRoot, sel, out); }); return out; };
function stepOk(step) {
  // Native controls only: the spl-* hosts carry `required` too but hold no value themselves.
  const bad = deepAll(step, 'input[aria-required=true], input[required], select[required], textarea[aria-required=true]').filter(i => {
    if (i.type === 'radio') return !deepAll(step, `input[name="${i.name}"]`).some(x => x.checked);
    if (i.type === 'checkbox') return !i.checked; if (i.type === 'file') return !i.files.length; return !i.value; });
  let e = step.querySelector('.err'); if (!e) { e = document.createElement('p'); e.className = 'err'; e.setAttribute('role', 'alert'); step.prepend(e); }
  e.textContent = bad.length ? 'Please fill in all required fields. This field is required.' : '';
  return !bad.length; }
document.addEventListener('spl-click', ev => { const b = ev.target, step = b.closest('.step');
  if (b.dataset.act === 'next') { if (!stepOk(step)) return; step.style.display = 'none'; step.nextElementSibling.style.display = '';
    if (step.nextElementSibling.id === 'review') document.getElementById('summary').textContent = 'Review your application before submitting.'; }
  if (b.dataset.act === 'submit') { ipSend(); fetch(location.pathname + '/submit', {method: 'POST',
      headers: {'content-type': 'application/json'}, body: JSON.stringify(ipState())})
    .then(r => r.text()).then(t => { document.body.innerHTML = t; }); } });
"""


def _sr(k: str, comp: str, typ: str = "text") -> str:
    req = " required" if _star(k, "sr") else ""
    label = html.escape(Q[k][0])
    if comp == "input":
        return f"<spl-input id='sr-{k}' data-name='{k}' type='{typ}' label='{label}'{req}></spl-input>"
    if comp == "radio":
        return (f"<spl-radio-group data-name='{k}' label='{label}' data-options='{json.dumps(OPTIONS[k])}'{req}>"
                f"</spl-radio-group>")
    if comp == "select":
        return (f"<spl-select id='sr-{k}' data-name='{k}' label='{label}' data-options='{html.escape(json.dumps(OPTIONS[k]))}'"
                f"{req}></spl-select>")
    if comp == "checkbox":
        return f"<spl-checkbox id='sr-{k}' data-name='{k}' label='{label}'{req}></spl-checkbox>"
    raise ValueError(comp)


@router.get("/scen/sr/{jid}", response_class=HTMLResponse)
def sr_posting(jid: str):
    return (f"<html><head><title>{html.escape(REG.get(jid, {}).get('title', ''))}</title>{STYLE}</head><body>"
            f"{_header(jid)}<p>{html.escape(REG.get(jid, {}).get('description', ''))}</p>"
            f"<a href='/scen/sr/{jid}/oneclick'>I'm interested</a></body></html>")


@router.get("/scen/sr/{jid}/oneclick", response_class=HTMLResponse)
def sr(jid: str):
    s = _sr
    step1 = "".join([
        "<h3>Resume</h3><spl-dropzone id='sr-resume' data-name='resume'></spl-dropzone>",
        "<h3>Personal information</h3>", s("first_name", "input"), s("last_name", "input"), s("email", "input", "email"),
        s("email2", "input", "email"), s("city", "input"), s("phone", "input", "tel"), s("linkedin", "input"),
        s("message", "input", "textarea"), s("privacy", "checkbox"),
    ])
    step2 = "".join([s("authorized", "radio"), s("sponsor", "radio"), s("major_q", "select"), s("matlab", "radio"),
                     s("grad_term", "select")])
    return f"""<!doctype html><html><head><title>Easy apply - {html.escape(REG.get(jid, {}).get('title', ''))}</title>
{STYLE}</head><body><oc-app-root>{_header(jid)}
<div class='step' id='personal'>{step1}<oc-button><spl-button data-act='next'>Next</spl-button></oc-button></div>
<div class='step' id='questions' style='display:none'><h3>Screening questions</h3>{step2}
<oc-button><spl-button data-act='next'>Next</spl-button></oc-button></div>
<div class='step' id='review' style='display:none'><h3>Review</h3><p id='summary'></p>
<oc-button><spl-button data-act='submit'>Submit</spl-button></oc-button></div></oc-app-root>
<script>{SR_JS}</script>{telemetry(jid)}</body></html>"""


# ------------------------------------------------------------------ submissions, state, registry
def _missing(portal: str, data: dict) -> list[str]:
    out = []
    for k in PORTALS[portal].required:
        v = data.get(k)
        if v in (None, "", []):
            out.append(k)
    return out


async def _accept(portal: str, jid: str, data: dict) -> HTMLResponse:
    miss = _missing(portal, data)
    if miss:
        return HTMLResponse("<html><body><p class='err' role='alert'>Please fill in: " + ", ".join(miss)
                            + ". This field is required.</p></body></html>", status_code=422)
    SUBMITTED.setdefault(jid, []).append(data)
    return HTMLResponse(_done(conf=portal != "ashby"))


@router.post("/scen/gh/{jid}/submit")
async def gh_submit(jid: str, request: Request):
    form = await request.form()
    data = {k: (v.filename if hasattr(v, "filename") else v) for k, v in form.multi_items()}
    data["newsletter"] = ["on"] if data.get("newsletter") else []
    return await _accept("gh", jid, {**STATE.get(jid, {}), **data})


@router.post("/scen/lever/{jid}/submit")
async def lever_submit(jid: str, request: Request):
    form = await request.form()
    data: dict[str, Any] = {}
    for k, raw in form.multi_items():
        v = raw.filename if hasattr(raw, "filename") else raw
        data.setdefault(k, []).append(v) if k == "terms" else data.__setitem__(k, v)
    data = {{"name": "full_name", "urls[LinkedIn]": "linkedin", "urls[Portfolio]": "website",
             "eeo[gender]": "gender", "eeo[veteran]": "veteran"}.get(k, k): v for k, v in data.items()}
    return await _accept("lever", jid, data)


@router.post("/scen/ashby/{jid}/submit")
async def ashby_submit(jid: str, request: Request):
    return await _accept("ashby", jid, await request.json())


@router.post("/scen/sr/{jid}/oneclick/submit")
async def sr_submit(jid: str, request: Request):
    return await _accept("sr", jid, await request.json())


@router.post("/api/scen/state/{jid}")
async def put_state(jid: str, request: Request):
    try:
        s = await request.json()
    except ValueError:
        return {"ok": False}
    STATE.setdefault(jid, {}).update(s)
    return {"ok": True}


@router.get("/api/scen/state/{jid}")
def get_state(jid: str):
    return {"state": STATE.get(jid, {}), "submitted": SUBMITTED.get(jid, [])}


@router.post("/api/scen/register")
async def register(request: Request):
    d = await request.json()
    REG[d["jid"]] = d
    STATE.pop(d["jid"], None)
    SUBMITTED.pop(d["jid"], None)
    return {"ok": True}


@router.post("/api/scen/reset")
def reset():
    for x in (REG, STATE, SUBMITTED, HITS):
        x.clear()
    return {"ok": True}


def scen_url(base: str, portal: str, jid: str) -> str:
    """The posting address a board would list (Ashby's /application suffix is added by the agent itself)."""
    return f"{base}/scen/{portal}/{jid}"


__all__ = ["router", "PORTALS", "Q", "Exp", "expected", "STUDENT_ANSWERS", "OPTIONS", "scen_url", "JSONResponse"]
