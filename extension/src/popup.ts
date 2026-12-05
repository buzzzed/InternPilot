import { control, NotInstalled, Offline, openDashboard, startService, getSummary } from "./api.js";
import { progressText, statusText, type Summary } from "./logic.js";

const $ = <T extends HTMLElement>(id: string) => document.getElementById(id) as T;
let current: Summary | null = null;
let busy = false;

function message(text: string | null): void {
  const m = $("message");
  m.hidden = !text;
  m.textContent = text ?? "";
}

function render(s: Summary | null, err?: unknown): void {
  current = s;
  const st = statusText(s);
  const status = $("status");
  status.className = `status ${st.tone}`;
  status.querySelector("span")!.textContent = st.label;

  $("available-n").textContent = s ? String(s.available) : "–";
  $("attention-n").textContent = s ? String(s.attention.count) : "–";
  $("attention").classList.toggle("alert", !!s && s.attention.count > 0);

  const b = s?.batch;
  $("progress-text").textContent = s ? progressText(s) : "–";
  $("progress-n").textContent = b && b.total > 0 ? `${b.done} / ${b.total}` : "";
  $("progress-bar").style.width = b && b.total > 0 ? `${Math.round((b.done / b.total) * 100)}%` : "0%";

  const discover = $<HTMLButtonElement>("discover");
  const toggle = $<HTMLButtonElement>("toggle");
  const discovering = !!s && (s.activity === "discovering" || s.activity === "scoring");
  discover.disabled = busy || !s?.agent_alive || s.mode === "stopped" || discovering;
  discover.textContent = discovering ? "Discovering…" : "Discover Internships";
  toggle.disabled = busy;
  if (!s || !s.agent_alive) {
    toggle.textContent = "Start agent";
    toggle.disabled = busy || err instanceof NotInstalled;
  } else {
    toggle.textContent = s.mode === "running" ? "Pause" : "Resume";
  }

  if (err instanceof NotInstalled) {
    message("InternPilot isn't installed for Chrome yet. Run scripts/install.sh in the InternPilot folder, then reopen this.");
  } else if (err instanceof Offline || (s && !s.agent_alive)) {
    message("The background service isn't running. Start agent launches it; it also starts by itself at login.");
  } else if (s?.mode === "stopped") {
    message("Stopped by an emergency stop. Resume when you're ready; nothing is applied to until then.");
  } else if (err) {
    message(err instanceof Error ? err.message : String(err));
  } else {
    message(null);
  }
}

async function refresh(): Promise<void> {
  try {
    render(await getSummary());
  } catch (e) {
    render(null, e);
  }
}

async function act(fn: () => Promise<unknown>): Promise<void> {
  busy = true;
  render(current);
  try {
    await fn();
    await chrome.runtime.sendMessage({ type: "poll" }).catch(() => undefined); // badge updates at once
  } catch (e) {
    message(e instanceof Error ? e.message : String(e));
  } finally {
    busy = false;
    await refresh();
  }
}

$("open").addEventListener("click", () => void openDashboard("/").then(() => window.close()));
// Must run inside the click (a user gesture), so no await before it.
$("panel").addEventListener("click", () => {
  chrome.sidePanel.open({ windowId: chrome.windows.WINDOW_ID_CURRENT })
    .then(() => window.close())
    .catch((e: unknown) => message(e instanceof Error ? e.message : String(e)));
});
$("available").addEventListener("click", () => void openDashboard("/").then(() => window.close()));
$("attention").addEventListener("click", () => void openDashboard("/attention").then(() => window.close()));
$("discover").addEventListener("click", () => void act(() => control("discover")));
$("toggle").addEventListener("click", () => {
  if (!current || !current.agent_alive) {
    void act(async () => {
      const r = await startService();
      if (!r.ok) throw new Error(r.error ?? "could not start the background service");
      await new Promise((ok) => setTimeout(ok, 3000)); // give it a moment to come up
    });
  } else {
    void act(() => control(current!.mode === "running" ? "pause" : "resume"));
  }
});

void refresh();
setInterval(() => void refresh(), 2000); // only while the popup is open
