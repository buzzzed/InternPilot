import assert from "node:assert/strict";
import { test } from "node:test";
import { autoSubmitText, badge, CANCELLABLE, cancelText, diff, initials, needsText, pathFor, PICKABLE, postingFromUrl, progressText, queuedText, sessionDoneText, statusLabel, statusText, verifyButton } from "../dist/logic.js";

const base = () => ({
  agent_alive: true, mode: "running", activity: "idle", live: false, dry_run: true, available: 12,
  attention: { count: 0, items: [] },
  batch: { total: 0, done: 0, active: 0, submitted: 0, filled: 0, needs_you: 0, failed: 0, started: null },
  last_discovery: null, dashboard: "http://127.0.0.1:8765",
});
const item = (job_id, kind = "verification") => ({ job_id, kind, company: "Acme", title: "Firmware Intern", detail: "security check" });

test("badge shows how many applications need a person, and off when disconnected", () => {
  assert.equal(badge(null).text, "off");
  assert.equal(badge({ ...base(), agent_alive: false }).text, "off");
  assert.equal(badge(base()).text, "");
  assert.equal(badge({ ...base(), attention: { count: 3, items: [] } }).text, "3");
  assert.equal(badge({ ...base(), attention: { count: 120, items: [] } }).text, "99+");
});

test("badge text meets WCAG AA contrast on its background", () => {
  const lum = (hex) => {
    const [r, g, b] = [1, 3, 5].map((i) => parseInt(hex.slice(i, i + 2), 16) / 255).map((c) => (c <= 0.03928 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4));
    return 0.2126 * r + 0.7152 * g + 0.0722 * b;
  };
  const ratio = (a, b) => { const [hi, lo] = [lum(a), lum(b)].sort((x, y) => y - x); return (hi + 0.05) / (lo + 0.05); };
  for (const b of [badge(null), badge(base()), badge({ ...base(), attention: { count: 3, items: [] } })]) {
    assert.ok(ratio(b.color, b.ink) >= 4.5, `${b.ink} on ${b.color}`);
  }
});

test("first poll only records; later polls notify each new item once", () => {
  let s = { ...base(), attention: { count: 1, items: [item("a")] } };
  let r = diff(s, { seen: null, batchNotified: null });
  assert.equal(r.notes.length, 0);
  s = { ...base(), attention: { count: 2, items: [item("a"), item("b", "questions")] } };
  r = diff(s, r.mem);
  assert.deepEqual(r.notes.map((n) => n.title), ["Questions need your answers"]);
  assert.equal(r.notes[0].path, "/attention?job=b");
  assert.equal(diff(s, r.mem).notes.length, 0); // same state: nothing new
});

test("a resolved item that comes back is news again", () => {
  let r = diff({ ...base(), attention: { count: 1, items: [item("a")] } }, { seen: [], batchNotified: null });
  assert.equal(r.notes.length, 1);
  r = diff(base(), r.mem);
  r = diff({ ...base(), attention: { count: 1, items: [item("a")] } }, r.mem);
  assert.equal(r.notes.length, 1);
});

test("batch completion is announced once and links to Applications", () => {
  const done = { ...base(), batch: { total: 3, done: 3, active: 0, submitted: 0, filled: 2, needs_you: 1, failed: 0, started: 99 } };
  let r = diff(done, { seen: [], batchNotified: null });
  assert.equal(r.notes.length, 1);
  assert.equal(r.notes[0].title, "Batch complete");
  assert.match(r.notes[0].message, /2 filled \(not submitted\), 1 need you/);
  assert.equal(pathFor(r.notes[0].id), "/applications");
  r = diff(done, r.mem);
  assert.equal(r.notes.length, 0);
  const running = { ...base(), batch: { ...done.batch, done: 1, active: 2, started: 100 } };
  assert.equal(diff(running, r.mem).notes.length, 0);
});

test("notification ids carry their destination", () => {
  assert.equal(pathFor("ip|verification:abc-123"), "/attention?job=abc-123");
  assert.equal(pathFor("ip|batch:1700000000"), "/applications");
});

test("status and progress read plainly", () => {
  assert.equal(statusText(null).label, "Not connected");
  assert.equal(statusText({ ...base(), mode: "paused" }).label, "Paused");
  assert.equal(statusText(base()).label, "Running · dry run");
  assert.equal(progressText({ ...base(), batch: { ...base().batch, total: 5, done: 2, active: 3 } }), "Applying · 2 of 5 done");
  assert.equal(progressText({ ...base(), activity: "discovering" }), "Looking for internships…");
  assert.equal(progressText(base()), "Idle");
});

test("side panel offers Add only on employer postings the backend can import", () => {
  assert.deepEqual(postingFromUrl("https://job-boards.greenhouse.io/acme/jobs/4242?gh_src=runway"), { ats: "greenhouse", supported: true });
  assert.deepEqual(postingFromUrl("https://boards.greenhouse.io/embed/job_app?for=acme&token=4242"), { ats: "greenhouse", supported: true });
  assert.deepEqual(postingFromUrl("https://jobs.lever.co/acme/0f1e-22/apply"), { ats: "lever", supported: true });
  assert.deepEqual(postingFromUrl("https://jobs.ashbyhq.com/acme/9a8b-77"), { ats: "ashby", supported: true });
  assert.deepEqual(postingFromUrl("https://acme.wd5.myworkdayjobs.com/careers/job/x"), { ats: "workday", supported: false });
  for (const u of [undefined, "", "not a url", "https://app.joinrunway.io/jobs/1", "https://job-boards.greenhouse.io/acme",
    "https://jobs.lever.co/acme", "javascript:alert(1)", "chrome://extensions"]) {
    assert.equal(postingFromUrl(u), null, String(u));
  }
});

