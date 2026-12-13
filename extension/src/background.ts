// Service worker: polls the local backend, keeps the toolbar badge current and raises notifications when a
// person is needed. It sleeps between alarms, so it costs nothing while idle.
import { getSummary, openDashboard } from "./api.js";
import { badge, diff, pathFor, type Memory, type Summary } from "./logic.js";

const ALARM = "poll";
const ICON = "icons/icon-128.png";

async function setBadge(s: Summary | null): Promise<void> {
  const b = badge(s);
  await chrome.action.setBadgeText({ text: b.text });
  await chrome.action.setBadgeBackgroundColor({ color: b.color });
  await chrome.action.setBadgeTextColor({ color: b.ink });
  await chrome.action.setTitle({ title: b.title });
}

export async function poll(): Promise<Summary | null> {
  let s: Summary | null = null;
  try {
    s = await getSummary();
  } catch {
    await setBadge(null);
    await chrome.storage.session.set({ summary: null });
    return null;
  }
  await setBadge(s);
  await chrome.storage.session.set({ summary: s });
  const { mem } = (await chrome.storage.local.get("mem")) as { mem?: Memory };
  const out = diff(s, mem ?? { seen: null, batchNotified: null });
  await chrome.storage.local.set({ mem: out.mem });
  for (const n of out.notes.slice(0, 5)) { // a burst (say, ten CAPTCHAs at once) still shows only a few
    chrome.notifications.create(n.id, { type: "basic", iconUrl: ICON, title: n.title, message: n.message, priority: n.priority });
  }
  return s;
}

function schedule(): void {
  chrome.alarms.create(ALARM, { periodInMinutes: 0.5 });
}

chrome.runtime.onInstalled.addListener(() => { schedule(); void poll(); });
chrome.runtime.onStartup.addListener(() => { schedule(); void poll(); });
chrome.alarms.onAlarm.addListener((a) => { if (a.name === ALARM) void poll(); });

chrome.notifications.onClicked.addListener((id) => {
  chrome.notifications.clear(id);
  void openDashboard(pathFor(id));
});

// The popup asks for an immediate refresh after a button press.
chrome.runtime.onMessage.addListener((msg, sender, reply) => {
  if (sender.id !== chrome.runtime.id || msg?.type !== "poll") return false;
  void poll().then(reply);
  return true;
});
