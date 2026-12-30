// The side panel: browse matched internships next to whatever you have open (a job site you're signed in to, say),
// pick some, and queue them with Apply Selected or Apply All. Everything goes through the local backend's narrow
// extension endpoints with the same rules as the dashboard (dry run, the live gate, limits, the duplicate check).
//
// It never reads or scripts the pages you visit. The only thing it looks at is the active tab's address, and Chrome
// shows it that only on employer job boards (Greenhouse, Lever, Ashby: the manifest's host permissions), so it can
// offer to add the posting you reached through a job site's own Apply link. The backend then reads that posting
// from the employer's public board API.
import { applyJobs, cancelApply, getJobs, getLogos, getNeeds, getSummary, importPosting, logoUrl, NotInstalled, Offline, openDashboard, setAutoSubmit, verify, type JobsPage } from "./api.js";
import {
  ATS_NAME, autoSubmitText, CANCELLABLE, cancelText, initials, needsText, PICKABLE, postingFromUrl, progressText, queuedText, sessionDoneText,
  statusLabel, statusText, verifyButton, type CompanyInfo, type NeedsState, type PanelJob, type Summary,
} from "./logic.js";

const $ = <T extends HTMLElement = HTMLElement>(id: string) => document.getElementById(id) as T;

const state = {
  view: "open" as "open" | "eligible",
  q: "",
  page: null as JobsPage | null,
  error: null as unknown,
  selected: new Set<string>(),
  logos: {} as Record<string, CompanyInfo>,
  summary: null as Summary | null,
  allCount: 0,
  busy: false,
  tabUrl: undefined as string | undefined,
  listSig: "",
  needs: null as NeedsState | null,
  needsSig: "",
  lastSeenAt: null as number | null, // the last guided-session result already announced
};

// ------------------------------------------------------------------ helpers
function el<K extends keyof HTMLElementTagNameMap>(tag: K, cls?: string, text?: string): HTMLElementTagNameMap[K] {
  const e = document.createElement(tag);
  if (cls) e.className = cls;
  if (text !== undefined) e.textContent = text; // text only: nothing from the network is ever parsed as HTML
  return e;
}

let noticeTimer: ReturnType<typeof setTimeout> | undefined;
function notice(text: string | null, error = false): void {
  const n = $("notice");
  n.hidden = !text;
  n.textContent = text ?? "";
  n.classList.toggle("error", error);
  clearTimeout(noticeTimer);
  if (text && !error) noticeTimer = setTimeout(() => notice(null), 7000);
}

function describe(e: unknown): string {
  if (e instanceof NotInstalled) return "InternPilot isn't installed for Chrome yet. Run scripts/install.sh in the InternPilot folder.";
  if (e instanceof Offline) return "The InternPilot service isn't answering. It starts at login; the toolbar popup can start it.";
  const m = e instanceof Error ? e.message : String(e);
  const detail = /"detail":\s*"([^"]+)"/.exec(m);
  return detail ? detail[1]! : m;
}

const name = (company: string) => state.logos[company]?.name ?? company;

