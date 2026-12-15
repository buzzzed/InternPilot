import { useQueryClient } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import { useSearchParams } from "react-router-dom";
import { ApiError, post } from "../api/client";
import { useProfile } from "../api/queries";
import type {
  CheckItem, Education, Experience, Personal, Preferences, Profile, ProfileDoc, Project, SelfIdItem, SelfIdPolicy,
  StatedFact, WorkAuth, Writing,
} from "../api/types";
import { PageHeader } from "../components/kit";
import { Button, cx, ErrorState, Loading } from "../components/ui";
import {
  AddButton, Area, Card, Field, Grid, Lines, ListText, Note, Pick, SaveBadge, Section, Text, useAutosave, YesNo,
} from "./profile/fields";
import { ResumeSection } from "./profile/ResumeSection";
import { SavedAnswers } from "./profile/SavedAnswers";

// ------------------------------------------------------------------ personal
function PersonalForm({ init }: { init: Personal }) {
  const { draft: p, update, state, error } = useAutosave<Personal>("personal", init);
  const set = (patch: Partial<Personal>) => update((d) => ({ ...d, ...patch }));
  const addr = (patch: Partial<Personal["address"]>) => update((d) => ({ ...d, address: { ...d.address, ...patch } }));
  const link = (k: string, v: string) => update((d) => ({ ...d, links: { ...d.links, [k]: v } }));
  return (
    <div className="space-y-5">
      <div className="flex justify-end"><SaveBadge state={state} error={error} /></div>
      <Grid>
        <Field label="Legal first name"><Text value={p.first_name} onChange={(v) => set({ first_name: v })} /></Field>
        <Field label="Legal last name"><Text value={p.last_name} onChange={(v) => set({ last_name: v })} /></Field>
        <Field label="Middle name"><Text value={p.middle_name} onChange={(v) => set({ middle_name: v })} /></Field>
        <Field label="Preferred name" hint="Used where a form asks for it."><Text value={p.preferred_name} onChange={(v) => set({ preferred_name: v })} /></Field>
        <Field label="Email"><Text type="email" value={p.email} onChange={(v) => set({ email: v })} /></Field>
        <Field label="Phone"><Text type="tel" value={p.phone} onChange={(v) => set({ phone: v })} /></Field>
        <Field label="Street address" wide><Text value={p.address.street} onChange={(v) => addr({ street: v })} /></Field>
        <Field label="City"><Text value={p.address.city} onChange={(v) => addr({ city: v })} /></Field>
        <Field label="State"><Text value={p.address.state} onChange={(v) => addr({ state: v })} placeholder="California" /></Field>
        <Field label="State abbreviation"><Text value={p.address.state_abbr} onChange={(v) => addr({ state_abbr: v.toUpperCase().slice(0, 2) })} placeholder="CA" /></Field>
        <Field label="ZIP code"><Text value={p.address.zip} onChange={(v) => addr({ zip: v })} /></Field>
        <Field label="Country"><Text value={p.address.country} onChange={(v) => addr({ country: v })} /></Field>
        <Field label="LinkedIn URL"><Text value={p.links.linkedin ?? ""} onChange={(v) => link("linkedin", v)} placeholder="https://linkedin.com/in/…" /></Field>
        <Field label="GitHub URL"><Text value={p.links.github ?? ""} onChange={(v) => link("github", v)} placeholder="https://github.com/…" /></Field>
        <Field label="Portfolio or website"><Text value={p.links.portfolio ?? ""} onChange={(v) => link("portfolio", v)} /></Field>
      </Grid>
      <div>
        <div className="mb-2 text-[12px] text-ink-2">Spoken languages</div>
        <div className="space-y-2">
          {p.languages.map((l, i) => (
            <div key={i} className="flex gap-2">
              <Text label="Language" value={l.name} onChange={(v) => set({ languages: p.languages.map((x, j) => (j === i ? { ...x, name: v } : x)) })} />
              <Pick label="Proficiency" value={l.proficiency} onChange={(v) => set({ languages: p.languages.map((x, j) => (j === i ? { ...x, proficiency: v } : x)) })}
                options={[["", "Proficiency…"], ["native", "Native"], ["fluent", "Fluent"], ["professional", "Professional"], ["conversational", "Conversational"], ["basic", "Basic"]]} />
              <Button size="sm" variant="ghost" onClick={() => set({ languages: p.languages.filter((_, j) => j !== i) })}>Remove</Button>
            </div>
          ))}
          <AddButton onClick={() => set({ languages: [...p.languages, { name: "", proficiency: "" }] })}>Add a language</AddButton>
        </div>
      </div>
    </div>
  );
}

// ------------------------------------------------------------------ education
const BLANK_EDU: Education = {
  school: "", degree: "", major: "", minor: "", concentration: "", start: "", end: "", grad_month: "", grad_year: null,
  status: "", standing: "", gpa: null, gpa_scale: "", gpa_status: "", current: false, honors: [], notes: [], coursework: [],
};
const MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December"];

