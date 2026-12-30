"""Generic form understanding and filling (works across ATS vendors). Async Playwright API.

`scan_fields` tags every visible form control with a `data-ip-id` attribute and
returns a normalized description (label, type, required, options). `FormFiller`
decides a value for each field from verified sources and enters it.
"""
from __future__ import annotations

import asyncio
import logging
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field, replace
from datetime import date
from pathlib import Path
from typing import Any

from ..agents import autonomy, standing
from ..agents.confidence import Confidence, Evidence, Fit, assess, fingerprint, overstates, says_more
from ..agents.evidence import project_response
from ..agents.profile import ALL_US_LOCATIONS, NON_US_LOCATION, Answer, ProfileAgent, match_option
from ..agents.resolver import CHECK, CHOICE_KINDS, NEVER_LLM, PERSONAL, Question, QuestionResolver, _real_options
from ..agents.responses import ResponseAgent
from ..agents.writing import intent as intents
from ..agents.writing import pending_reason
from ..config import ConfidenceConfig
from ..db import qkey
from ..models import Job

log = logging.getLogger(__name__)

SCAN_JS = r"""
() => {
  // Controls inside open shadow roots count too (SmartRecruiters renders every field in spl-* web components),
  // walked in page order so nearby labels stay nearby.
  const deepAll = (sel) => { const out = [];
    const walk = node => { for (const ch of node.children) { if (ch.matches(sel)) out.push(ch);
                                                             if (ch.shadowRoot) walk(ch.shadowRoot); walk(ch); } };
    walk(document); return out; };
  const rootOf = el => (el.getRootNode && el.getRootNode()) || document;
  const byId = (el, id) => { const r = rootOf(el); return (r.getElementById ? r.getElementById(id) : null) ||
                                                         document.getElementById(id); };
  // Climbing out of a shadow root continues at its host element.
  const up = el => el.parentElement || (rootOf(el).host || null);
  const vis = el => {
    if (!el) return false;
    const st = getComputedStyle(el);
    if (st.display === 'none' || st.visibility === 'hidden') return false;
    const r = el.getBoundingClientRect();
    // file inputs are often visually hidden behind a styled button
    return (r.width > 0 && r.height > 0) || el.type === 'file';
  };
  const clean = s => (s || '').replace(/\s+/g, ' ').replace(/\s*\*\s*$/, ' *').trim();
  const textOf = el => el ? clean(el.innerText || el.textContent) : '';
  const labelFor = el => {
    if (el.getAttribute('aria-labelledby')) {
      const t = el.getAttribute('aria-labelledby').split(/\s+/).map(i => textOf(byId(el, i))).join(' ');
      if (t.trim()) return t;
    }
    if (el.id) {
      const r = rootOf(el);
      const l = (r.querySelector ? r.querySelector(`label[for="${CSS.escape(el.id)}"]`) : null) ||
                document.querySelector(`label[for="${CSS.escape(el.id)}"]`);
      if (l && textOf(l)) return textOf(l);
    }
    const wrap = el.closest('label');
    if (wrap && textOf(wrap)) return textOf(wrap);
    if (el.getAttribute('aria-label')) return clean(el.getAttribute('aria-label'));
    const host = rootOf(el).host;
    if (host && host.getAttribute('label')) return clean(host.getAttribute('label'));
    let c = up(el);
    for (let i = 0; i < 5 && c; i++, c = up(c)) {
      const l = c.querySelector('label, legend, .label, [class*="label"], [class*="question"]');
      if (l && !l.contains(el) && textOf(l)) return textOf(l);
    }
    return clean(el.getAttribute('placeholder') || el.name || '');
  };
  const groupLabel = el => {
    // The group's own name first: a fieldset around several groups only titles the section ("Application Questions").
    const fs = el.closest('fieldset'), rg = el.closest('[role=radiogroup], [role=group]');
    const ofGroup = () => {
      if (!rg) return '';
      const lb = rg.getAttribute('aria-labelledby');
      if (lb && byId(el, lb) && textOf(byId(el, lb))) return textOf(byId(el, lb));
      if (rg.getAttribute('aria-label')) return clean(rg.getAttribute('aria-label'));
      const own = rg.id && document.querySelector(`label[for="${CSS.escape(rg.id)}"]`);
      return own ? textOf(own) : ''; };
    const named = ofGroup();
    if (named && (!fs || fs.contains(rg))) return named;
    if (fs) { const lg = fs.querySelector('legend'); if (lg && textOf(lg)) return textOf(lg); }
    if (named) return named;
    // An option's own text (e.g. the "Yes" span inside <label><input> Yes</label>) is never the question.
    const isOptionText = l => { const lb = l.closest('label'); return !!(lb && lb.querySelector('input')) ||
                                                                  !!l.querySelector('input'); };
    let c = up(el);
    for (let i = 0; i < 7 && c; i++, c = up(c)) {
      const inputs = c.querySelectorAll(`input[name="${CSS.escape(el.name)}"]`);
      if (inputs.length > 1 || i > 2) {
        for (const q of ['legend, [class*="label"]:not(label), [class*="question"], [class*="prompt"]',
                         'label, p, span, div']) {
          // Long legal questions (export-control definitions) run past 1,000 characters; a bare "✱" is not a label.
          const l = [...c.querySelectorAll(q)].find(x => !x.contains(el) && !isOptionText(x) && textOf(x)
                                                        && textOf(x).length < 3000
                                                        && textOf(x).replace(/[*✱\s]/g, '').length > 1);
          if (l) return textOf(l);
        }
      }
    }
    return clean(el.name);
  };
  const entryOf = el => el.closest('fieldset, [class*="field-entry"], [class*="fieldEntry"], [class*="application-question"], .field');
  const reqByClass = el => { const e = entryOf(el); if (!e) return false;
                             const t = e.querySelector('label, legend, [class*="title"], [class*="label"]');
                             return !!(t && /(^|[\s_-])_?required/i.test(t.className || '')); };
  const isReq = (el, label) => !!(el.required || el.getAttribute('aria-required') === 'true' || /[*✱]\s*$/.test(label)
                                 || /\(required\)/i.test(label) || reqByClass(el));
  // The question's own label, never an option's text: Lever puts the question in .application-label and each
  // checkbox in its own <label>, so "the first <label>" would be the first choice ("Austin, Texas").
  const isOptionLabel = l => !!(l.closest('label') && l.closest('label').querySelector('input')) ||
                             !!l.querySelector('input, select, textarea');
  const entryLabel = e => { if (!e) return '';
                            const t = [...e.querySelectorAll('legend, [class*="question-label"], [class*="label"]:not(label), [class*="title"], label')]
                              .find(x => !isOptionLabel(x) && textOf(x));
                            return t ? textOf(t) : ''; };
  // "HISTORY WITH ACME" or "CONFLICT OF INTEREST" is only a heading: Greenhouse puts the question itself in the help
  // text under the field. Joined to the label, so the question asked is the one answered.
  const withHelp = (el, label) => {
    const bare = label.replace(/[*✱]|\(required\)/gi, '').trim();
    const heading = /history with\b|conflicts? of interest/i.test(bare) ||
                    /^(privacy|consent|terms|agreement|acknowledge?ments?|certification)( [a-z]+){0,2}$/i.test(bare) ||
                    (bare.split(/\s+/).length > 1 && /[A-Z]{3}/.test(bare) && bare === bare.toUpperCase());
    if (!heading || /\?/.test(bare) || bare.split(/\s+/).length > 8) return label;
    const ids = [el.id && el.id + '-description', ...(el.getAttribute('aria-describedby') || '').split(/\s+/)];
    for (const id of ids) {
      const h = id && !/error|placeholder/i.test(id) && byId(el, id);
      const t = h ? textOf(h) : '';
      if (/\?|\b(i|you) (accept|agree|consent|acknowledge|certify)\b/i.test(t)) return label + ': ' + t.slice(0, 700);
    }
    return label; };
  if (!document.body) return [];  // between two pages: nothing to read yet
  // "Please indicate if you belong to one of the categories above": the question is the text above it. Added to the
  // label, up to the field before this one, so what is answered is what was asked.
  const withAbove = (el, label) => {
    if (!/\b(belong to|any|one|which|either|each|all) of the [\w\s]{0,40}\babove\b|\b(categories|statements|criteria|conditions|items) (listed |described )?above\b/i
         .test(label) || label.length > 200) return label;
    let got = '';
    for (let c = el, i = 0; i < 16 && c && got.length < 700; i++, c = up(c)) {
      let s = c.previousElementSibling, stop = false;
      for (; s && got.length < 700; s = s.previousElementSibling) {
        if (s.matches('input, select, textarea') || s.querySelector('input, select, textarea')) { stop = true; break; }
        const t = textOf(s);
        if (t && !label.startsWith(t.slice(0, 60))) got = t + ' ' + got;
      }
      if (stop) break;
    }
    got = clean(got);
    if (got.length > 700) got = got.slice(-700).replace(/^\S*\s/, '');
    return got ? label + ' ' + got : label; };
  let n = parseInt(document.body.dataset.ipNext || '0');
  const tag = el => { if (!el.dataset.ipId) { el.dataset.ipId = String(++n); } return el.dataset.ipId; };
  const fields = [], groups = {};
  // A block marked only by its heading ("Employment", "Education") still decides which entry a "Company name" or
  // "Start date year" belongs to: the nearest heading above the field names the section.
  const heads = [...document.querySelectorAll('h1, h2, h3, h4, h5, legend, [role=heading]')]
    .filter(h => textOf(h).length < 60);
  const headSec = el => { let last = null;
    for (const h of heads) { if (h.contains(el)) continue;
      if (h.compareDocumentPosition(el) & Node.DOCUMENT_POSITION_FOLLOWING) last = h; else break; }
    if (!last) return '';
    const t = textOf(last).toLowerCase();
    return /\b(employment|work (experience|history)|experience|employer)\b/.test(t) ? 'employment'
         : /\beducation\b/.test(t) ? 'education' : ''; };
  const els = deepAll('input, select, textarea');
  // An upload box whose real input is display:none (Eightfold): used only when the page shows no other file field,
  // and only when the box around it is on screen.
  const files = els.filter(e => e.type === 'file');
  const boxed = e => { let c = up(e); for (let i = 0; i < 3 && c; i++, c = up(c)) if (vis(c)) return true; return false; };
  // A posting's "upload a résumé to see your match" box stands alone; an application asks who you are beside it.
  const typed = els.filter(e => /^(text|email|tel)$/.test(e.type) && e.getAttribute('role') !== 'combobox' && vis(e) && !e.readOnly);
  const soleFile = files.length === 1 && typed.length >= 2 && !vis(files[0]) && boxed(files[0]) ? files[0] : null;
  for (const el of els) {
    const type = (el.getAttribute('type') || el.tagName).toLowerCase();
    if (['hidden', 'submit', 'button', 'reset', 'image', 'search'].includes(type)) continue;
    const choice = type === 'radio' || type === 'checkbox';   // readonly means nothing on these
    if (!(vis(el) || el === soleFile) || el.disabled || el.readOnly && !choice && el.getAttribute('role') !== 'combobox') continue;
    // shadow inputs that custom dropdowns use only for native validation (e.g. Greenhouse .requiredInput)
    if (type !== 'file' && (el.getAttribute('aria-hidden') === 'true' || /requiredInput/.test(el.className))) continue;
    const entry = entryOf(el);
    const boxesInEntry = type === 'checkbox' && entry ? entry.querySelectorAll('input[type=checkbox]').length : 0;
    if (type === 'radio' || (type === 'checkbox' && el.name && rootOf(el).querySelectorAll(`input[type=checkbox][name="${CSS.escape(el.name)}"]`).length > 1)
        || boxesInEntry > 1) {
      if (entry && !entry.dataset.ipEntry) entry.dataset.ipEntry = String(++n);
      const key = boxesInEntry > 1 ? 'cbentry:' + entry.dataset.ipEntry : type + ':' + (el.name || tag(el));
      const optLabel = labelFor(el);
      if (!groups[key]) {
        const gl = (boxesInEntry > 1 && entryLabel(entry)) || groupLabel(el);
        groups[key] = {id: tag(el), kind: type === 'radio' ? 'radio' : 'checkbox_group', label: gl,
                       required: isReq(el, gl), options: [], option_ids: [], value: null};
        fields.push(groups[key]);
      }
      groups[key].options.push(optLabel); groups[key].option_ids.push(tag(el));
      if (el.checked) groups[key].value = optLabel;
      if (el.required) groups[key].required = true;
      continue;
    }
    let label = labelFor(el);
    if (type === 'file' && /^(attach|upload|browse|choose( a)? file|select file|drop files?)/i.test(label)) {
      // the nearest label is the button text: use the group's heading plus the input's id/name
      let c = el.parentElement, g = '';
      for (let i = 0; i < 6 && c && !g; i++, c = c.parentElement) {
        const l = c.querySelector('label, legend, .label, [class*="label"], [id$="-label"]');
        if (l && !/^(attach|upload|browse)/i.test(textOf(l)) && textOf(l)) g = textOf(l);
      }
      label = [g, el.id || el.name].filter(Boolean).join(' ') || label;
    }
    if (el === soleFile && !/r[\u00e9e]sum[\u00e9e]|\bcv\b/i.test(label)) {   // named by the text around the box, or left alone
      for (let c = up(el), i = 0; i < 10 && c && textOf(c).length < 200; i++, c = up(c))
        if (/r[\u00e9e]sum[\u00e9e]|\bcv\b/i.test(textOf(c))) { label = 'Resume/CV' + (/[*\u2731]/.test(textOf(c)) ? ' *' : ''); break; }
    }
    const required = isReq(el, label);
    label = withAbove(el, withHelp(el, label));
    const secOf = el => el.closest('[class*="employment"], [id*="employment"], [class*="work-history"], [class*="experience--"]')
                          ? 'employment' : (el.closest('[class*="education"], [id*="education"]') ? 'education' : headSec(el));
    const f = {id: tag(el), kind: type, label, section: secOf(el), required, options: [], option_ids: [],
               value: type === 'checkbox' ? el.checked : (el.value || ''),
               maxlength: (el.maxLength > 0 && el.maxLength < 100000) ? el.maxLength : null};
    if (el === soleFile) f.late = true;
    if (el.tagName === 'SELECT') { f.kind = 'select'; f.options = [...el.options].map(o => clean(o.text)); }
    if (el.getAttribute('role') === 'combobox' && el.tagName === 'INPUT') {
      f.kind = 'combobox';
      const sv = el.closest('[class*="select"], [class*="container"]');
      const shown = sv ? sv.querySelector('[class*="singleValue"], [class*="single-value"], [class*="multiValue"], [class*="multi-value"]') : null;
      if (shown) f.value = textOf(shown);
      f.shape = String(el.className || '').split(' ')[0];
    }
    if (el.tagName === 'TEXTAREA') f.kind = 'textarea';
    fields.push(f);
  }
  // Questions answered by clicking one of a few buttons (e.g. Ashby's Yes / No toggles).
  const seenParents = new Set();
  for (const b of deepAll('button')) {
    const par = b.parentElement;
    if (!par || seenParents.has(par)) continue;
    seenParents.add(par);
    const btns = [...par.children].filter(x => x.tagName === 'BUTTON');
    if (btns.length < 2 || btns.length > 5 || par.querySelector('input:not([tabindex="-1"]):not([type=hidden]), select, textarea')) continue;
    const texts = btns.map(x => textOf(x));
    if (!texts.every(t => t && t.length <= 25) || !vis(par)) continue;
    if (!texts.some(t => /^(yes|no)$/i.test(t))) continue;
    const e = entryOf(par) || par.parentElement;
    const label = entryLabel(e) || textOf(par.previousElementSibling);
    if (!label) continue;
    const sel = btns.find(x => x.getAttribute('aria-pressed') === 'true' || /(active|selected|checked)/i.test(x.className));
    const t0 = e && e.querySelector('label, legend, [class*="title"]');
    fields.push({id: tag(par), kind: 'buttons', label, options: texts, option_ids: btns.map(tag),
                 required: /[*✱]\s*$/.test(label) || !!(t0 && /(^|[\s_-])_?required/i.test(t0.className || '')),
                 value: sel ? textOf(sel) : ''});
  }
  document.body.dataset.ipNext = String(n);
  return fields;
}
"""

