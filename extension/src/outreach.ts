// The side panel's Outreach section: pick companies (from your history or any name you type), Find recruiters, read
// why each person passed verification, select the ones you want, choose a preset, and InternPilot writes one message
// each. "Copy and open" puts the message on your clipboard and opens the recruiter's LinkedIn profile in a normal tab,
// where you send it yourself. The extension never reads or scripts LinkedIn (it has no access to linkedin.com).
//
// Standalone on purpose (its own script tag in panel.html): the Explore view in panel.ts is untouched.
import { call, getLogos, logoUrl, NotInstalled, Offline, openDashboard } from "./api.js";
import {
  CHANNEL_LABEL, companyChoices, CONFIDENCE, initialsOf, openGroups, researchLine, runText, selectable,
  type OCompany, type OGroup, type OHistory, type OMessage, type ORecruiter, type OView,
} from "./outreachLogic.js";
import type { CompanyInfo } from "./logic.js";

const api = {
  view: () => call<OView>("/api/ext/outreach"),
  companies: () => call<OCompany[]>("/api/ext/outreach/companies"),
  find: (companies: string[], refresh = false) =>
    call("/api/ext/outreach/find", { method: "POST", body: JSON.stringify({ companies, refresh }) }),
  draft: (contact_ids: number[], preset_id: number) =>
    call<{ drafted: number[]; skipped: { id: number; why: string }[] }>("/api/ext/outreach/draft",
      { method: "POST", body: JSON.stringify({ contact_ids, preset_id }) }),
  open: (id: number) => call<{ url: string; body: string }>(`/api/ext/outreach/messages/${id}/open`, { method: "POST" }),
  edit: (id: number, body: string, subject: string | null) =>
    call<OMessage>(`/api/ext/outreach/messages/${id}`, { method: "PUT", body: JSON.stringify({ body, subject }) }),
  status: (id: number, status: string) =>
    call<OMessage>(`/api/ext/outreach/messages/${id}/status`, { method: "POST", body: JSON.stringify({ status }) }),
  dismiss: (id: number) => call(`/api/ext/outreach/recruiters/${id}/dismiss`, { method: "POST" }),
  history: () => call<OHistory[]>("/api/ext/outreach/history"),
};

const $ = (id: string) => document.getElementById(id)!;
function el<K extends keyof HTMLElementTagNameMap>(tag: K, cls?: string, text?: string): HTMLElementTagNameMap[K] {
  const e = document.createElement(tag);
  if (cls) e.className = cls;
  if (text !== undefined) e.textContent = text; // text only: nothing from the network is parsed as HTML
  return e;
}
function button(text: string, cls: string, onClick: () => void): HTMLButtonElement {
  const b = el("button", cls, text);
  b.type = "button";
  b.addEventListener("click", onClick);
  return b;
}
function link(text: string, href: string, cls = "o-link"): HTMLAnchorElement {
  const a = el("a", cls, text);
  a.href = href;
  a.target = "_blank";
  a.rel = "noopener noreferrer";
  return a;
}

const st = {
  shown: false,
  tab: "recruiters" as "recruiters" | "history",
  view: null as OView | null,
  error: null as unknown,
  companies: null as OCompany[] | null,
  finding: false,
  q: "",
  extra: [] as string[],
  picked: new Set<string>(),
  selected: new Set<number>(),
  details: new Set<number>(),
  preset: null as number | null,
  busy: false,
  note: "" as string,
  logos: {} as Record<string, CompanyInfo>,
  sig: "",
  history: null as OHistory[] | null,
};

function describe(e: unknown): string {
  if (e instanceof NotInstalled) return "InternPilot isn't installed for Chrome yet. Run scripts/install.sh.";
  if (e instanceof Offline) return "The InternPilot service isn't answering.";
  const m = e instanceof Error ? e.message : String(e);
  return /"detail":\s*"([^"]+)"/.exec(m)?.[1] ?? m;
}

