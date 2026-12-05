import assert from "node:assert/strict";
import { test } from "node:test";
import { badge, diff, pathFor, progressText, statusText } from "../dist/logic.js";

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