/** One logo tile: initials first; the employer's own logo fades in only once it has really loaded. */
function logo(company: string): HTMLElement {
  const box = el("span", "logo", initials(name(company)));
  box.setAttribute("aria-hidden", "true");
  const info = state.logos[company];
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

// ------------------------------------------------------------------ rendering
function renderAuto(): void {
  const a = autoSubmitText(state.summary);
  const sw = $<HTMLButtonElement>("auto-submit");
  sw.setAttribute("aria-checked", String(a.on));
  sw.disabled = a.disabled || state.busy;
  $("auto-sub").textContent = a.sub;
  $("auto-row").classList.toggle("on", a.on);
}

function renderStatus(): void {
  renderAuto();
  const st = statusText(state.summary);
  const s = $("status");
  s.className = `status ${st.tone}`;
  s.querySelector("span")!.textContent = st.label;
  const b = state.summary?.batch;
  const show = !!b && b.total > 0;
  $("progress").hidden = !show;
  if (show && state.summary) {
    $("progress-text").textContent = progressText(state.summary);
    $("progress-n").textContent = `${b!.done} / ${b!.total}`;
    $("progress-bar").style.width = `${Math.round((b!.done / b!.total) * 100)}%`;
  }
}

function renderList(): void {
  const list = $("list");
  const items = state.page?.items ?? [];
  const sig = JSON.stringify([state.view, items.map((j) => [j.id, j.status, j.score, j.cancelling]), Object.keys(state.logos).length,
    Object.values(state.logos).filter((l) => l.logo).length, !!state.error, !state.page]);
  if (sig !== state.listSig) {
    state.listSig = sig;
    list.replaceChildren();
    if (!state.page && !state.error) {
      for (let i = 0; i < 6; i++) list.append(el("div", "skeleton"));
    } else if (state.error) {
      const e = el("div", "empty");
      e.append(el("strong", "", "Not connected"), document.createTextNode(describe(state.error)));
      list.append(e);
    } else if (!items.length) {
      const e = el("div", "empty");
      e.append(el("strong", "", state.q ? "No internships match" : state.view === "open" ? "Nothing waiting to be applied to" : "No eligible internships yet"),
        document.createTextNode(state.q ? "Try a different search." : "New postings appear here after the agent's next search."));
      list.append(e);
    } else {
      for (const j of items) list.append(row(j));
    }
  }
  // Selection state changes without rebuilding rows (keeps logos from flickering).
  for (const r of list.querySelectorAll<HTMLElement>(".row")) {
    const on = state.selected.has(r.dataset.id!);
    r.classList.toggle("selected", on);
    const cb = r.querySelector<HTMLInputElement>("input");
    if (cb) cb.checked = on;
  }
  const pickable = items.filter((j) => PICKABLE.has(j.status));
  const all = $<HTMLInputElement>("select-all");
  const n = pickable.filter((j) => state.selected.has(j.id)).length;
  all.checked = pickable.length > 0 && n === pickable.length;
  all.indeterminate = n > 0 && n < pickable.length;
  all.disabled = pickable.length === 0;
  const total = state.page?.total ?? 0;
  $("count").textContent = state.page
    ? `${total.toLocaleString()} ${state.view === "open" ? "not applied to yet" : "eligible internships"}${total > items.length ? ` · showing the top ${items.length}` : ""}`
    : "Internships matched to your profile";
  renderActions();
}

function row(j: PanelJob): HTMLElement {
  const r = el("div", "row");
  r.dataset.id = j.id;
  const canPick = PICKABLE.has(j.status);
  const cb = el("input");
  cb.type = "checkbox";
  cb.disabled = !canPick;
  cb.setAttribute("aria-label", `Select ${name(j.company)}: ${j.title}`);
  if (!canPick) { r.classList.add("locked"); r.title = "Already applied to, in progress, or waiting on you"; }
  const toggle = () => {
    if (!canPick) return;
    if (state.selected.has(j.id)) state.selected.delete(j.id); else state.selected.add(j.id);
    renderList();
  };
  cb.addEventListener("click", (e) => { e.stopPropagation(); toggle(); });
  r.addEventListener("click", toggle);

  const text = el("div", "row-text");
  const title = el("div", "row-title", j.title);
  title.title = j.title;
  const sub = el("div", "row-sub");
  sub.append(el("span", "", name(j.company)));
  if (j.location) sub.append(el("span", "", `· ${j.location}`));
  text.append(title, sub);

  const right = el("div", "row-right");
  // Match by band, as in the dashboard: strong (85+), good (70+), the rest quiet.
  const band = j.score === null ? "" : j.score >= 85 ? " strong" : j.score >= 70 ? " good" : "";
  const sc = el("span", `score${band}`, j.score === null ? "—" : String(Math.round(j.score)));
  sc.title = "Match score out of 100";
  const st = statusLabel(j.cancelling ? "cancelling" : j.status);
  const badge = el("span", `st ${st.tone}`);
  badge.append(el("i"), document.createTextNode(st.label));
  right.append(sc, badge);
  if (CANCELLABLE.has(j.status) && !j.cancelling) {
    const cancel = el("button", "row-cancel", "Cancel");
    cancel.setAttribute("aria-label", `Cancel application: ${j.title} at ${name(j.company)}`);
    cancel.addEventListener("click", (e) => {
      e.stopPropagation();
      if (state.busy) return;
      void act(async () => {
        const c = cancelText(await cancelApply(j.id));
        notice(c.text, c.error);
      });
    });
    right.append(cancel);
  }

  r.append(cb, logo(j.company), text, right);
  return r;
}

function renderActions(): void {
  const sel = $<HTMLButtonElement>("apply-selected");
  const all = $<HTMLButtonElement>("apply-all");
  const n = state.selected.size;
  sel.textContent = n ? `Apply selected · ${n}` : "Apply selected";
  sel.disabled = state.busy || n === 0;
  all.textContent = `Apply all · ${state.allCount}`;
  all.disabled = state.busy || state.allCount === 0;
}

function renderPosting(): void {
  const p = postingFromUrl(state.tabUrl);
  const box = $("posting");
  box.hidden = !p;
  if (!p) return;
  const add = $<HTMLButtonElement>("posting-add");
  $("posting-title").textContent = `${ATS_NAME[p.ats]} posting open in this tab`;
  $("posting-sub").textContent = p.supported
    ? "Add it to InternPilot to score it and apply from here."
    : "Workday postings need a candidate account and have no public posting API, so they can't be added yet.";
  add.hidden = !p.supported;
  add.disabled = state.busy;
}

// ------------------------------------------------------------------ Needs you
function renderNeeds(): void {
  const n = state.needs;
  const box = $("needs");
  box.hidden = !n || n.items.length === 0;
  if (!n || box.hidden) return;
  const sig = JSON.stringify([n.items, n.session, n.agent_alive, Object.values(state.logos).filter((l) => l.logo).length]);
  if (sig === state.needsSig) return;
  state.needsSig = sig;
  $("needs-count").textContent = String(n.items.length);
  $("needs-sub").textContent = n.live
    ? "Filled and waiting on a check only you can do. Verify opens it in InternPilot's window; complete the check and it submits by itself."
    : "Auto Submit is off, so Verify opens the filled form for you to look over without submitting it. Turn Auto Submit on to finish these.";
  const list = $("needs-list");
  list.replaceChildren();
  for (const i of n.items) {
    const b = verifyButton(i, n);
    const r = el("div", `need${b.open ? " open" : ""}`);
    const text = el("div", "need-text");
    const title = el("div", "need-title", `${name(i.company)} · ${i.title}`);
    title.title = `${name(i.company)}: ${i.title}`;
    const sub = el("div", "need-sub", b.open ? "Finish the check in the InternPilot window; it submits by itself" : needsText(i));
    sub.title = i.detail;
    text.append(title, sub);
    if (i.code) {
      const code = el("button", "need-code", i.code);
      code.title = "Your emailed code (from Outlook). Click to copy, then paste it in the window.";
      code.addEventListener("click", () => {
        void navigator.clipboard.writeText(i.code!).then(() => notice("Code copied"));
      });
      text.append(code);
    }
    const btn = el("button", b.open ? "secondary" : "primary", b.label);
    btn.disabled = b.disabled || state.busy;
    if (!n.agent_alive) btn.title = "The agent isn't running";
    btn.addEventListener("click", () => {
      void act(async () => {
        await verify(i.job_id);
        notice(`Opening ${name(i.company)} in InternPilot's window. Complete the check there; it submits and confirms by itself.`);
      });
    });
    r.append(logo(i.company), text, btn);
    list.append(r);
  }
}

async function loadNeeds(): Promise<void> {
  try {
    const n = await getNeeds();
    if (n.last && state.lastSeenAt !== null && n.last.at > state.lastSeenAt) {
      const d = sessionDoneText(n.last);
      notice(d.text, d.error);
    }
    state.lastSeenAt = n.last?.at ?? 0;
    state.needs = n;
  } catch {
    state.needs = null;
  }
  renderNeeds();
}

// ------------------------------------------------------------------ data
async function loadJobs(): Promise<void> {
  try {
    const [page, preview] = await Promise.all([getJobs(state.view, state.q), applyJobs({ all: true }, true)]);
    state.page = page;
    state.allCount = preview.count - preview.already_queued; // queued ones are already on their way
    state.error = null;
    const ids = new Set(page.items.map((j) => j.id));
    for (const id of state.selected) if (!ids.has(id)) state.selected.delete(id); // filtered out or applied
  } catch (e) {
    state.error = e;
  }
  renderList();
}

async function loadLogos(): Promise<void> {
  try {
    const r = await getLogos();
    state.logos = r.companies;
    renderList();
    renderNeeds();
    if (r.pending > 0) setTimeout(() => void loadLogos(), 15000); // still being fetched in the background
  } catch {
    /* initials stay */
  }
}

async function loadSummary(): Promise<void> {
  try {
    state.summary = await getSummary();
  } catch {
    state.summary = null;
  }
  renderStatus();
}

async function readTab(): Promise<void> {
  try {
    const [t] = await chrome.tabs.query({ active: true, lastFocusedWindow: true });
    state.tabUrl = t?.url; // undefined unless the tab is on an employer job board (host permissions)
  } catch {
    state.tabUrl = undefined;
  }
  renderPosting();
}

async function act(fn: () => Promise<void>): Promise<void> {
  state.busy = true;
  renderActions();
  renderPosting();
  try {
    await fn();
  } catch (e) {
    notice(describe(e), true);
  } finally {
    state.busy = false;
    await Promise.all([loadJobs(), loadSummary(), loadNeeds()]);
    renderPosting();
    await chrome.runtime.sendMessage({ type: "poll" }).catch(() => undefined); // badge updates at once
  }
}

// ------------------------------------------------------------------ events
function setView(v: "open" | "eligible"): void {
  state.view = v;
  $("view-open").setAttribute("aria-selected", String(v === "open"));
  $("view-eligible").setAttribute("aria-selected", String(v === "eligible"));
  state.page = null;
  renderList();
  void loadJobs();
}

$("view-open").addEventListener("click", () => setView("open"));
$("view-eligible").addEventListener("click", () => setView("eligible"));

let qTimer: ReturnType<typeof setTimeout> | undefined;
$<HTMLInputElement>("q").addEventListener("input", (e) => {
  clearTimeout(qTimer);
  qTimer = setTimeout(() => { state.q = (e.target as HTMLInputElement).value.trim(); void loadJobs(); }, 220);
});

$<HTMLInputElement>("select-all").addEventListener("change", (e) => {
  const on = (e.target as HTMLInputElement).checked;
  for (const j of state.page?.items ?? []) {
    if (!PICKABLE.has(j.status)) continue;
    if (on) state.selected.add(j.id); else state.selected.delete(j.id);
  }
  renderList();
});

$("apply-selected").addEventListener("click", () => {
  const ids = [...state.selected];
  void act(async () => {
    const r = await applyJobs({ ids });
    state.selected.clear();
    notice(queuedText(r));
  });
});

function showConfirm(on: boolean): void {
  $("actions").hidden = on;
  $("confirm").hidden = !on;
}

$("auto-submit").addEventListener("click", () => {
  const on = !(state.summary?.live ?? false);
  void act(async () => {
    const r = await setAutoSubmit(on);
    notice(r.auto_submit
      ? "Auto Submit is on. Apply now submits the internships you pick, checks each confirmation, and pauses anything it can't finish in Needs Attention."
      : "Auto Submit is off. Apply fills forms without submitting; anything still queued will not be submitted.");
  });
});

$("apply-all").addEventListener("click", () => {
  const n = state.allCount;
  const live = state.summary?.live ?? state.page?.live;
  $("confirm-title").textContent = live ? `Apply to and submit ${n} internship${n === 1 ? "" : "s"}?` : `Queue ${n} internship${n === 1 ? "" : "s"}?`;
  $("confirm-sub").textContent = live
    ? "Auto Submit is on: every eligible internship you haven't applied to is filled, checked, submitted and verified where automation is allowed. Anything it can't finish goes to Needs Attention."
    : "Every eligible internship you haven't applied to. Dry run is on: forms are filled and saved, never submitted.";
  $("confirm-go").textContent = live ? `Submit ${n}` : `Queue ${n}`;
  showConfirm(true);
});
$("confirm-cancel").addEventListener("click", () => showConfirm(false));
$("confirm-go").addEventListener("click", () => {
  showConfirm(false);
  void act(async () => {
    const r = await applyJobs({ all: true });
    state.selected.clear();
    notice(queuedText(r));
  });
});

$("posting-add").addEventListener("click", () => {
  const url = state.tabUrl;
  if (!url) return;
  void act(async () => {
    const r = await importPosting(url);
    const score = r.job.score === null ? "" : ` · match ${Math.round(r.job.score)}`;
    const where = r.job.status === "queued_review" ? "" : ` · ${statusLabel(r.job.status).label.toLowerCase()}`;
    notice(`${r.added ? "Added" : "Already in InternPilot"}: ${r.job.company}, ${r.job.title}${score}${where}`);
    void loadLogos();
  });
});

$("open-dashboard").addEventListener("click", () => void openDashboard("/"));

chrome.tabs.onActivated.addListener(() => void readTab());
chrome.tabs.onUpdated.addListener((_id, info, tab) => { if (tab.active && (info.url || info.status === "complete")) void readTab(); });
chrome.windows?.onFocusChanged.addListener(() => void readTab());

renderList();
void Promise.all([loadJobs(), loadLogos(), loadSummary(), loadNeeds(), readTab()]);
setInterval(() => { void loadSummary(); void loadJobs(); void loadNeeds(); }, 5000); // only while the panel is open