function EducationForm({ init }: { init: Education[] }) {
  const { draft, update, state, error } = useAutosave<Education[]>("education", init);
  const set = (i: number, patch: Partial<Education>) => update((d) => d.map((e, j) => (j === i ? { ...e, ...patch } : e)));
  const makeCurrent = (i: number) => update((d) => d.map((e, j) => ({ ...e, current: j === i })));
  return (
    <div className="space-y-4">
      <div className="flex items-center justify-between">
        <Note>One entry per school. A transfer school keeps its own record and GPA: a GPA is never moved from one school to another.</Note>
        <SaveBadge state={state} error={error} />
      </div>
      {draft.map((e, i) => {
        const gpaMode = e.gpa_status || (e.gpa ? "" : "unset");
        return (
          <Card key={i} onRemove={() => update((d) => d.filter((_, j) => j !== i))} removeLabel={`Remove ${e.school || "school"}`}>
            <div className="mb-3 flex items-center gap-3">
              <label className="flex items-center gap-2 text-[12.5px] text-ink-2">
                <input type="radio" name="current-school" checked={e.current} onChange={() => makeCurrent(i)} /> Current school
              </label>
            </div>
            <Grid>
              <Field label="School" wide><Text value={e.school} onChange={(v) => set(i, { school: v })} /></Field>
              <Field label="Degree"><Text value={e.degree} onChange={(v) => set(i, { degree: v })} placeholder="B.S." /></Field>
              <Field label="Major"><Text value={e.major} onChange={(v) => set(i, { major: v })} /></Field>
              <Field label="Minor"><Text value={e.minor} onChange={(v) => set(i, { minor: v })} /></Field>
              <Field label="Concentration"><Text value={e.concentration} onChange={(v) => set(i, { concentration: v })} /></Field>
              <Field label="Started"><Text value={e.start} onChange={(v) => set(i, { start: v })} placeholder="Aug 2025" /></Field>
              <Field label={e.current ? "Graduation date" : "Graduation or transfer date"}><Text value={e.end} onChange={(v) => set(i, { end: v })} placeholder="May 2029" /></Field>
              <Field label="Enrollment status">
                <Pick value={e.status} onChange={(v) => set(i, { status: v })}
                  options={[["", "Not set"], ["enrolled", "Currently enrolled"], ["transferred", "Transferred out"], ["graduated", "Graduated"], ["withdrawn", "Withdrawn"]]} />
              </Field>
              {e.current && (
                <Field label="Expected graduation">
                  <div className="flex gap-2">
                    <Pick label="Month" value={e.grad_month} onChange={(v) => set(i, { grad_month: v })} options={[["", "Month"], ...MONTHS.map((m) => [m, m] as [string, string])]} />
                    <Text label="Year" value={e.grad_year ? String(e.grad_year) : ""} onChange={(v) => set(i, { grad_year: /^\d{4}$/.test(v) ? Number(v) : null })} placeholder="2029" />
                  </div>
                </Field>
              )}
              <Field label="GPA" hint={gpaMode === "not_established" ? "Applications answer N/A or \"not yet established\" for this school." : undefined}>
                <div className="flex gap-2">
                  <Pick label="GPA status" value={gpaMode} onChange={(v) => set(i, v === "" ? { gpa_status: "" } : { gpa_status: v === "unset" ? "" : v, gpa: v === "unset" ? e.gpa : null })}
                    options={[["unset", "Not set"], ["", "I have a GPA"], ["not_established", "Not yet established"], ["prefer_not", "Prefer not to share"]]} />
                  {(gpaMode === "" || (gpaMode === "unset" && e.gpa)) && (
                    <>
                      <Text label="GPA value" value={e.gpa ?? ""} onChange={(v) => set(i, { gpa: v || null, gpa_status: "" })} placeholder="3.85" />
                      <Text label="GPA scale" value={e.gpa_scale} onChange={(v) => set(i, { gpa_scale: v })} placeholder="4.0" />
                    </>
                  )}
                </div>
              </Field>
              <Field label="Academic standing"><Text value={e.standing} onChange={(v) => set(i, { standing: v })} placeholder="Good standing" /></Field>
              <Field label="Honors and awards" wide><ListText value={e.honors} onChange={(v) => set(i, { honors: v })} placeholder="Dean's List, …" /></Field>
              <Field label="Relevant coursework" wide><ListText value={e.coursework} onChange={(v) => set(i, { coursework: v })} placeholder="Digital Design, Data Structures, …" /></Field>
            </Grid>
          </Card>
        );
      })}
      <AddButton onClick={() => update((d) => [...d, { ...BLANK_EDU, current: d.length === 0 }])}>Add a school</AddButton>
    </div>
  );
}

// ------------------------------------------------------------------ experience, projects, skills
const BLANK_EXP: Experience = { title: "", company: "", employment_type: "", location: "", start: "", end: "", current: false, bullets: [], reason_for_leaving: "" };
const BLANK_PROJ: Project = { name: "", tech: [], dates: "", url: "", bullets: [], source: "" };