test("initials, status words and the queued message", () => {
  assert.equal(initials("Palantir Technologies"), "PT");
  assert.equal(initials("anduril"), "An");
  assert.equal(initials(""), "?");
  assert.equal(statusLabel("dry_run_ok").label, "Filled · not submitted");
  assert.notEqual(statusLabel("dry_run_ok").tone, statusLabel("submitted").tone);
  assert.equal(statusLabel("something_new").label, "something new");
  assert.ok(PICKABLE.has("queued_review") && !PICKABLE.has("submitted") && !PICKABLE.has("needs_input"));
  assert.equal(queuedText({ count: 3, excluded: {}, agent_alive: true, live: false }), "Queued 3 applications · dry run: forms are filled, never submitted");
  assert.equal(queuedText({ count: 1, excluded: {}, agent_alive: false, live: true }), "Queued 1 application · Auto Submit on · start the agent to begin");
  assert.equal(queuedText({ count: 0, excluded: { submitted: 2 }, agent_alive: true, live: false }), "Nothing to queue: 2 already applied to or waiting on you");
  assert.equal(queuedText({ count: 7, already_queued: 2, excluded: {}, agent_alive: true, live: true }), "Queued 5 applications · Auto Submit on");
  assert.equal(queuedText({ count: 2, already_queued: 2, excluded: {}, agent_alive: true, live: true }), "Already queued");
});

test("auto submit switch caption", () => {
  assert.equal(autoSubmitText(null).disabled, true);
  assert.deepEqual(autoSubmitText({ ...base(), live: true }).on, true);
  assert.match(autoSubmitText(base()).sub, /dry run/);
  assert.match(autoSubmitText({ ...base(), blocked: ["no successful dry run in the last 14 days"] }).sub, /first: no successful dry run/);
  assert.equal(autoSubmitText({ ...base(), forced_dry_run: true }).disabled, true);
});

test("employer emails notify once each and open Needs Attention", () => {
  const email = (id) => ({ job_id: "", kind: "email", email_id: id, company: "Acme", title: "", detail: "Interview invitation: Next steps" });
  let r = diff({ ...base(), attention: { count: 1, items: [] } }, { seen: [], batchNotified: null });
  r = diff({ ...base(), attention: { count: 2, items: [email(1), email(2)] } }, r.mem);
  assert.equal(r.notes.length, 2);
  assert.equal(r.notes[0].title, "Email from an employer");
  assert.equal(r.notes[0].path, "/attention");
  assert.equal(r.notes[0].message, "Acme\nInterview invitation: Next steps");
  assert.equal(pathFor(r.notes[1].id), "/attention");
  r = diff({ ...base(), attention: { count: 2, items: [email(1), email(2)] } }, r.mem);
  assert.equal(r.notes.length, 0);
});

const need = (o = {}) => ({ job_id: "j1", company: "Clera", title: "Product Engineer Intern", kind: "verification",
  challenge: "reCAPTCHA image challenge", stage: "after_submit", filled: 14, detail: "", code: null, ...o });
const needs = (o = {}) => ({ items: [need()], session: null, agent_alive: true, live: true, last: null, ...o });

test("Needs you says what is waiting, in plain words", () => {
  assert.equal(needsText(need()), "14 fields filled · reCAPTCHA image challenge at Submit");
  assert.equal(needsText(need({ stage: "expected" })), "14 fields filled · this site asks for a CAPTCHA at Submit");
  assert.equal(needsText(need({ challenge: "emailed security code" })), "14 fields filled · type the emailed code and it submits");
  assert.match(needsText(need({ kind: "sign_in" })), /^Sign in once/);
});

test("Verify is one window at a time, and only while the agent runs", () => {
  assert.deepEqual(verifyButton(need(), needs()), { label: "Verify", disabled: false, open: false });
  assert.deepEqual(verifyButton(need(), needs({ session: "j1" })), { label: "Open in window", disabled: true, open: true });
  assert.equal(verifyButton(need(), needs({ session: "other" })).disabled, true);
  assert.equal(verifyButton(need(), needs({ agent_alive: false })).disabled, true);
  assert.equal(verifyButton(need({ kind: "sign_in" }), needs()).label, "Sign in");
});

test("a closed verification window reports how it ended", () => {
  const last = (status) => ({ job_id: "j1", company: "Clera", title: "Intern", status, at: 1 });
  assert.deepEqual(sessionDoneText(last("submitted")), { text: "Submitted and confirmed: Clera, Intern", error: false });
  assert.equal(sessionDoneText(last("needs_human")).error, true);
  assert.match(sessionDoneText(last("submit_uncertain")).text, /no confirmation/);
});

test("Cancel is offered only before Submit, and says when it was too late", () => {
  const none = { cancelled: [], stopping: [], too_late: [], not_active: [] };
  assert.deepEqual([...CANCELLABLE].filter((s) => PICKABLE.has(s)), []); // a row offers Apply or Cancel, never both
  assert.ok(!CANCELLABLE.has("submitted") && !CANCELLABLE.has("submit_uncertain"));
  assert.match(cancelText({ ...none, cancelled: ["a"] }).text, /Nothing was submitted/);
  assert.match(cancelText({ ...none, stopping: ["a"] }).text, /won't be submitted/);
  assert.deepEqual(cancelText({ ...none, too_late: ["a"] }), { text: "Too late to cancel: Submit was already clicked.", error: true });
});