function logo(company: string): HTMLElement {
  const info = st.logos[company];
  const box = el("span", "logo", initialsOf(info?.name ?? company));
  box.setAttribute("aria-hidden", "true");
  if (info?.logo) {
    void logoUrl(info.logo).then((url) => {
      if (!url) return;
      const wrap = el("span", `img ${info.tile ?? "none"}`);
      const img = el("img");
      img.alt = "";
      img.onload = () => box.classList.add("loaded");
      img.onerror = () => wrap.remove();
      img.src = url;
      wrap.append(img);
      box.append(wrap);
    });
  }
  return box;
}

// ------------------------------------------------------------------ actions
async function act(fn: () => Promise<unknown>, okNote = ""): Promise<void> {
  if (st.busy) return;
  st.busy = true;
  st.note = "";
  render(true);
  try {
    await fn();
    st.note = okNote;
  } catch (e) {
    st.note = describe(e);
  } finally {
    st.busy = false;
    await load();
  }
}

async function copyAndOpen(r: ORecruiter, text: string): Promise<void> {
  const m = r.message!;
  const body = text.trim();
  const copied = navigator.clipboard?.writeText(body).catch(() => undefined); // during the click, while focused
  await act(async () => {
    if (body !== m.body.trim()) await api.edit(m.id, body, m.subject);
    const res = await api.open(m.id);
    await copied;
    await chrome.tabs.create({ url: res.url });
  }, "Copied. Paste it into the connection note on their profile, then come back and press I sent it.");
}

// ------------------------------------------------------------------ rendering
function badge(r: ORecruiter): HTMLElement | null {
  if (!r.confidence) return null;
  const k = CONFIDENCE[r.confidence];
  const b = el("span", `o-badge ${r.confidence}`, k.label);
  b.title = k.help;
  return b;
}

function profile(r: ORecruiter): HTMLElement {
  const box = el("div", "o-profile");
  const dl = el("dl");
  const add = (k: string, v: string | null) => { if (v) { dl.append(el("dt", "", k), el("dd", "", v)); } };
  add("Headline", r.headline);
  add("Based in", r.location);
  box.append(dl);
  if (r.checks.length) {
    const ul = el("ul");
    for (const c of r.checks) ul.append(el("li", /non-recruiting|No job title/.test(c) ? "warn" : "ok", c));
    box.append(ul);
  }
  if (r.doubts) box.append(el("p", "dim", `Note: ${r.doubts}`));
  if (r.evidence.length) {
    const ev = el("div", "o-evidence");
    for (const e of r.evidence) {
      let label = "source";
      try { label = e.url === r.linkedin_url ? "LinkedIn profile" : new URL(e.url).hostname.replace(/^www\./, ""); } catch { /* keep */ }
      const a = link(`${label} ↗`, e.url, "o-chip");
      a.title = e.title;
      ev.append(a);
    }
    box.append(ev);
  }
  return box;
}

function messageBox(r: ORecruiter): HTMLElement {
  const m = r.message!;
  const box = el("div", "o-msg");
  const ta = el("textarea");
  ta.value = m.body;
  ta.rows = 6;
  ta.setAttribute("aria-label", `Message to ${r.name}`);
  const meta = el("div", "o-meta");
  const count = el("span", "", "");
  const upd = () => { const n = ta.value.trim().length; count.textContent = `${n} / ${m.max_chars}`; count.classList.toggle("over", n > m.max_chars); };
  const fit = () => { ta.style.height = "auto"; ta.style.height = `${ta.scrollHeight + 2}px`; };
  ta.addEventListener("input", () => { upd(); fit(); });
  upd();
  requestAnimationFrame(fit); // once it is in the page and has a width
  meta.append(el("span", "", CHANNEL_LABEL[m.channel] + (m.edited ? " · edited" : "")), count);
  const row = el("div", "o-actions");
  if (!m.opened_at) {
    row.append(button(r.linkedin_url ? "Copy and open profile" : "Copy and open", "primary", () => void copyAndOpen(r, ta.value)));
  } else {
    row.append(button("I sent it", "primary", () => void act(() => api.status(m.id, "sent"), "Recorded. Nobody gets a second message.")),
      button("Copy and open again", "secondary", () => void copyAndOpen(r, ta.value)));
  }
  row.append(button("Skip", "ghost", () => void act(() => api.status(m.id, "skipped"))));
  box.append(ta, meta, row);
  return box;
}