function ExperienceForm({ init }: { init: Experience[] }) {
  const { draft, update, state, error } = useAutosave<Experience[]>("experience", init);
  const set = (i: number, patch: Partial<Experience>) => update((d) => d.map((e, j) => (j === i ? { ...e, ...patch } : e)));
  return (
    <div className="space-y-3">
      <div className="flex items-center justify-between"><div className="text-[13px] text-ink">Experience</div><SaveBadge state={state} error={error} /></div>
      {draft.map((e, i) => (
        <Card key={i} onRemove={() => update((d) => d.filter((_, j) => j !== i))} removeLabel="Remove this position">
          <Grid>
            <Field label="Job title"><Text value={e.title} onChange={(v) => set(i, { title: v })} /></Field>
            <Field label="Employer"><Text value={e.company} onChange={(v) => set(i, { company: v })} /></Field>
            <Field label="Type">
              <Pick value={e.employment_type} onChange={(v) => set(i, { employment_type: v })}
                options={[["", "Not set"], ["internship", "Internship"], ["co-op", "Co-op"], ["part-time", "Part-time"], ["full-time", "Full-time"], ["research", "Research"], ["leadership", "Leadership"], ["volunteer", "Volunteer"]]} />
            </Field>
            <Field label="Location"><Text value={e.location} onChange={(v) => set(i, { location: v })} /></Field>
            <Field label="Start"><Text value={e.start} onChange={(v) => set(i, { start: v })} placeholder="May 2025" /></Field>
            <Field label="End">
              <div className="flex items-center gap-3">
                <Text value={e.current ? "" : e.end} onChange={(v) => set(i, { end: v })} placeholder={e.current ? "Present" : "Aug 2025"} />
                <label className="flex shrink-0 items-center gap-1.5 text-[12.5px] text-ink-2"><input type="checkbox" checked={e.current} onChange={(x) => set(i, { current: x.target.checked, end: x.target.checked ? "Present" : e.end })} /> Current</label>
              </div>
            </Field>
            <Field label="What you did (one per line)" wide><Lines value={e.bullets} onChange={(v) => set(i, { bullets: v })} rows={3} /></Field>
            <Field label="Reason for leaving (optional)" hint="Only used if an application asks and you've filled it in." wide>
              <Text value={e.reason_for_leaving} onChange={(v) => set(i, { reason_for_leaving: v })} placeholder="Internship ended" />
            </Field>
          </Grid>
        </Card>
      ))}
      <AddButton onClick={() => update((d) => [...d, { ...BLANK_EXP }])}>Add a position</AddButton>
    </div>
  );
}

function ProjectsForm({ init }: { init: Project[] }) {
  const { draft, update, state, error } = useAutosave<Project[]>("projects", init);
  const set = (i: number, patch: Partial<Project>) => update((d) => d.map((e, j) => (j === i ? { ...e, ...patch } : e)));
  return (
    <div className="space-y-3">
      <div className="flex items-center justify-between"><div className="text-[13px] text-ink">Projects</div><SaveBadge state={state} error={error} /></div>
      {draft.map((p, i) => (
        <Card key={i} onRemove={() => update((d) => d.filter((_, j) => j !== i))} removeLabel="Remove this project">
          <Grid>
            <Field label="Name"><Text value={p.name} onChange={(v) => set(i, { name: v })} /></Field>
            <Field label="Dates"><Text value={p.dates} onChange={(v) => set(i, { dates: v })} /></Field>
            <Field label="Technologies"><ListText value={p.tech} onChange={(v) => set(i, { tech: v })} placeholder="Python, Verilog, …" /></Field>
            <Field label="Link"><Text value={p.url} onChange={(v) => set(i, { url: v })} /></Field>
            <Field label="Details (one per line)" wide><Lines value={p.bullets} onChange={(v) => set(i, { bullets: v })} rows={3} /></Field>
          </Grid>
          {p.source && <div className="mt-2 text-[11.5px] text-ink-3">Source: {p.source} (not on your resume)</div>}
        </Card>
      ))}
      <AddButton onClick={() => update((d) => [...d, { ...BLANK_PROJ }])}>Add a project</AddButton>
    </div>
  );
}

function SkillsForm({ init }: { init: Record<string, string[]> }) {
  const { draft, update, state, error } = useAutosave<Record<string, string[]>>("skills", init);
  const [rows, setRows] = useState(() => Object.entries(draft));
  const push = (r: Array<[string, string[]]>) => { setRows(r); update(Object.fromEntries(r.filter(([k]) => k.trim()).map(([k, v]) => [k.trim().toLowerCase().replace(/\s+/g, "_"), v]))); };
  return (
    <div className="space-y-2">
      <div className="flex items-center justify-between"><div className="text-[13px] text-ink">Technical skills</div><SaveBadge state={state} error={error} /></div>
      {rows.map(([k, v], i) => (
        <div key={i} className="grid grid-cols-[170px_1fr_auto] items-center gap-2">
          <Text label="Skill group" value={k.replace(/_/g, " ")} onChange={(nk) => push(rows.map((r, j) => (j === i ? [nk, r[1]] : r)))} />
          <ListText label={`${k} skills`} value={v} onChange={(nv) => push(rows.map((r, j) => (j === i ? [r[0], nv] : r)))} />
          <Button size="sm" variant="ghost" onClick={() => push(rows.filter((_, j) => j !== i))}>Remove</Button>
        </div>
      ))}
      <AddButton onClick={() => setRows((r) => [...r, ["", []]])}>Add a skill group</AddButton>
    </div>
  );
}

function SimpleList({ section, label, init, placeholder }: { section: string; label: string; init: string[]; placeholder: string }) {
  const { draft, update, state, error } = useAutosave<string[]>(section, init);
  return (
    <Field label={label} hint={<SaveBadge state={state} error={error} />}>
      <Lines value={draft} onChange={update} rows={2} placeholder={placeholder} />
    </Field>
  );
}

