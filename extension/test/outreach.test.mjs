import assert from "node:assert/strict";
import { test } from "node:test";
import { ago, companyChoices, initialsOf, openGroups, researchLine, runText, selectable } from "../dist/outreachLogic.js";

const NOW = Date.parse("2026-12-06T12:00:00Z");
const msg = (status) => ({ id: 1, channel: "linkedin_note", subject: null, body: "Hi", status, preset_id: 1, edited: false, opened_at: null, sent_at: null, max_chars: 300 });
const rec = (id, message = null) => ({ id, name: `R ${id}`, title: "University Recruiter", reason: "", relevance: 80, source: "research", linkedin_url: `https://www.linkedin.com/in/r${id}`, confidence: "verified", headline: null, location: null, focus: "university", doubts: null, checks: [], evidence: [], message });
const research = { started_at: "2026-12-06T08:00:00Z", seconds: 41.4, searches: 11, cost_usd: 0.523, kept: 2, candidates: 3, dropped: [], notes: null };
const group = (company, recruiters, r = null) => ({ company, applied: false, job: null, recruiters, research: r });
const co = (company, applied = false) => ({ company, applied, jobs: 1, job: { title: "Intern" }, contacts: 0, sent: 0 });

test("research line says what was checked, how long and what it cost", () => {
  assert.equal(researchLine(research, NOW), "2 of 3 passed verification · 11 searches · 41s · $0.52 · today");
  assert.equal(researchLine(null, NOW), "");
  assert.equal(ago("2026-12-05T10:00:00Z", NOW), "yesterday");
  assert.equal(ago("2026-11-26T12:00:00Z", NOW), "10 days ago");
});

test("company picker matches history and offers to add any other company", () => {
  const all = [co("NVIDIA", true), co("Garmin"), co("Texas Instruments")];
  assert.deepEqual(companyChoices(all, "", []).rows.map((c) => c.company), ["NVIDIA", "Garmin", "Texas Instruments"]);
  assert.equal(companyChoices(all, "", []).add, null);
  const r = companyChoices(all, "gar", []);
  assert.deepEqual(r.rows.map((c) => c.company), ["Garmin"]);
  assert.equal(r.add, "gar");
  assert.equal(companyChoices(all, "garmin", []).add, null); // exact match: nothing to add
  assert.equal(companyChoices(all, " Lightmatter ", []).add, "Lightmatter");
  assert.equal(companyChoices(all, "lightmatter", ["Lightmatter"]).add, null); // already added
  assert.equal(companyChoices(all, "", [], 2).rows.length, 2);
});

test("only recruiters without a message can be picked, so nobody is written to twice", () => {
  const g = [group("A", [rec(1), rec(2, msg("draft")), rec(3, msg("sent"))]), group("B", [rec(4)])];
  assert.deepEqual([...selectable(g)].sort(), [1, 4]);
});

test("cards show while someone is left to write to, or a company came up empty", () => {
  const done = group("Done", [rec(1, msg("sent"))]);
  const draft = group("Draft", [rec(2, msg("draft"))]);
  const fresh = group("Fresh", [rec(3)]);
  const empty = group("Empty", [], research);
  const never = group("Never", []);
  assert.deepEqual(openGroups([done, draft, fresh, empty, never]).map((g) => g.company), ["Draft", "Fresh", "Empty"]);
});

test("run status and initials", () => {
  assert.equal(runText({ active: true, done: 1, total: 3, researching: ["NVIDIA", "Garmin"] }), "Researching NVIDIA, Garmin · 1 of 3 done");
  assert.equal(runText({ active: true, current: "TI" }), "Researching TI · 0 of 0 done");
  assert.equal(initialsOf("Ada  Lovelace"), "AL");
  assert.equal(initialsOf("Cher"), "C");
});