BUTTONS_JS = r"""
() => {
  const vis = el => { const r = el.getBoundingClientRect(); const st = getComputedStyle(el);
                      return r.width > 0 && r.height > 0 && st.visibility !== 'hidden' && st.display !== 'none'; };
  if (!document.body) return [];  // between two pages: nothing to read yet
  let n = parseInt(document.body.dataset.ipNext || '0');
  const out = [];
  const out0 = [];
  const walk = node => { for (const ch of node.children) {
    if (ch.matches('button, input[type=submit], input[type=button], a[role=button], a')) out0.push(ch);
    if (ch.shadowRoot) walk(ch.shadowRoot); walk(ch); } };
  walk(document);
  for (const el of out0) {
    if (!vis(el) || el.disabled) continue;
    // A button inside a web component shows its host's slotted text ("Next" in <spl-button>Next</spl-button>).
    // Only when the host wraps this one button: an icon button in a larger component must not borrow its text.
    const root = el.getRootNode && el.getRootNode();
    const host = root && root.host && root.querySelectorAll('button, input[type=submit], a').length === 1 ? root.host : null;
    const text = (el.innerText || el.value || el.getAttribute('aria-label') || (host && host.innerText) || '')
      .replace(/\s+/g, ' ').trim();
    if (!text || text.length > 60) continue;
    if (!el.dataset.ipId) el.dataset.ipId = 'b' + (++n);
    out.push({id: el.dataset.ipId, text, type: (el.getAttribute('type') || '').toLowerCase(), tag: el.tagName.toLowerCase(),
              href: el.getAttribute('href') || ''});
  }
  document.body.dataset.ipNext = String(n);
  return out;
}
"""