function FactsForm({ init }: { init: StatedFact[] }) {
  const { draft, update, state, error } = useAutosave<{ facts: StatedFact[] }>("facts", { facts: init }, 700, "/api/profile/facts");
  const set = (i: number, patch: Partial<StatedFact>) => update((d) => ({ facts: d.facts.map((f, j) => (j === i ? { ...f, ...patch } : f)) }));
  return (
    <div className="space-y-2">
      <div className="flex items-center justify-between">
        <div><div className="text-[13px] text-ink">Other things you've told InternPilot</div>
          <div className="text-[12px] text-ink-3">Facts the resume doesn't cover. The agent may state these on applications.</div></div>
        <SaveBadge state={state} error={error} />
      </div>
      {draft.facts.map((f, i) => (
        <div key={i} className="grid grid-cols-[170px_1fr_auto] items-start gap-2">
          <Text label="Topic" value={f.topic} onChange={(v) => set(i, { topic: v })} />
          <Area label="Fact" value={f.text} onChange={(v) => set(i, { text: v })} rows={2} />
          <Button size="sm" variant="ghost" onClick={() => update((d) => ({ facts: d.facts.filter((_, j) => j !== i) }))}>Remove</Button>
        </div>
      ))}
      <AddButton onClick={() => update((d) => ({ facts: [...d.facts, { topic: "other", text: "", source: "user" }] }))}>Add a fact</AddButton>
    </div>
  );
}

// ------------------------------------------------------------------ work authorization
function WorkAuthForm({ init }: { init: WorkAuth }) {
  const { draft: w, update, state, error } = useAutosave<WorkAuth>("work_authorization", init);
  const set = (patch: Partial<WorkAuth>) => update((d) => ({ ...d, ...patch }));
  const row = (label: string, k: keyof WorkAuth, hint?: string) => (
    <div className="flex flex-wrap items-center justify-between gap-3 py-2.5">
      <div><div className="text-[13px] text-ink">{label}</div>{hint && <div className="text-[11.5px] text-ink-3">{hint}</div>}</div>
      <YesNo label={label} value={w[k] as boolean | null} onChange={(v) => set({ [k]: v } as Partial<WorkAuth>)} />
    </div>
  );
  return (
    <div>
      <div className="flex items-start justify-between gap-4">
        <Note>Only what you tell InternPilot here is used: none of it is ever guessed from your resume, name, address or school. It's stored encrypted, answered on forms locally, and never used to rank internships.</Note>
        <SaveBadge state={state} error={error} />
      </div>
      <div className="divide-y divide-line">
        {row("Authorized to work in the United States?", "authorized_us")}
        {row("Need visa sponsorship now?", "needs_sponsorship")}
        {row("Will you need visa sponsorship in the future?", "needs_sponsorship_future")}
        {row("U.S. citizen?", "us_citizen", "Optional. Used only for questions that ask about citizenship (for example export-control roles).")}
        {row("At least 18 years old?", "over_18")}
        {row("Hold an active security clearance?", "has_clearance")}
        {w.has_clearance && <div className="py-2.5"><Field label="Clearance level"><Text value={w.clearance_level} onChange={(v) => set({ clearance_level: v })} /></Field></div>}
        {row("Willing to obtain a security clearance?", "willing_to_obtain_clearance")}
        {row("Willing to relocate for an internship?", "willing_to_relocate")}
        {row("Willing to work on-site?", "willing_onsite")}
      </div>
      <div className="mt-3 grid gap-4 sm:grid-cols-2">
        <Field label="Work authorization status (optional)" hint="As you'd describe it, e.g. U.S. citizen, permanent resident.">
          <Text value={w.status} onChange={(v) => set({ status: v })} />
        </Field>
        <Field label="Countries where you're authorized to work"><ListText value={w.countries} onChange={(v) => set({ countries: v })} placeholder="United States" /></Field>
      </div>
    </div>
  );
}

// ------------------------------------------------------------------ voluntary self-identification
const SELF_ID: Array<{ id: string; label: string; options: Array<[string, string]> | "text" | "bool"; yes?: string; no?: string }> = [
  { id: "gender", label: "Gender", options: [["Male", "Male / Man"], ["Female", "Female / Woman"], ["Non-binary", "Non-binary"]] },
  { id: "race", label: "Race", options: [["American Indian or Alaska Native", "American Indian or Alaska Native"], ["Asian", "Asian"],
    ["Black or African American", "Black or African American"], ["Native Hawaiian or Other Pacific Islander", "Native Hawaiian or Other Pacific Islander"],
    ["White", "White"], ["Two or More Races", "Two or more races"]] },
  { id: "hispanic_latino", label: "Hispanic or Latino", options: "bool", yes: "Yes", no: "No" },
  { id: "veteran", label: "Protected veteran", options: "bool", yes: "I identify as a protected veteran", no: "I am not a protected veteran" },
  { id: "disability", label: "Disability", options: "bool", yes: "Yes, I have a disability (or had one)", no: "No, I don't have a disability" },
  { id: "pronouns", label: "Pronouns", options: "text" },
];