function recruiterRow(r: ORecruiter): HTMLElement {
  const row = el("div", "o-rec");
  row.dataset.id = String(r.id);
  const av = el("span", "o-avatar", initialsOf(r.name));
  av.setAttribute("aria-hidden", "true");
  const left = el("div", "o-left");
  left.append(av);
  if (!r.message) {
    const cb = el("input");
    cb.type = "checkbox";
    cb.checked = st.selected.has(r.id);
    cb.setAttribute("aria-label", `Select ${r.name}`);
    cb.addEventListener("change", () => { if (cb.checked) st.selected.add(r.id); else st.selected.delete(r.id); render(true); });
    left.append(cb);
  }
  const body = el("div", "o-body");
  const head = el("div", "o-head");
  head.append(r.linkedin_url ? link(r.name, r.linkedin_url, "o-name") : el("span", "o-name", r.name));
  const b = badge(r);
  if (b) head.append(b);
  body.append(head, el("div", "o-title", r.title || "Title not shown"));
  const sub = el("div", "o-sub");
  sub.append(document.createTextNode([r.reason, r.location].filter(Boolean).join(" · ")));
  if (r.source === "research") {
    const open = st.details.has(r.id);
    const t = button(open ? "Hide details" : "Why this person", "o-textbtn", () => {
      if (open) st.details.delete(r.id); else st.details.add(r.id);
      render(true);
    });
    t.setAttribute("aria-expanded", String(open));
    sub.append(t);
  }
  if (!r.message) sub.append(button("Not relevant", "o-textbtn", () => void act(() => api.dismiss(r.id))));
  body.append(sub);
  if (st.details.has(r.id)) body.append(profile(r));
  if (r.message && (r.message.status === "sent" || r.message.status === "replied")) {
    body.append(el("div", "o-sent", `✓ ${r.message.status === "replied" ? "Replied" : "Sent"}`));
  } else if (r.message && r.message.status === "draft") {
    body.append(messageBox(r));
  } else if (r.message && r.message.status === "skipped") {
    body.append(el("div", "o-sub", "Skipped"));
  }
  row.append(left, body);
  return row;
}

function groupCard(g: OGroup): HTMLElement {
  const card = el("section", "o-card");
  const head = el("header", "o-card-head");
  const name = el("div", "o-card-name");
  const n = el("div", "o-company", st.logos[g.company]?.name ?? g.company);
  if (g.applied) n.append(el("span", "o-tag", "Applied"));
  name.append(n);
  if (g.job) name.append(el("div", "o-card-sub", g.job.title));
  head.append(logo(g.company), name,
    button("Look again", "ghost small", () => void act(() => api.find([g.company], true), "Researching again…")));
  card.append(head);
  if (g.research) {
    card.append(el("div", "o-research", researchLine(g.research)));
    if (g.research.notes) {
      const p = el("p", "o-notes clamp", g.research.notes);
      p.title = "Show all";
      p.addEventListener("click", () => p.classList.toggle("clamp"));
      card.append(p);
    }
  }
  if (!g.recruiters.length) card.append(el("p", "o-notes", "Nobody passed verification. Try Look again later."));
  const waiting = g.recruiters.filter((r) => !r.message || r.message.status === "draft");
  const done = g.recruiters.filter((r) => r.message && r.message.status !== "draft");
  for (const r of [...waiting, ...done]) card.append(recruiterRow(r));
  return card;
}