# Labels that only mean something inside their history block (Greenhouse education / employment sections).
BLOCK_PART_RX = re.compile(r"^\W*(start|end|from|to)( date)?\W*(month|year)?\b|^\W*(company( name)?|employer|title|"
                           r"job title|position|school|degree|discipline|major|gpa)\W*$", re.I)

MAJOR_RX = re.compile(r"\bmajor|field of study|discipline|area of study|course of study", re.I)

# A written question nothing on file answers -> the question whose true answer comes closest.
_CHALLENGE = "What is the most difficult technical challenge you have worked through, and what did you change?"
_NEAREST = {"personal_story": _CHALLENGE, "leadership": "Describe a technical project you built and owned.",
            "teamwork": "Describe a technical project you built.", "not_on_resume": "Describe a technical project you are proud of.",
            "accomplishment": _CHALLENGE, "other": "Describe a technical project you are proud of.",
            **dict.fromkeys(("why_company", "why_role", "goals", "alternative"), "Describe a technical project you built.")}
# What opens the fallback for a "why" question, when the posting names no work to point at. True of any applicant.
_OPENING = {"why_company": "I'd like this internship because I want to put the engineering work I have done so far to use on "
                           "a production team.",
            "goals": "My goal is to build on the work I have done so far in a production setting, alongside experienced "
                     "engineers."}
_OPENING |= {"why_role": _OPENING["why_company"], "alternative": _OPENING["goals"]}

SUBMIT_RX = re.compile(r"^(submit|submit application|submit my application|send application|apply|apply now|"
                       r"complete application|finish|submit & apply|"
                       # "Continue to submit" may send the application: it is a Submit, behind every Submit gate.
                       r"(continue|proceed|review)( and| &| to)? (submit|send|apply)( (my|your))?( application)?)$",
                       re.I)
# Never a button whose label also says submit/send/apply/finish/confirm: a dry run clicks Next freely.
NEXT_RX = re.compile(r"^(?!.*\b(submit|send|apply|finish|complete|confirm)\b)(next|continue|save and continue|"
                     r"save & continue|next step|proceed|review|review application|next page)\b", re.I)
APPLY_ENTRY_RX = re.compile(r"^(apply|apply now|apply for this job|apply for this position|apply to job|"
                            r"i'?m interested|start application|apply manually|easy apply)[\s\u00bb\u203a\u2192>]*$", re.I)


@dataclass
class Pending:
    question: str
    field_type: str
    options: list[str]
    reason: str
    proposed: str | None = None   # reason "check": the answer InternPilot has and is not sure of


@dataclass
class FillReport:
    filled: dict[str, str] = field(default_factory=dict)
    sources: dict[str, str] = field(default_factory=dict)  # label -> where the answer came from
    pending: list[Pending] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    trace: list[dict] = field(default_factory=list)  # how each field was resolved (autonomy metrics)
    confidence: list[dict] = field(default_factory=list)   # one entry per answer (decision 082); never its value
    checks: list[Pending] = field(default_factory=list)    # entered, and marked "Check this"

    def add(self, more: FillReport) -> None:
        self.filled.update(more.filled)
        self.sources.update(more.sources)
        for name in ("errors", "pending", "trace", "confidence", "checks"):
            getattr(self, name).extend(getattr(more, name))

    @property
    def blocked(self) -> bool:
        return bool(self.pending)


def sel(fid: str) -> str:
    return f'[data-ip-id="{fid}"]'


_WATCH_DOM = """() => { if (window.__ipObs) { window.__ipObs.disconnect(); }
  window.__ipLastMut = performance.now();
  window.__ipObs = new MutationObserver(() => { window.__ipLastMut = performance.now(); });
  window.__ipObs.observe(document, {subtree: true, childList: true, attributes: true, characterData: true});
  return true; }"""
_QUIET_FOR = "() => performance.now() - (window.__ipLastMut || 0)"


async def settle(page, quiet_ms: int = 500, max_ms: int = 1500) -> None:
    """Wait until the page has made no network request and no DOM change for `quiet_ms` (at most `max_ms`).

    Replaces a fixed 1.5 s sleep after file uploads. Resume-parsing portals (Ashby, some Greenhouse boards) send
    the file off and then re-render the form, wiping what was filled; that work shows up as a request in flight
    or DOM mutations, so the wait lasts as long as it does. A static form is quiet after `quiet_ms`."""
    pending: set[int] = set()

    # Playwright wraps each handler by setting an attribute on it, so these must be plain functions
    # (a bound builtin such as set.add is refused).
    def on_req(req) -> None:
        pending.add(id(req))

    def on_done(req) -> None:
        pending.discard(id(req))

    handlers = (("request", on_req), ("requestfinished", on_done), ("requestfailed", on_done))
    loop = asyncio.get_running_loop()
    start = loop.time()
    try:
        for ev, fn in handlers:
            page.on(ev, fn)
        await page.evaluate(_WATCH_DOM)
        while (loop.time() - start) * 1000 < max_ms:
            await asyncio.sleep(0.05)
            if pending:
                continue
            try:
                if await page.evaluate(_QUIET_FOR) >= quiet_ms:
                    return
            except Exception:  # noqa: BLE001 - navigating or re-rendering: keep waiting
                continue
    except Exception:  # noqa: BLE001 - page gone; nothing left to wait for
        return
    finally:
        for ev, fn in handlers:
            try:
                page.remove_listener(ev, fn)
            except Exception:  # noqa: BLE001
                pass


async def settle_start(page) -> None:
    """Wait for a page to finish starting before typing into it. Greenhouse shows its form about a second before React
    takes over and rebuilds it: every element is replaced, and anything entered meanwhile is lost."""
    try:
        await page.wait_for_load_state("load", timeout=8000)
    except Exception:  # noqa: BLE001 - a hanging tracker must not hold the form; refill() catches what is lost
        pass
    await settle(page, max_ms=5000)


# Fields whose entry can be read back from the page. The others are only entered again when one of these was lost.
# What a custom dropdown shows as chosen, and which kind of dropdown it is.
SHOWN_JS = r"""el => {
  const box = el.closest('[class*="select"], [class*="container"]');
  const s = box && box.querySelector('[class*="singleValue"], [class*="single-value"], [class*="multiValue"], [class*="multi-value"]');
  return [((s ? s.innerText : el.value) || '').trim(), String(el.className || '').split(' ')[0]]; }"""