function SelfIdForm({ init }: { init: Partial<Record<string, SelfIdItem>> }) {
  const { draft, update, state, error } = useAutosave<Partial<Record<string, SelfIdItem>>>("self_id", init);
  const setItem = (id: string, item: SelfIdItem | null) => update((d) => {
    const n = { ...d };
    if (item) n[id] = item; else delete n[id];
    return n;
  });
  return (
    <div>
      <div className="flex items-start justify-between gap-4">
        <Note>
          Optional and private. These are used only to answer the matching voluntary question on an application, and only the way you choose below.
          They are never used to rank internships, research recruiters or write anything, are stored encrypted, and are never sent to an AI model.
          Anything you leave as "Not provided" is answered with the form's decline option. Nothing is assumed.
        </Note>
        <SaveBadge state={state} error={error} />
      </div>
      <div className="divide-y divide-line">
        {SELF_ID.map((q) => {
          const it = draft[q.id];
          const policy: SelfIdPolicy | "none" = it?.policy ?? "none";
          return (
            <div key={q.id} className="flex flex-wrap items-center gap-3 py-3">
              <div className="w-40 text-[13px] text-ink">{q.label}</div>
              <Pick label={`${q.label}: how to answer`} value={policy}
                onChange={(v) => setItem(q.id, v === "none" ? null : { policy: v as SelfIdPolicy, value: v === "answer" ? (it?.value ?? (q.options === "bool" ? false : "")) : null })}
                options={[["none", "Not provided (decline)"], ["answer", "Use my answer"], ["decline", "Always decline"], ["ask", "Ask me each time"]]} />
              {policy === "answer" && (q.options === "text" ? (
                <Text label={q.label} value={String(it?.value ?? "")} onChange={(v) => setItem(q.id, { policy: "answer", value: v })} placeholder="she/her" />
              ) : q.options === "bool" ? (
                <Pick label={q.label} value={it?.value === true ? "yes" : it?.value === false ? "no" : ""} onChange={(v) => setItem(q.id, { policy: "answer", value: v === "yes" })}
                  options={[["", "Choose…"], ["no", q.no!], ["yes", q.yes!]]} />
              ) : (
                <Pick label={q.label} value={String(it?.value ?? "")} onChange={(v) => setItem(q.id, { policy: "answer", value: v })} options={[["", "Choose…"], ...q.options]} />
              ))}
            </div>
          );
        })}
      </div>
    </div>
  );
}

// ------------------------------------------------------------------ career preferences
// Interest areas by field (keys match knowledge/engineering.yaml). Pick any, from any field; or type your own.
const ROLE_GROUPS: Array<[string, Array<[string, string]>]> = [
  ["Software & computing", [["swe", "Software engineering"], ["backend", "Backend"], ["full_stack", "Full stack"], ["mobile", "Mobile"],
    ["ai_ml", "AI and ML"], ["data", "Data"], ["security", "Security"], ["cloud", "Cloud"], ["infrastructure", "Infrastructure"],
    ["systems", "Systems"], ["networking", "Networking"]]],
  ["Computer & electrical", [["computer_engineering", "Computer engineering"], ["embedded", "Embedded"], ["firmware", "Firmware"],
    ["hardware", "Hardware"], ["fpga", "FPGA"], ["semiconductor", "Semiconductor"], ["computer_architecture", "Computer architecture"],
    ["test_validation", "Test and validation"], ["electrical", "Electrical"], ["power_systems", "Power systems"], ["controls", "Controls"],
    ["rf", "RF"]]],
  ["Mechanical & aerospace", [["mechanical_design", "Mechanical design"], ["thermal_fluids", "Thermal and fluids"], ["automotive", "Automotive"],
    ["energy", "Energy"], ["aerospace", "Aerospace"], ["propulsion", "Propulsion"], ["gnc", "Guidance, navigation and control"],
    ["robotics", "Robotics"]]],
  ["Civil & environmental", [["structural", "Structural"], ["transportation", "Transportation"], ["geotechnical", "Geotechnical"],
    ["construction", "Construction"], ["water_resources", "Water resources"], ["environmental", "Environmental"]]],
  ["Chemical, bio & materials", [["process", "Process engineering"], ["pharma", "Pharmaceutical"], ["medical_devices", "Medical devices"],
    ["biotech", "Biotech"], ["materials", "Materials"], ["nuclear", "Nuclear"]]],
  ["Industrial & manufacturing", [["manufacturing", "Manufacturing"], ["quality", "Quality"], ["supply_chain", "Supply chain"]]],
  ["Research & business", [["research", "Research"], ["quant", "Quant and fintech"], ["business", "Business"]]],
];
const KNOWN_ROLES = new Set(ROLE_GROUPS.flatMap(([, opts]) => opts.map(([k]) => k)));