function finder(v: OView): HTMLElement {
  const box = el("section", "o-finder");
  if (!st.finding) {
    box.append(button("Find recruiters", "primary wide", () => {
      st.finding = true;
      st.picked = new Set();
      st.extra = [];
      st.q = "";
      void api.companies().then((c) => { st.companies = c; render(true); }).catch((e) => { st.note = describe(e); render(true); });
      render(true);
    }));
    if (!v.settings.research) box.append(el("p", "dim small", "Research needs the Anthropic API key in InternPilot."));
    return box;
  }
  const search = el("input", "o-input");
  search.type = "search";
  search.placeholder = "Search or add a company";
  search.setAttribute("aria-label", "Search or add a company");
  search.value = st.q;
  const list = el("div", "o-pick");
  const fill = () => {
    list.replaceChildren();
    const { rows, add } = companyChoices(st.companies ?? [], st.q, st.extra);
    if (add) {
      list.append(button(`+ Add “${add}”`, "o-pick-add", () => { st.extra.push(add); st.picked.add(add); st.q = ""; render(true); }));
    }
    const pickRow = (company: string, sub: string, applied: boolean) => {
      const l = el("label", "o-pick-row");
      const cb = el("input");
      cb.type = "checkbox";
      cb.checked = st.picked.has(company);
      cb.setAttribute("aria-label", company);
      cb.addEventListener("change", () => { if (cb.checked) st.picked.add(company); else st.picked.delete(company); render(true); });
      const t = el("span", "o-pick-text");
      const nm = el("span", "o-pick-name", st.logos[company]?.name ?? company);
      if (applied) nm.append(el("span", "o-tag", "Applied"));
      t.append(nm, el("span", "o-pick-sub", sub));
      l.append(cb, logo(company), t);
      list.append(l);
    };
    for (const c of st.extra) pickRow(c, "Added", false);
    if (!st.companies) list.append(el("div", "skeleton"));
    for (const c of rows) pickRow(c.company, `${c.job?.title ?? ""}${c.contacts ? ` · ${c.contacts} found` : ""}`, c.applied);
  };
  search.addEventListener("input", () => { st.q = search.value; fill(); });
  search.addEventListener("keydown", (e) => {
    const { add } = companyChoices(st.companies ?? [], st.q, st.extra);
    if (e.key === "Enter" && add) { st.extra.push(add); st.picked.add(add); st.q = ""; render(true); }
  });
  fill();
  const go = button(st.picked.size ? `Find recruiters at ${st.picked.size} ${st.picked.size === 1 ? "company" : "companies"}` : "Pick companies", "primary", () =>
    void act(async () => { await api.find([...st.picked]); st.finding = false; }, ""));
  go.disabled = !st.picked.size || st.busy;
  const row = el("div", "o-actions");
  row.append(button("Cancel", "ghost", () => { st.finding = false; render(true); }), go);
  box.append(search, list, el("p", "dim small", "Searches the web, then checks every person: real profile, right name, still there. About $0.50 a company."), row);
  queueMicrotask(() => { if (document.activeElement === document.body) search.focus(); });
  return box;
}

function selectionBar(v: OView): HTMLElement | null {
  const ok = selectable(v.groups);
  const ids = [...st.selected].filter((id) => ok.has(id));
  if (!ids.length) return null;
  const bar = el("div", "o-bar");
  bar.setAttribute("role", "region");
  bar.setAttribute("aria-label", "Write messages");
  const def = v.presets.find((p) => p.is_default) ?? v.presets[0];
  if (st.preset === null && def) st.preset = def.id;
  const sel = el("select", "o-select");
  sel.setAttribute("aria-label", "Preset");
  for (const p of v.presets) {
    const o = el("option", "", `${p.name} · ${CHANNEL_LABEL[p.channel]}`);
    o.value = String(p.id);
    o.selected = p.id === st.preset;
    sel.append(o);
  }
  sel.addEventListener("change", () => { st.preset = Number(sel.value); });
  const go = button(`Write ${ids.length} ${ids.length === 1 ? "message" : "messages"}`, "primary", () =>
    void act(async () => {
      const r = await api.draft(ids, st.preset!);
      st.selected.clear();
      if (r.skipped.length) throw new Error(`Skipped: ${r.skipped.map((s) => s.why).join("; ")}`);
    }, "Written. Read each one, then Copy and open."));
  go.disabled = st.busy || !st.preset;
  const edit = button("Edit presets", "o-textbtn", () => void openDashboard("/outreach"));
  bar.append(el("span", "o-bar-n", `${ids.length} selected`), sel, go, edit);
  return bar;
}

function renderHistory(main: HTMLElement): void {
  if (!st.history) { main.append(el("div", "skeleton")); return; }
  if (!st.history.length) { main.append(el("p", "o-empty", "Nothing sent yet. Messages you send show up here, so nobody gets a second one.")); return; }
  for (const h of st.history) {
    const row = el("div", "o-hist");
    const t = el("div", "o-body");
    t.append(h.linkedin_url ? link(h.name, h.linkedin_url, "o-name") : el("span", "o-name", h.name),
      el("div", "o-sub", `${h.title ?? ""} · ${st.logos[h.company]?.name ?? h.company}`));
    row.append(logo(h.company), t, el("span", "o-sub", `${h.status === "replied" ? "Replied" : h.status === "skipped" ? "Skipped" : "Sent"} ${new Date(h.sent_at ?? h.updated_at).toLocaleDateString()}`));
    main.append(row);
  }
}