READ_BACK = {"text", "input", "email", "tel", "url", "number", "date", "textarea", "select", "radio", "checkbox"}


class FormFiller:
    def __init__(self, profile: ProfileAgent, responses: ResponseAgent, resume_path: str,
                 attestation_policy: str = "use_kb", cover_letter_factory: Callable[[], Path | None] | None = None,
                 resolver: QuestionResolver | None = None, confidence: ConfidenceConfig | None = None,
                 autonomous: bool = False, targets: Any = None):
        self.pa = profile
        self.ra = responses
        self.resume = resume_path
        self.attest = attestation_policy
        self.cover_factory = cover_letter_factory
        self._cover: Path | None = None
        self.resolver = resolver or QuestionResolver(profile, responses, responses.db, getattr(responses, "llm", None))
        self.autonomous = autonomous   # settle what would otherwise be asked (agents/autonomy.py, decision 083)
        self.targets = targets         # search preferences (config.TargetsConfig): places and interests
        self._showing: set[str] = set()   # kinds of custom dropdown seen to show their choice: a blank one is unanswered
        self.stop: Callable[[], bool] = lambda: False  # checked between fields: the person cancelled
        self._last: dict = {}  # stage/category/detail of the latest decision, for the trace
        # Confidence (decision 082): None when switched off. `_ev` is the evidence for the answer being entered,
        # `_conf` the verdict on it, `_held` that a low one was withheld just before it went in.
        self.conf = confidence if confidence is not None and confidence.mode != "off" else None
        self._q: Question | None = None
        self._personal = False
        self._ev: Evidence | None = None
        self._conf: Confidence | None = None
        self._held = False
        self._ans: Answer | None = None
        self._seen: list[str] = []
        self._chosen: str | None = None
        self._other_value: str | None = None  # what "Other" stood for in the latest choice we answered with it

    def _mark(self, stage: str, q: Question | None = None, detail: str = "") -> None:
        self._last = {"stage": stage, "category": q.category if q else "file", "detail": detail[:300]}

    # ------------------------------------------------------------ decisions
    async def decide(self, f: dict, job: Job, context: list[str] | None = None,
                     peek: Callable[[], Awaitable[list[str]]] | None = None) -> tuple[Answer | None, Pending | None]:
        """The answer to one field, or the question to put to the person. When autonomous, a question is put to them
        only if nothing they have told InternPilot can settle it and it is not theirs alone to decide."""
        ans, pend = await self._decide(f, job, context, peek)
        if pend is None or not self.autonomous:
            return ans, pend
        settled = await self._settle(pend, f, job, peek)
        return (settled, None) if settled is not None else (None, pend)

    async def _settle(self, pend: Pending, f: dict, job: Job,
                      peek: Callable[[], Awaitable[list[str]]] | None = None) -> Answer | None:
        """The last step before asking: agents/autonomy.py. A written answer, an upload and an employer's own rule
        against AI answers are not its business."""
        if f["kind"] == "file" or pend.reason in {"upload", "writing_unavailable", "ai_restricted"} or (
                self.attest != "use_kb" and pend.reason == "attestation"):
            return None
        opts = _real_options(pend.options if f["kind"] != "checkbox" else [])
        if not opts and f["kind"] in CHOICE_KINDS and peek is not None:
            opts = _real_options(await peek())
        q = Question(pend.question, f["kind"], opts, bool(f.get("required")), f.get("section", ""),
                     self._q.context if self._q is not None else [], f.get("maxlength"))
        got = autonomy.settle(q, self.pa, self.resolver.db, job.company, job.title, job.description or "",
                              self.targets)
        if got is None:
            return None
        self._mark("rule", q, f"settled without asking ({got.how}): {got.why}")
        return replace(got.answer, basis={"source": "rule"} if got.how == "fact" else {"source": "assumed", "note": got.why})

    async def _decide(self, f: dict, job: Job, context: list[str] | None = None,
                      peek: Callable[[], Awaitable[list[str]]] | None = None) -> tuple[Answer | None, Pending | None]:
        """Resolve one field through the hierarchy in agents/resolver.py: verified memory, profile rules,
        academic rules, retrieval, LLM reasoning, and only then the person."""
        label = f.get("label") or ""
        kind = f["kind"]
        req = bool(f.get("required"))
        lab = label.lower()
        self._mark("blank")
        self._q, self._personal = None, False

        # Optional follow-ups ("If yes, what type of sponsorship?", "If you selected Other…") only apply to
        # answers we did not give; leaving them blank is the truthful choice.
        if not req and re.match(r"\W*(\(optional\)\s*)?(if (yes|so|other|applicable|not)|if you (selected|answered|chose)"
                                r"|if \"[^\"]+\" or)", lab):
            return None, None

        # "If you selected Other, please specify": say what Other stood for in the question just answered.
        if self._other_value and re.search(r"(selected|chose|answered|picked) [\"']?other|please specify|if other", lab):
            self._mark("profile", None, "explains the Other option chosen above")
            return Answer(self._other_value, "profile"), None

        if kind == "file":
            self._mark("profile")
            if re.search(r"resume|cv\b|curriculum", lab) or (req and not re.search(r"cover|transcript|portfolio", lab)):
                return Answer(self.resume, "profile"), None
            if re.search(r"cover", lab):
                if req and self.cover_factory:
                    # LLM-backed: run off the event loop so other browser workers keep moving.
                    self._cover = self._cover or await asyncio.to_thread(self.cover_factory)
                    if self._cover:
                        self._mark("llm", None, "cover letter")
                        return Answer(str(self._cover), "llm"), None
                self._mark("human" if req else "blank")
                return None, (Pending(label, kind, [], "upload") if req else None)
            if re.search(r"transcript", lab):
                kb = self.pa.kb_lookup("transcript file path")
                if kb and Path(kb).exists():
                    self._mark("memory")
                    return Answer(kb, "kb"), None
            self._mark("human" if req else "blank")
            return None, (Pending(label, kind, [], "upload") if req else None)

        # "Start date month" or "Title" inside an Education or Employment block means that block's entry: name the
        # block in the question the person sees and in the saved answer, so one block's answer never fills the other.
        raw_label = label
        sec = f.get("section", "")
        if sec in {"education", "employment"} and BLOCK_PART_RX.match(label):
            label = f"{sec.title()}: {label}"
        q = Question(label, kind, list(f.get("options") or []), req, f.get("section", ""), list(context or []),
                     f.get("maxlength"))
        res = self.resolver
        cls = self.ra.classify(label)
        self._q, self._personal = q, cls in {"sensitive", "attestation"} or q.category in PERSONAL
        legal = cls == "attestation" or q.category in {"legal_attestation", "privacy_ack"}

        # Some portals render choices only when opened. Capture them before early stops, including notices.
        if (req and kind == "combobox" and (legal or cls == "sensitive" or q.category in NEVER_LLM)
                and not _real_options(q.options) and peek is not None):
            q.options = await peek()
            peek = None

        if kind == "checkbox":  # single checkbox
            mem = res.memory(q, job.company, self._enforcing)
            if not mem and not (legal and self.attest != "use_kb"):
                st = self._standing(q, job)
                if st:
                    self._mark("memory", q, f"your answer for every employer ({st[1]})")
                    return st[0], None
            if legal:
                if mem and self.attest == "use_kb":
                    self._mark("memory", q)
                    v = str(mem[0].value).lower()
                    return Answer("true" if v.startswith(("y", "i agree", "agree", "true", "i acknowledge",
                                                          "acknowledge", "accept")) else "false", "kb",
                                  basis=mem[0].basis), None
                self._mark("human" if req else "blank", q, "attestation")
                return None, (Pending(label, kind, ["Yes", "No"], "attestation") if req else None)
            if mem:
                self._mark("memory", q)
                return Answer("true" if str(mem[0].value).lower().startswith("y") else "false", "kb",
                              basis=mem[0].basis), None
            ans = self.pa.answer(raw_label, kind, job.company, section=sec, source=job.source,
                                 use_kb=False)
            if ans:
                self._mark("profile", q)
                return Answer("true" if str(ans.value).lower().startswith("y") else "false", ans.source), None
            self._mark("human" if req else "blank", q)
            return None, (Pending(label, kind, ["Yes", "No"], "unknown") if req else None)

        # 1-2. verified memory (exact, then the same question worded differently)
        mem = res.memory(q, job.company, self._enforcing)
        if mem and not (legal and self.attest != "use_kb"):
            self._mark("memory", q, f"verified answer: {mem[1]['question'][:120]}")
            return mem[0], None
        # 2b. the person's answers for every employer (decision 080), only rules they turned on
        if not (legal and self.attest != "use_kb"):
            st = self._standing(q, job)
            if st and kind == "combobox" and not _real_options(q.options) and peek is not None:
                q.options = _real_options(await peek())   # choose among the form's real choices, or leave it to you
                peek = None
                st = self._standing(q, job)
            if st:
                self._mark("memory", q, f"your answer for every employer ({st[1]})")
                return st[0], None

        # Never reuse a stale date or ask a model to infer the clock. A bare Date may be a birth,
        # employment or education date and is only automatic in an explicit signing context.
        if kind in {"text", "input", "date"} and not sec and (
            re.fullmatch(r"\W*(today[’']?s|current) date\W*", lab)
            or (re.fullmatch(r"\W*date\W*", lab) and any(
                re.fullmatch(r"\W*(electronic |applicant )?signature\W*", other, re.I) for other in q.context))
        ):
            self._mark("rule", q, "current date")
            return Answer(date.today().strftime("%Y-%m-%d" if kind == "date" else "%m/%d/%Y"), "rule"), None

        if req and kind == "textarea" and "git" in lab and project_response(self.pa, label, preview=True):
            # Listing a repository in a profile doesn't prove a recruiter has permission to view it.
            self._mark("human", q, "confirm project visibility")
            return None, Pending(label, kind, q.options, "unknown")

        if q.category == "employer_disclosure":
            self._mark("human" if req else "blank", q, "employer disclosure")
            return None, (Pending(label, kind, q.options, "sensitive") if req else None)

        # 3. profile rules, only when the answer is plausible for this field
        # (long open-ended prompts must not be hijacked by a keyword rule either)
        hint: Answer | None = None
        if not (kind == "textarea" and cls == "open"):
            ans = self.pa.answer(raw_label, kind, job.company, section=sec, source=job.source,
                                 use_kb=False)
            if ans is not None and ans.value not in ("", None):
                if res.plausible(q, ans):
                    self._mark("profile", q)
                    return ans, None
                hint = ans

        # 4. academic rules (GPA per institution)
        acad = res.academic(q)
        if acad is not None:
            self._mark(acad.stage, q, acad.note)
            if acad.stage == "human":
                return None, Pending(label, kind, q.options, acad.reason or "unknown")
            return acad.answer, None

        # Sensitive disclosures and legal statements: verified memory (above) or the person, never the model.
        if cls == "sensitive" or (q.category in NEVER_LLM and not legal):
            self._mark("human" if req else "blank", q, "sensitive")
            return None, (Pending(label, kind, q.options, "sensitive") if req else None)
        if legal:
            self._mark("human" if req else "blank", q, "attestation")
            return None, (Pending(label, kind, q.options, "attestation") if req else None)

        # 5. retrieval over the resume's skills and project bullets
        if cls == "experience_yn":
            yn = self.ra.experience_yes_no(label)
            if yn:
                self._mark("rag", q, "skills on the resume")
                return Answer(yn, "rule", [yn], {"source": "resume", "absent": yn == "No"}), None

        if not req:
            return None, None  # optional and not settled by verified facts: leave it blank

        # 6. written answers (essays) and LLM reasoning for everything else
        # Paragraph fields get written answers unless they ask for a plain fact; one-line "why" fields too.
        fact_like = {"education", "contact", "availability", "work_auth", "location", "languages", "clearance",
                     "credentials", "eeo", "employment_history", "heard_about", "referral"}
        line = kind in {"text", "input"}
        essay = (kind == "textarea" and q.category not in fact_like) or (line and q.category == "motivation")
        if not essay and self.autonomous and cls == "open" and (line or kind == "textarea") and not _real_options(q.options):
            # "This role is in New York. What excites you about it?" is an essay that mentions a place.
            essay = not q.asks_yes_no() and (q.category not in fact_like or intents.classify(q.clean) != "other")
        if essay:
            if re.search(r"cover letter", lab) and not req:
                return None, None
            max_words, max_chars, bullets = _limits(label, f.get("maxlength"))
            # The grounded writing pipeline (agents/writing): an answer that passes its fact and quality checks is
            # typed and shown as "Written by AI"; a question only the person can answer pauses with its reason; a
            # model outage pauses as "writer unavailable" (the agent writes it later; nothing is asked of the person).
            draft = await asyncio.to_thread(self.ra.write, label, job, max_words, max_chars, bullets,
                                            f.get("maxlength"))
            if draft.ok and draft.text:
                if draft.source == "saved":
                    self._mark("memory", q, "your saved answer")
                    return Answer(draft.text, "kb", basis={"source": "saved_exact"}), None
                self._mark("llm", q, f"written answer ({draft.kind}, {draft.source}, quality "
                                     f"{draft.quality.get('overall', '')})")
                return Answer(draft.text, "llm", basis={"source": "essay",
                                                        "quality": draft.quality.get("overall")}), None
            if self.autonomous and draft.kind in _NEAREST and pending_reason(draft) != "ai_restricted":
                # Nothing on file answers it as worded ("a time you failed"). The nearest true story does better than
                # stopping: real work, real difficulty, nothing invented. It is marked for a look like every essay.
                near = await asyncio.to_thread(self.ra.write, _NEAREST[draft.kind], job, max_words, max_chars, bullets,
                                               f.get("maxlength"))
                if near.ok and near.text:
                    self._mark("llm", q, f"nearest documented story ({near.kind}, {near.source})")
                    text = near.text
                    if (opening := _OPENING.get(draft.kind)) and not bullets:
                        whole = f"{opening} {text}"
                        room = min(x for x in (max_chars, f.get("maxlength"), 100_000) if x)
                        fits = len(whole) <= room and len(whole.split()) <= (max_words or 10_000)
                        text = whole if fits else text
                    return Answer(text, "llm", basis={"source": "essay", "quality": 0.0}), None
            self._mark("human", q, f"{draft.status}: {draft.reason[:160]}")
            return None, Pending(label, kind, q.options, pending_reason(draft))

        if kind in CHOICE_KINDS and not _real_options(q.options) and peek is not None:
            q.options = await peek()
        ans2, why = await asyncio.to_thread(res.reason, q, job, hint, self.autonomous)
        if ans2 is not None:
            self._mark("llm", q, why)
            return ans2, None
        self._mark("human", q, why)
        return None, Pending(label, kind, q.options, "no_matching_option" if hint is not None else "unknown")

    def _standing(self, q: Question, job: Job) -> tuple[Answer, str] | None:
        """The person's answer for every employer (decision 080), with the rule that gave it."""
        got = standing.answer(self.resolver.db, q, job.company, [e.company for e in self.pa.p.experience])
        return (replace(got[0], basis={"source": "standing"}), got[1]) if got else None

    # ------------------------------------------------------------ confidence (decision 082)
    @property
    def _enforcing(self) -> bool:
        """Low answers are withheld (auto and enforce)."""
        return self.conf is not None and self.conf.mode in {"auto", "enforce"}

    def _weigh(self, ans: Answer, f: dict, job: Job, repaired: bool = False) -> bool:
        """Work out how sure this answer is before it is entered. False: withhold it (enforce mode, low)."""
        self._ev, self._conf, self._held, self._chosen, self._ans = None, None, False, None, ans
        self._seen = _real_options(f.get("options") or [])
        if self.conf is None or f["kind"] == "file":
            return True
        try:
            self._ev = self._gather(ans, f, job, repaired)
        except Exception as e:  # noqa: BLE001 - scoring must never cost a fill; unknown evidence is "Check this"
            log.warning("confidence evidence failed: %s", type(e).__name__)   # the message could quote an answer
            self._ev = Evidence(repaired=repaired, sensitive=self._personal)
        return self._judge()

    def _gather(self, ans: Answer, f: dict, job: Job, repaired: bool) -> Evidence:
        known: dict[str, Any] = dict(ans.basis or {})
        row = known.pop("row", None) or {}
        if known.get("source") == "assumed" and self._personal:
            known.pop("note", None)      # a reason on a personal question is one fixed sentence
        known.setdefault("source", ans.source if ans.source in {"profile", "rule"} else "unknown")
        ev = Evidence(**known, repaired=repaired, sensitive=self._personal)
        q = self._q
        if q is not None and ans.source == "kb" and isinstance(ans.value, str) and known["source"] != "unknown":
            value = {"true": "Yes", "false": "No"}.get(ans.value, ans.value) if f["kind"] == "checkbox" else ans.value
            against = self.resolver.rivals(q, value, job.company, row.get("scope") or "general", row.get("qkey") or "",
                                           f.get("section", ""), job.source)
            ev = replace(ev, conflict=bool(against), confirmed=known["source"] == "saved_exact" and
                         (row.get("context") or "") == fingerprint(str(row.get("answer") or ""), against))
        return ev

    def _judge(self, **found: Any) -> bool:
        if self._ev is None or self.conf is None:
            return True
        self._ev = replace(self._ev, **found)
        self._conf = assess(self._ev, self.conf)
        self._held = self._enforcing and self._conf.level == "low"
        return not self._held

    def _approve(self, options: list[str], chosen: str, fit: Fit, alike: float, dropped: bool = False) -> bool:
        """Called with the option about to be picked, before it is clicked: a radio button cannot be unpicked."""
        self._seen, self._chosen = _real_options(options), chosen
        over = False
        if fit in {"contained", "first"} and self._ans is not None and self._q is not None:
            values = self._ans.value if isinstance(self._ans.value, list) else [self._ans.value]
            values = [*values, *(self._ans.candidates or [])]
            if says_more(values, chosen, self._q.clean, self._q.category == "education"):
                fit = "extra" if fit == "contained" else fit
                over = overstates(values, chosen, self._q.clean, bool(MAJOR_RX.search(self._q.clean)))
        return self._judge(fit=fit, fit_similarity=alike, dropped=dropped, overstated=over)

    def _ask_label(self, f: dict) -> str:
        return self._q.label if self._q is not None else f.get("label") or ""

    def _record(self, rep: FillReport, f: dict, ans: Answer, entered: str | None) -> None:
        """Keep the verdict with the application: the question, level, score and reasons, never the answer."""
        if self.conf is None:
            return
        label = f.get("label") or ""
        if f["kind"] == "file":
            rep.confidence.append({"question": label, "level": "not_scored", "score": None, "reasons": [],
                                   "required": bool(f.get("required")), "action": "fill"})
            return
        c = self._conf
        if c is None:
            return
        required = bool(f.get("required"))
        action = {"high": "fill", "medium": "check"}.get(c.level) or ("ask" if required else "blank")
        item = {"question": label, "level": c.level, "score": c.score, "reasons": c.reasons, "required": required,
                "action": action}
        if self._ask_label(f) != label:
            item["asked_as"] = self._ask_label(f)
        rep.confidence.append(item)
        if entered is not None and c.level != "high":
            rep.checks.append(self._to_confirm(f, ans))

    def _to_confirm(self, f: dict, ans: Answer) -> Pending:
        """The question the person confirms. It proposes the whole answer (`filled` keeps a shortened one)."""
        value = self._chosen or (", ".join(ans.value) if isinstance(ans.value, list) else str(ans.value))
        if f["kind"] == "checkbox":
            value = "Yes" if value == "true" else "No"
        return Pending(self._ask_label(f), f["kind"], ["Yes", "No"] if f["kind"] == "checkbox" else self._seen, CHECK,
                       value)

    def _withhold(self, rep: FillReport, f: dict, ans: Answer) -> None:
        """A low answer in enforce mode: ask when the form requires one, else leave the field blank."""
        self._record(rep, f, ans, None)
        if f.get("required"):
            rep.pending.append(self._to_confirm(f, ans))
            self._trace(rep, f, "pending")
        else:
            rep.skipped.append(f.get("label") or "")
            self._trace(rep, f, "blank")

    # ------------------------------------------------------------ entering values
    async def fill(self, page, job: Job, fields: list[dict]) -> FillReport:
        rep = FillReport()
        labels = [f.get("label") or "" for f in fields]
        contexts = {f["id"]: [x for x in labels[max(0, i - 3):i] + labels[i + 1:i + 3] if x]
                    for i, f in enumerate(fields)}
        for i, f in enumerate(fields):
            _infer_section(f, labels[max(0, i - 5):i])
        # Files first: some portals (Ashby) parse the resume and re-render the whole form afterwards.
        # An upload box behind a drop area goes last: it can open a privacy notice that covers the rest (Eightfold).
        fields = sorted(fields, key=lambda f: 2 if f.get("late") else int(f["kind"] != "file"))
        for f in fields:
            if self.stop():
                break  # cancelled: the caller ends this application before its next step
            label = f.get("label") or f"field {f['id']}"
            if self._already_filled(f) and not self._wrong_default(f):
                continue
            live = await self._relocate(page, f)
            if live is None:
                rep.skipped.append(label)  # gone after a re-render; the rescan pass picks up its replacement
                continue
            ctx = contexts.get(f["id"], [])
            f = {**live, "section": live.get("section") or f.get("section", "")}
            if self._already_filled(f) and not self._wrong_default(f):
                continue
            peek = self._peeker(page, f)
            try:
                ans, pend = await self.decide(f, job, ctx, peek)
            except Exception as e:  # noqa: BLE001
                rep.errors.append(f"{label}: {e}")
                continue
            if pend:
                if f["kind"] == "combobox" and not _real_options(pend.options):
                    pend.options = _real_options(await peek())
                rep.pending.append(pend)
                self._trace(rep, f, "pending")
                continue
            if ans is None:
                rep.skipped.append(label)
                self._trace(rep, f, "blank")
                continue
            try:
                if not self._weigh(ans, f, job):
                    again = await self._rethink(page, f, job, ans, ctx, peek)
                    if again is None:
                        self._withhold(rep, f, ans)
                    else:
                        self._filled(rep, f, *again)
                    continue
                entered = await self._enter(page, f, ans)
                if entered is None and f["kind"] in CHOICE_KINDS and not self._held:
                    # The answer matched none of the options: read the real options and reason about them
                    # (e.g. Computer Engineering -> "Electrical and Computer Engineering") before asking.
                    fixed = await self._repair(page, f, job, ans, ctx, peek)
                    if fixed is not None:
                        entered, ans = fixed
                if entered is None and f["kind"] != "file":
                    again = await self._rethink(page, f, job, ans, ctx, peek)
                    if again is not None:
                        self._filled(rep, f, *again)
                        continue
                if self._held:
                    self._withhold(rep, f, ans)
                elif entered is None:
                    if f.get("required"):
                        rep.pending.append(Pending(label, f["kind"], await peek(), "no_matching_option"))
                        self._mark("human", Question(label, f["kind"]), self._last.get("detail", "no option fits"))
                        self._trace(rep, f, "pending")
                    else:
                        rep.skipped.append(label)
                        self._trace(rep, f, "blank")
                else:
                    self._filled(rep, f, entered, ans)
            except Exception as e:  # noqa: BLE001
                rep.errors.append(f"{label}: {type(e).__name__}: {str(e)[:150]}")
                if f.get("required"):
                    rep.pending.append(Pending(label, f["kind"], f.get("options", []), "fill_error"))
                    self._trace(rep, f, "pending")
        return rep

    def _filled(self, rep: FillReport, f: dict, entered: str, ans: Answer) -> None:
        label = f.get("label") or f"field {f['id']}"
        rep.filled[label] = entered
        rep.sources[label] = ans.source
        self._record(rep, f, ans, entered)
        self._trace(rep, f, "filled")
        if f["kind"] in CHOICE_KINDS and isinstance(ans.value, str):
            chose_other = re.match(r"(?i)\s*other\b", entered) and not re.match(r"(?i)\s*other\b", ans.value)
            if chose_other:  # kept until the next "Other": the follow-up may be scanned later
                self._other_value = ans.value

    async def _rethink(self, page, f: dict, job: Job, ans: Answer, ctx: list[str],
                       peek: Callable[[], Awaitable[list[str]]]) -> tuple[str, Answer] | None:
        """The answer was too doubtful to enter, or matched no choice (decision 083). Try what else is known, best
        source first, and enter the first that holds up: the profile, the model, then the standard answer. The
        verdict on the first answer stays in place when nothing does."""
        if not self.autonomous or (self.conf is not None and self.conf.mode == "enforce") or self._q is None:
            return None
        before = (self._ev, self._conf, self._held, self._chosen, self._ans, self._seen)
        opts = _real_options(f.get("options") or []) or (await peek() if f["kind"] in CHOICE_KINDS else [])
        q = replace(self._q, options=opts)
        tries: list[Answer] = []
        # An answer saved for this employer was given with this form in mind; the profile does not overrule it.
        scoped = ((ans.basis or {}).get("row") or {}).get("scope", "general") != "general"
        if ans.source == "kb" and not scoped:
            label = re.sub(r"^(Education|Employment): ", "", q.label)
            said = self.pa.answer(label, q.kind, job.company, section=f.get("section", ""), source=job.source, use_kb=False)
            if said is not None and self.resolver.plausible(q, said):
                tries.append(replace(said, basis={"source": "profile"}))
        if q.category not in NEVER_LLM and self._last.get("stage") != "llm":
            thought, _ = await asyncio.to_thread(self.resolver.reason, q, job, ans, True)
            if thought is not None:
                tries.append(thought)
        settled = await self._settle(Pending(q.label, f["kind"], opts, "unknown"), f, job, peek)
        if settled is not None:
            tries.append(settled)
        for a in tries:
            if a.value == ans.value and a.source == ans.source:
                continue
            if not self._weigh(a, {**f, "options": opts}, job, repaired=True):
                continue
            entered = await self._enter(page, {**f, "options": f.get("options") or opts}, a)
            if entered is not None:
                self._last = {**self._last, "detail": f"second look: {self._last.get('detail', '')}"[:300]}
                return entered, a
        self._ev, self._conf, self._held, self._chosen, self._ans, self._seen = before
        return None

    async def refill(self, page, job: Job, rep: FillReport, rounds: int = 2) -> list[str]:
        """Enter again what the page has lost since it was filled (a form rebuilt by its own script). Returns the
        required questions that were entered again and are blank even so; empty means the form holds what was entered."""
        entered = {k for k, v in rep.filled.items() if v not in ("", "unchecked")}
        for n in range(rounds + 1):
            if self.stop():
                return []  # cancelled: nothing more is typed, and what is blank no longer matters
            blank = [f for f in await page.evaluate(SCAN_JS)
                     if (f.get("label") or f"field {f['id']}") in entered and not self._already_filled(f)]
            if not any(self._can_read(f) for f in blank):
                return []
            if n == rounds:
                return [f["label"] for f in blank if self._can_read(f) and f.get("required")]
            await settle(page, max_ms=5000)
            more = await self.fill(page, job, blank)
            rep.filled.update(more.filled)
            rep.sources.update(more.sources)
            rep.pending += more.pending
            await settle(page, quiet_ms=300)
            entered = set(more.filled)    # a blank twin of an answered label is not a loss
        return []

    def _can_read(self, f: dict) -> bool:
        return f["kind"] in READ_BACK or f["kind"] == "combobox" and f.get("shape") in self._showing

    def _trace(self, rep: FillReport, f: dict, outcome: str) -> None:
        label = f.get("label") or ""
        stage = self._last.get("stage", "blank")
        if outcome == "pending":
            stage = "human"
        rep.trace.append({"question": label[:500], "qkey": qkey(label), "field_type": f["kind"],
                          "required": int(bool(f.get("required"))), "category": self._last.get("category", ""),
                          "stage": stage if outcome != "blank" else "blank", "outcome": outcome,
                          "detail": self._last.get("detail", "")})

    def _peeker(self, page, f: dict) -> Callable[[], Awaitable[list[str]]]:
        """Reads a field's options on demand: custom dropdowns only render them once opened."""
        cache: list[list[str]] = []

        async def peek() -> list[str]:
            if cache:
                return cache[0]
            opts = _real_options(f.get("options") or [])
            if not opts and f["kind"] == "combobox":
                opts = await self._read_combobox(page, page.locator(sel(f["id"])))
            cache.append(opts)
            return opts
        return peek

    async def _read_combobox(self, page, loc) -> list[str]:
        try:
            await loc.click()
            texts: list[str] = []
            for _ in range(8):
                await page.wait_for_timeout(200)
                opts = await self._options_for(page, loc)
                texts = [t.strip() for t in await opts.all_inner_texts()] if await opts.count() else []
                if texts:
                    break
            await page.keyboard.press("Escape")
            return [t for t in texts if t][:150]
        except Exception:  # noqa: BLE001 - reading options is best effort
            return []

    async def _repair(self, page, f: dict, job: Job, ans: Answer, ctx: list[str],
                      peek: Callable[[], Awaitable[list[str]]]) -> tuple[str, Answer] | None:
        opts = await peek()
        if not opts:
            return None
        q = Question(f.get("label") or "", f["kind"], opts, bool(f.get("required")), f.get("section", ""), ctx,
                     f.get("maxlength"))
        if q.category in NEVER_LLM:
            return None
        better, why = await asyncio.to_thread(self.resolver.reason, q, job, ans, self.autonomous)
        if better is None:
            self._last = {**self._last, "detail": why[:300]}
            return None
        if not self._weigh(better, {**f, "options": opts}, job, repaired=True):
            self._chosen = ", ".join(better.value) if isinstance(better.value, list) else better.value
            return None
        entered = await self._enter(page, {**f, "options": f.get("options") or opts}, better)
        if entered is None:
            return None
        self._mark("llm", q, why)
        return entered, better

    @staticmethod
    async def _relocate(page, f: dict) -> dict | None:
        """Return the field as it exists now. A framework re-render drops our data-ip-id tags; the field is
        then found again by (kind, label), which survive re-rendering."""
        if await page.locator(sel(f["id"])).count():
            return f
        for g in await page.evaluate(SCAN_JS):
            if g["kind"] == f["kind"] and g["label"] == f["label"]:
                return g
        return None

    @staticmethod
    def _already_filled(f: dict) -> bool:
        v = f.get("value")
        if f["kind"] in {"file", "checkbox"}:
            return bool(v) and f["kind"] == "checkbox"
        if f["kind"] == "select":
            return bool(v) and not re.match(r"(?i)^(select|choose|--|please)", str(v)) and v not in ("", "0")
        return bool(v)

    def _wrong_default(self, f: dict) -> bool:
        """The site's own guess at the phone's country ("(+91) India") is not something the person entered."""
        if f["kind"] not in {"select", "combobox"} or not f.get("value") or not re.search(
                r"^\W*(phone |mobile )?(country|dial\w*) (calling )?code", f.get("label") or "", re.I):
            return False
        home = (self.pa.p.personal.address.country or "").lower()
        shown = str(f["value"]).lower()
        if "united states" in home or home in {"us", "usa"}:
            return not re.search(r"united states|\+1\b(?! ?\d)|\busa?\b", shown)
        return bool(home) and home not in shown

    async def _enter(self, page, f: dict, ans: Answer) -> str | None:
        kind = f["kind"]
        if ans.value == ALL_US_LOCATIONS:
            us = [o for o in f.get("options", []) if o and not NON_US_LOCATION.search(o)
                  and not re.match(r"(?i)^(select|choose|--|please)", o)]
            if not us:
                return None
            picked_first = kind != "checkbox_group" and len(us) > 1
            ans = Answer(us if kind == "checkbox_group" else us[0], ans.source)
        else:
            picked_first = False
        loc = page.locator(sel(f["id"]))
        if kind in {"select", "buttons", "radio"}:
            m = match_option(f["options"], ans)
            if m is None or not self._approve(f["options"], m[0], "first" if picked_first else m[1], m[2]):
                return None
            opt = m[0]
        if kind == "file":
            await loc.set_input_files(str(ans.value))
            await settle(page)  # let resume-parsing portals finish re-rendering
            return Path(str(ans.value)).name
        if kind == "checkbox":
            want = str(ans.value) == "true"
            if want:
                await self._check(loc)
            return "checked" if want else "unchecked"
        if kind == "select":
            await loc.select_option(label=opt)
            return opt
        if kind == "buttons":
            await page.locator(sel(f["option_ids"][f["options"].index(opt)])).click()
            return opt
        if kind == "radio":
            idx = f["options"].index(opt)
            await self._check(page.locator(sel(f["option_ids"][idx])))
            return opt
        if kind == "checkbox_group":
            wanted = ans.value if isinstance(ans.value, list) else \
                self._split(f["options"], ans.value) if self._enforcing else [ans.value]
            found = [match_option(f["options"], Answer(w, ans.source, ans.candidates)) for w in wanted]
            hits = [x for x in found if x]
            if not hits:
                return None
            worst = min(hits, key=lambda x: ({"similar": 0, "first": 1, "extra": 2, "contained": 3, "exact": 4}[x[1]], x[2]))
            chosen = list(dict.fromkeys(x[0] for x in hits))
            if not self._approve(f["options"], ", ".join(chosen), worst[1], worst[2], len(hits) < len(wanted)):
                return None
            for opt in chosen:
                await self._check(page.locator(sel(f["option_ids"][f["options"].index(opt)])))
            return ", ".join(chosen)
        if kind == "combobox":
            return await self._combobox(page, loc, ans)
        value = str(ans.value)
        await loc.fill(value)
        return value if len(value) < 120 else value[:117] + "..."

    @staticmethod
    def _split(options: list[str], value: str) -> list[str]:
        """A saved multi-choice answer ("Austin, TX, Seattle, WA") as the options it names, when they account for
        all of it; anything else is one answer."""
        named: list[str] = []
        rest = value
        for o in sorted((o for o in options if o.strip()), key=len, reverse=True):
            if o in rest:
                rest, named = rest.replace(o, "", 1), [*named, o]
        return named if named and not rest.strip(" ,;") else [value]

    @staticmethod
    async def _check(loc) -> None:
        """Tick a radio button or checkbox. Some portals (Lever on some boards) style the input so a direct click
        lands on an overlay and changes nothing: fall back to the option's own <label>, then to setting the
        input and firing the events a framework listens for. Raises if the box still is not ticked."""
        try:
            await loc.check(force=True, timeout=5000)
            return
        except Exception:  # noqa: BLE001 - try the label next
            pass
        await loc.evaluate("e => (e.closest('label') || e).click()")
        if await loc.is_checked():
            return
        await loc.evaluate("""e => { e.checked = true;
                                     e.dispatchEvent(new Event('input', {bubbles: true}));
                                     e.dispatchEvent(new Event('change', {bubbles: true})); }""")
        if not await loc.is_checked():
            raise RuntimeError("the option could not be selected")

    async def _combobox(self, page, loc, ans: Answer) -> str | None:
        """Choose, then look: a page busy redrawing can ignore the click, and what is recorded must be on the form."""
        for _ in range(2):
            opt = await self._choose(page, loc, ans)
            if opt is None or await self._took(page, loc):
                return opt
        return None

    async def _took(self, page, loc) -> bool:
        """False only when dropdowns like this one show their choice and this one shows none."""
        for _ in range(8):
            try:
                shown, shape = await loc.evaluate(SHOWN_JS, timeout=2000)
            except Exception:  # noqa: BLE001 - redrawn meanwhile: refill() looks at the whole form at the end
                return True
            if shown and shape:
                self._showing.add(shape)
            if shown or shape not in self._showing:
                return True
            await page.wait_for_timeout(150)
        return False

    async def _choose(self, page, loc, ans: Answer) -> str | None:
        """React-select style dropdowns: open, read *this* dropdown's options, pick the best match."""
        await loc.click()
        opts, texts = None, []
        for _ in range(8):  # menus often render (or load) a moment after opening
            await page.wait_for_timeout(200)
            opts = await self._options_for(page, loc)
            texts = [t.strip() for t in await opts.all_inner_texts()] if await opts.count() else []
            if texts:
                break
        hit = match_option(texts, ans) if texts and len(texts) <= 60 else None
        if not hit:
            # Long or async lists: type each candidate to filter, then match.
            wanted = ([ans.value] if isinstance(ans.value, str) else list(ans.value)) + (ans.candidates or [])
            for w in dict.fromkeys(str(x) for x in wanted):
                await loc.fill(w[:40])
                await page.wait_for_timeout(900)
                # A search that answers later than that is waited for (a school list took 930 ms on a quiet machine),
                # unless the menu says there is nothing or already shows other choices.
                for tick in range(16):
                    opts = await self._options_for(page, loc)
                    texts = [t.strip() for t in await opts.all_inner_texts()]
                    hit = match_option(texts, ans) if texts else None
                    if hit or (texts and tick >= 5) or (not texts and await self._nothing_found(page, loc)):
                        break
                    await page.wait_for_timeout(200)
                if hit:
                    break
            else:
                await loc.fill("")
        if not hit or not self._approve(texts, *hit):
            await page.keyboard.press("Escape")
            return None
        opt = hit[0]
        assert opts is not None  # an option was chosen, so the menu was read
        await opts.nth(texts.index(opt)).click()
        await page.wait_for_timeout(150)
        return opt

    @staticmethod
    async def _nothing_found(page, loc) -> bool:
        """The dropdown's own menu says the search has no results."""
        lb = await loc.get_attribute("aria-controls") or await loc.get_attribute("aria-owns")
        menu = page.locator(f'[id="{lb}"]' if lb else '[class*="no-options"], [class*="noOptions"], [class*="NoOptions"]')
        try:
            return bool(re.search(r"\bno (options|results|matches)\b|nothing found|not found",
                                  " ".join(await menu.all_inner_texts()), re.I))
        except Exception:  # noqa: BLE001 - the menu is being redrawn: look again
            return False

    @staticmethod
    async def _options_for(page, loc):
        """Options belonging to the dropdown `loc` controls, never other listboxes on the page."""
        lb = await loc.get_attribute("aria-controls") or await loc.get_attribute("aria-owns")
        if lb:
            return page.locator(f'[id="{lb}"] [role=option]')
        iid = await loc.get_attribute("id")
        if iid:
            scoped = page.locator(f'[id^="react-select-{iid}-option"]')
            if await scoped.count():
                return scoped
        return page.locator("[role=option]:visible")


def _infer_section(f: dict, before: list[str]) -> None:
    """Greenhouse education/employment blocks do not always carry a class we recognise; a "Start date year"
    right after "School" / "Degree" belongs to education, after "Company" / "Title" to employment."""
    if f.get("section") or not re.search(r"\b(start|end|from|to) date\b|\b(month|year)\b", f.get("label") or "", re.I):
        return
    for lab in reversed(before):
        if re.search(r"school|degree|discipline|major|university", lab, re.I):
            f["section"] = "education"
            return
        if re.search(r"company|employer|title", lab, re.I):
            f["section"] = "employment"
            return


def _limits(label: str, maxlength: int | None) -> tuple[int, int | None, bool]:
    """Word/character limits stated in the question ("150 words max", "Approx. 200 words") or by the field."""
    words = 150
    if m := re.search(r"(\d{2,4})\s*(?:words?|-word)", label, re.I):
        words = int(m.group(1))
    chars = maxlength
    if m := re.search(r"(\d{2,5})\s*char", label, re.I):
        chars = min(int(m.group(1)), chars or 10**6)
    bullets = bool(re.search(r"bullet", label, re.I))
    return words, chars, bullets