function PreferencesForm({ init }: { init: Preferences }) {
  const { draft: p, update, state, error } = useAutosave<Preferences>("preferences", init);
  const set = (patch: Partial<Preferences>) => update((d) => ({ ...d, ...patch }));
  const toggleRole = (r: string) => set({ roles: p.roles.includes(r) ? p.roles.filter((x) => x !== r) : [...p.roles, r] });
  const toggleWork = (w: string) => set({ workplace: p.workplace.includes(w) ? p.workplace.filter((x) => x !== w) : [...p.workplace, w] });
  return (
    <div className="space-y-5">
      <div className="flex items-start justify-between gap-4">
        <Note>These decide which internships InternPilot looks for and how it ranks them. Changes re-score your matches a minute after you stop editing.</Note>
        <SaveBadge state={state} error={error} />
      </div>
      <Field label="Interests (in order of preference)" hint="Leave empty to match on your major. Picks from other fields count too.">
        <div className="space-y-2">
          {ROLE_GROUPS.map(([group, opts]) => (
            <div key={group} className="flex flex-wrap items-center gap-1.5">
              <span className="w-full text-[11px] text-ink-3 sm:w-44">{group}</span>
              {opts.map(([k, l]) => {
                const idx = p.roles.indexOf(k);
                return (
                  <button key={k} type="button" onClick={() => toggleRole(k)} aria-pressed={idx >= 0}
                    className={cx("h-7 rounded-[7px] px-3 text-[12.5px] transition-colors", idx >= 0 ? "bg-ink text-canvas" : "bg-white/[0.06] text-ink-2 hover:text-ink")}>
                    {idx >= 0 && <span className="num mr-1 opacity-60">{idx + 1}</span>}{l}
                  </button>
                );
              })}
            </div>
          ))}
        </div>
      </Field>
      <Field label="Other interests" hint="Your own words, e.g. wind energy, prosthetics, water treatment. Matched against posting titles and text.">
        <ListText value={p.roles.filter((r) => !KNOWN_ROLES.has(r))}
          onChange={(v) => set({ roles: [...p.roles.filter((r) => KNOWN_ROLES.has(r)), ...v.map((x) => x.trim().toLowerCase()).filter(Boolean)] })}
          placeholder="Wind energy, prosthetics, …" />
      </Field>
      <Grid>
        <Field label="Internship seasons"><ListText value={p.target_terms} onChange={(v) => set({ target_terms: v })} placeholder="Summer 2027" /></Field>
        <Field label="Preferred job titles"><ListText value={p.titles} onChange={(v) => set({ titles: v })} placeholder="Process Engineering Intern, …" /></Field>
        <Field label="Preferred locations"><ListText value={p.locations} onChange={(v) => set({ locations: v })} placeholder="Austin, Seattle, Remote" /></Field>
        <Field label="Workplace">
          <div className="flex gap-1.5">{["onsite", "hybrid", "remote"].map((w) => (
            <button key={w} type="button" onClick={() => toggleWork(w)} aria-pressed={p.workplace.includes(w)}
              className={cx("h-8 rounded-[8px] px-3 text-[12.5px] capitalize transition-colors", p.workplace.includes(w) ? "bg-white/[0.13] text-ink" : "bg-white/[0.05] text-ink-3 hover:text-ink")}>
              {w === "onsite" ? "On-site" : w}
            </button>))}</div>
        </Field>
        <Field label="Preferred industries"><ListText value={p.industries} onChange={(v) => set({ industries: v })} placeholder="Aerospace, medical devices, energy, …" /></Field>
        <Field label="Preferred companies"><ListText value={p.companies} onChange={(v) => set({ companies: v })} /></Field>
        <Field label="Companies to skip" wide><ListText value={p.excluded_companies} onChange={(v) => set({ excluded_companies: v })} /></Field>
        <Field label="Earliest start date"><Text value={p.start_date} onChange={(v) => set({ start_date: v })} placeholder="May 2027" /></Field>
        <Field label="Latest end date"><Text value={p.end_date} onChange={(v) => set({ end_date: v })} placeholder="August 2027" /></Field>
        <Field label="Preferred length"><Text value={p.duration} onChange={(v) => set({ duration: v })} placeholder="10-12 weeks" /></Field>
        <Field label="Schedule"><Pick value={p.schedule} onChange={(v) => set({ schedule: v })} options={[["", "Not set"], ["full-time", "Full-time"], ["part-time", "Part-time"]]} /></Field>
        <Field label="Pay expectations" hint="Only used when an application asks; leave empty to answer it yourself."><Text value={p.compensation} onChange={(v) => set({ compensation: v })} /></Field>
        <Field label="Travel"><Text value={p.travel} onChange={(v) => set({ travel: v })} placeholder="Up to 25%" /></Field>
        <Field label='"How did you hear about us?" default'><Text value={p.hear_about} onChange={(v) => set({ hear_about: v })} /></Field>
      </Grid>
    </div>
  );
}

// ------------------------------------------------------------------ writing
function WritingForm({ init }: { init: Writing }) {
  const { draft: w, update, state, error } = useAutosave<Writing>("writing", init);
  const set = (patch: Partial<Writing>) => update((d) => ({ ...d, ...patch }));
  return (
    <div className="space-y-4">
      <div className="flex items-start justify-between gap-4">
        <Note>How written answers ("Why this company?", "Describe a project") should sound. Every claim still comes only from your profile; samples are style reference, never a source of facts.
          If an employer asks applicants not to use AI, the agent leaves that answer to you.</Note>
        <SaveBadge state={state} error={error} />
      </div>
      <Grid>
        <Field label="Write like…" wide><Text value={w.voice} onChange={(v) => set({ voice: v })} placeholder="a motivated engineering undergraduate" /></Field>
        <Field label="Tone" wide><Text value={w.tone} onChange={(v) => set({ tone: v })} placeholder="plain, specific, conversational but professional" /></Field>
        <Field label="Words and phrases to never use"><ListText value={w.avoid} onChange={(v) => set({ avoid: v })} placeholder="synergy, passionate, …" /></Field>
        <Field label="Maximum words per answer"><Text value={w.max_words ? String(w.max_words) : ""} onChange={(v) => set({ max_words: /^\d+$/.test(v) ? Number(v) : null })} placeholder="150" /></Field>
      </Grid>
      <Field label="Samples of your own writing (one or two short paragraphs)">
        <div className="space-y-2">
          {[0, 1].map((i) => (
            <Area key={i} label={`Writing sample ${i + 1}`} value={w.samples[i] ?? ""} rows={4}
              onChange={(v) => { const s = [...w.samples]; s[i] = v; set({ samples: s.filter((x, j) => x.trim() || j < i) }); }}
              placeholder={i === 0 ? "Paste something you wrote, like a short essay answer or project write-up." : "Optional second sample"} />
          ))}
        </div>
      </Field>
    </div>
  );
}