function render(force = false): void {
  const root = $("outreach-view");
  const v = st.view;
  const sig = JSON.stringify([st.tab, v, st.error ? String(st.error) : "", st.finding, st.picked.size, st.extra, st.selected.size,
    [...st.details], st.busy, st.note, st.companies?.length ?? -1, Object.keys(st.logos).length, st.history?.length ?? -1]);
  if (!force && sig === st.sig) return;
  if (root.contains(document.activeElement) && document.activeElement instanceof HTMLTextAreaElement && !force) return; // don't wipe typing
  st.sig = sig;
  const keep = root.scrollTop; // a re-render must not jump the list back to the top
  root.replaceChildren();
  queueMicrotask(() => { root.scrollTop = keep; });
  const intro = el("section", "intro");
  intro.append(el("h1", "", "Outreach"));
  intro.append(el("p", "dim", v ? `${v.today.sent} of ${v.today.cap} messages today · you send every one` : "Verified recruiters, a short note each"));
  root.append(intro);
  const seg = el("div", "seg o-seg");
  seg.setAttribute("role", "tablist");
  for (const [k, label] of [["recruiters", "Recruiters"], ["history", "History"]] as const) {
    const b = button(label, "", () => {
      st.tab = k;
      st.note = "";
      if (k === "history") void api.history().then((h) => { st.history = h; render(true); }).catch(() => undefined);
      render(true);
    });
    b.setAttribute("role", "tab");
    b.setAttribute("aria-selected", String(st.tab === k));
    seg.append(b);
  }
  root.append(seg);
  const main = el("div", "o-main");
  root.append(main);
  if (st.error) { main.append(el("p", "o-empty", describe(st.error))); return; }
  if (!v) { for (let i = 0; i < 3; i++) main.append(el("div", "skeleton")); return; }
  if (st.note) main.append(el("p", "o-note", st.note));
  if (st.tab === "history") { renderHistory(main); return; }
  if (v.run.active) {
    const s = el("div", "o-run");
    s.setAttribute("role", "status");
    s.append(el("i"), document.createTextNode(runText(v.run)));
    main.append(s);
  } else {
    main.append(finder(v));
  }
  const groups = openGroups(v.groups);
  if (!groups.length && !v.run.active && !st.finding) {
    main.append(el("p", "o-empty", "Pick companies you applied to or like, or type any company. InternPilot finds their university and technical recruiters and checks each one."));
  }
  for (const g of groups) main.append(groupCard(g));
  const bar = selectionBar(v);
  if (bar) root.append(bar);
}

async function load(): Promise<void> {
  try {
    st.view = await api.view();
    st.error = null;
    if (st.tab === "history") st.history = await api.history();
  } catch (e) {
    st.error = e;
  }
  render();
}

// ------------------------------------------------------------------ the Explore / Outreach switch
function show(which: "explore" | "outreach"): void {
  st.shown = which === "outreach";
  document.body.classList.toggle("outreach", st.shown); // the Explore-only posting strip steps aside; Needs you stays
  $("explore-view").hidden = st.shown;
  $("outreach-view").hidden = !st.shown;
  $("tab-explore").setAttribute("aria-selected", String(!st.shown));
  $("tab-outreach").setAttribute("aria-selected", String(st.shown));
  if (st.shown) {
    void load();
    if (!Object.keys(st.logos).length) void getLogos().then((l) => { st.logos = l.companies; render(true); }).catch(() => undefined);
  }
}

$("tab-explore").addEventListener("click", () => show("explore"));
$("tab-outreach").addEventListener("click", () => show("outreach"));
// Poll only while Outreach is showing; faster while research runs.
let ticks = 0;
setInterval(() => {
  if (!st.shown || st.busy) return;
  ticks++;
  if (st.view?.run.active || ticks % 4 === 0) void load();
}, 2000);