// ------------------------------------------------------------------ your data
function DataControls({ onChanged }: { onChanged: () => void }) {
  const qc = useQueryClient();
  const [confirm, setConfirm] = useState("");
  const [msg, setMsg] = useState<string | null>(null);
  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center gap-3">
        <a href="/api/profile/export" className="inline-flex h-8 items-center rounded-[8px] bg-white/[0.08] px-3 text-[13px] text-ink hover:bg-white/[0.12]">Export my data</a>
        <span className="text-[12.5px] text-ink-3">A zip of your profile, private answers, saved answers and every resume version.</span>
      </div>
      <div className="rounded-[12px] border border-bad/30 p-4">
        <div className="text-[13px] text-ink">Delete my profile</div>
        <p className="mt-1 text-[12.5px] text-ink-3">Erases your profile, private answers, saved answers, every resume and generated answers. Your application history stays. This can't be undone. Type DELETE MY PROFILE to confirm.</p>
        <div className="mt-2 flex gap-2">
          <input aria-label="Type DELETE MY PROFILE to confirm" value={confirm} onChange={(e) => setConfirm(e.target.value)} className="h-8 w-60 rounded-[8px] bg-white/[0.05] px-2.5 text-[13px] text-ink outline-none" />
          <Button variant="danger" disabled={confirm !== "DELETE MY PROFILE"} onClick={async () => {
            try { await post("/api/profile/delete", { confirm }); setMsg("Deleted."); setConfirm(""); await qc.invalidateQueries(); onChanged(); } catch (e) { setMsg(e instanceof ApiError ? e.message : String(e)); }
          }}>Delete</Button>
          {msg && <span className="self-center text-[12.5px] text-ink-3">{msg}</span>}
        </div>
      </div>
    </div>
  );
}

// ------------------------------------------------------------------ page
const ORDER = ["resume", "personal", "education", "experience", "work_authorization", "self_id", "preferences", "answers", "writing", "data"] as const;
type Sec = (typeof ORDER)[number];
const TITLES: Record<Sec, string> = {
  resume: "Resume", personal: "Personal information", education: "Education", experience: "Experience and skills",
  work_authorization: "Work authorization", self_id: "Voluntary self-identification", preferences: "Career preferences",
  answers: "Saved answers", writing: "Writing preferences", data: "Your data",
};
const SECTION_OF: Record<string, Sec> = { resume: "resume", personal: "personal", education: "education", experience: "experience",
  work_authorization: "work_authorization", preferences: "preferences", writing: "writing" };

function Completeness({ data, onGo }: { data: Profile; onGo: (s: Sec) => void }) {
  const c = data.completeness;
  const missing = c.missing_required;
  const recommended = c.recommended.filter((i) => !i.done);
  const chip = (i: CheckItem, tone: "warn" | "muted") => (
    <button key={i.id} onClick={() => onGo(SECTION_OF[i.section] ?? "personal")}
      className={cx("h-7 rounded-[7px] px-3 text-[12.5px] transition-colors", tone === "warn" ? "bg-warn/15 text-warn-ink hover:bg-warn/25" : "bg-white/[0.06] text-ink-2 hover:text-ink")}>
      {i.label}
    </button>
  );
  return (
    <div className="surface p-5">
      <div className="flex flex-wrap items-center gap-4">
        <div className="num font-display text-[44px] leading-none text-ink"><span className={c.ready ? "text-gradient" : undefined}>{c.score}</span><span className="text-[26px] text-ink-3">%</span></div>
        <div className="min-w-0 flex-1">
          <div className="h-1.5 overflow-hidden rounded-full bg-white/[0.07]">
            <div className="h-full rounded-full bg-[linear-gradient(90deg,#ffc38a,#8fc7a8)] shadow-[0_0_12px_rgb(255_195_138/0.45)] transition-[width] duration-700 ease-[cubic-bezier(0.22,1,0.36,1)]" style={{ width: `${c.score}%` }} />
          </div>
          <div className="mt-1.5 text-[12.5px] text-ink-3">
            {c.ready ? "Everything applications need is here." : `${missing.length} thing${missing.length === 1 ? "" : "s"} applications need`}
            {c.recurring_questions.length > 0 && ` · ${c.recurring_questions.length} question${c.recurring_questions.length === 1 ? "" : "s"} from paused applications`}
            {data.rescore_pending && " · your matches will update a minute after you stop editing"}
          </div>
        </div>
      </div>
      {(missing.length > 0 || c.recurring_questions.length > 0) && (
        <div className="mt-3 flex flex-wrap gap-1.5">
          {missing.map((i) => chip(i, "warn"))}
          {c.recurring_questions.length > 0 && <button onClick={() => onGo("answers")} className="h-7 rounded-[7px] bg-warn/15 px-3 text-[12.5px] text-warn-ink hover:bg-warn/25">Answer {c.recurring_questions.length} waiting question{c.recurring_questions.length === 1 ? "" : "s"}</button>}
        </div>
      )}
      {recommended.length > 0 && (
        <details className="mt-3">
          <summary className="cursor-pointer text-[12.5px] text-ink-3 hover:text-ink">{recommended.length} recommended, saves interruptions later</summary>
          <div className="mt-2 flex flex-wrap gap-1.5">{recommended.map((i) => chip(i, "muted"))}</div>
        </details>
      )}
    </div>
  );
}

function summary(s: Sec, d: Profile): string {
  const p: ProfileDoc = d.profile;
  switch (s) {
    case "resume": { const a = d.resumes.find((r) => r.active); return a ? a.filename : "No resume yet"; }
    case "personal": return [[p.personal.first_name, p.personal.last_name].filter(Boolean).join(" "), p.personal.email].filter(Boolean).join(" · ");
    case "education": return p.education.map((e) => e.school).join(" · ");
    case "experience": return `${p.experience.length} positions · ${p.projects.length} projects · ${Object.values(p.skills).flat().length} skills`;
    case "work_authorization": return d.completeness.required.filter((i) => i.section === "work_authorization" && !i.done).length ? "Some answers not set" : "Answered · encrypted";
    case "self_id": { const n = Object.keys(d.self_id).length; return n ? `${n} of 6 set · encrypted` : "Optional · not provided"; }
    case "preferences": return [p.preferences.target_terms.join(", "), p.preferences.roles.length ? `${p.preferences.roles.length} role types` : ""].filter(Boolean).join(" · ");
    case "answers": return `${d.completeness.recurring_questions.length} waiting · ${d.kb.length} saved`;
    case "writing": return p.writing.voice || (p.writing.samples.length ? "Samples added" : "Default voice");
    case "data": return "Export or delete";
  }
}

export default function MyProfile() {
  const res = useProfile();
  const [params, setParams] = useSearchParams();
  const [open, setOpen] = useState<Set<Sec>>(() => new Set(params.get("section") ? [params.get("section") as Sec] : []));
  // Bumped when the profile changes from outside a form (resume applied, profile deleted): open forms reload.
  const [rev, setRev] = useState(0);
  const data = res.data;
  useEffect(() => {
    if (data && !data.resumes.some((r) => r.active)) setOpen((o) => new Set([...o, "resume"]));  // new account: start here
  }, [data]);
  const section = params.get("section");
  const ready = !!data;
  useEffect(() => {
    if (!ready || !section || !ORDER.includes(section as Sec)) return;
    setOpen(o => o.has(section as Sec) ? o : new Set([...o, section as Sec]));
    const frame = requestAnimationFrame(() => document.getElementById(`section-${section}`)?.scrollIntoView?.({ block: "start" }));
    return () => cancelAnimationFrame(frame);
  }, [ready, section]);
  if (res.isLoading) return <div className="p-8"><Loading rows={8} /></div>;
  if (res.error || !data) return <div className="p-8"><ErrorState error={res.error ?? "No profile"} /></div>;
  const toggle = (s: Sec) => setOpen((o) => { const n = new Set(o); if (n.has(s)) n.delete(s); else n.add(s); return n; });
  const go = (s: Sec) => {
    setOpen((o) => new Set([...o, s]));
    setParams({ section: s }, { replace: true });
    if (section === s) document.getElementById(`section-${s}`)?.scrollIntoView?.({ block: "start" });
  };
  const p = data.profile;
  const missingIn = (s: Sec) => data.completeness.missing_required.filter((i) => (SECTION_OF[i.section] ?? i.section) === s).length;
  const body = (s: Sec) => {
    switch (s) {
      case "resume": return <ResumeSection data={data} onChanged={() => setRev((r) => r + 1)} />;
      case "personal": return <PersonalForm init={p.personal} />;
      case "education": return <EducationForm init={p.education} />;
      case "experience": return (
        <div className="space-y-8">
          <ExperienceForm init={p.experience} />
          <ProjectsForm init={p.projects} />
          <SkillsForm init={p.skills} />
          <div className="grid gap-4 sm:grid-cols-2">
            <SimpleList section="certifications" label="Certifications (one per line)" init={p.certifications} placeholder="None yet" />
            <SimpleList section="achievements" label="Honors and achievements (one per line)" init={p.achievements} placeholder="Hackathon winner, …" />
          </div>
          <FactsForm init={data.facts} />
        </div>
      );
      case "work_authorization": return <WorkAuthForm init={p.work_authorization} />;
      case "self_id": return <SelfIdForm init={data.self_id} />;
      case "preferences": return <PreferencesForm init={p.preferences} />;
      case "answers": return <SavedAnswers open={data.completeness.recurring_questions} />;
      case "writing": return <WritingForm init={p.writing} />;
      case "data": return <DataControls onChanged={() => setRev((r) => r + 1)} />;
    }
  };
  return (
    <div className="mx-auto max-w-5xl px-4 pb-24 md:px-8">
      <PageHeader title="My Profile" sub="Upload your résumé and check the details InternPilot uses on your applications." />
      <Completeness data={data} onGo={go} />
      {!data.encrypted && (
        <p className="mt-3 text-[12px] text-ink-3">Work authorization and self-identification are encrypted as soon as you fill them in.</p>
      )}
      <div className="mt-6 surface">
        {ORDER.map((s) => (
          <Section key={s} id={s} title={TITLES[s]} summary={summary(s, data)} open={open.has(s)} onToggle={() => toggle(s)}
            badge={missingIn(s) ? <span className="num rounded-[7px] bg-warn/15 px-2 text-[11px] leading-[18px] text-warn-ink">{missingIn(s)} needed</span> : undefined}>
            <div key={s === "resume" ? s : `${s}-${rev}`}>{body(s)}</div>
          </Section>
        ))}
      </div>
    </div>
  );
}
