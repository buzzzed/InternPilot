import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, within } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { HealthTab, type HealthReport } from "../gateway/Admin";

afterEach(() => vi.unstubAllGlobals());

const now = Date.now() / 1000;
const report: HealthReport = {
  as_of: now, status: "degraded", headline: "1 area needs attention: Backups.", problems_24h: 1,
  cards: [
    { key: "agents", label: "Agents", status: "healthy", summary: "1 of 2 agent slots in use.", action: "", facts: { running: 1, catalog_running: true } },
    { key: "ai", label: "AI", status: "unknown", summary: "No AI call has succeeded recently, so availability is unknown.", action: "", facts: { last_success: null } },
    { key: "backups", label: "Backups", status: "degraded", summary: "No copy has left the server in the last week.", action: "Run scripts/pull_backups.sh on your Mac.", facts: { last_backup: now - 3600, off_server_copy: null } },
    { key: "discovery", label: "Discovery", status: "unavailable", summary: "The listing crawler has stopped.", action: "Restart the server.", facts: {} },
  ],
  alerts: [{ ts: now - 60, key: "backups", label: "Backups", status: "degraded", kind: "degraded", summary: "No copy has left the server.", action: "" }],
  events: [{ ts: now - 120, kind: "crashed", account: "8141e6", detail: "stopped by the system (likely out of memory)" }],
};

it("names every state in words, never shows unknown as working, and says what to do", async () => {
  vi.stubGlobal("fetch", vi.fn().mockResolvedValue(Response.json(report)));
  render(<QueryClientProvider client={new QueryClient()}><HealthTab /></QueryClientProvider>);
  await screen.findByText("1 area needs attention: Backups.");
  const card = (name: string) => screen.getByRole("region", { name });
  expect(within(card("Agents")).getByText("Working")).toBeTruthy();
  expect(within(card("AI")).getByText("Unknown")).toBeTruthy();
  expect(within(card("AI")).queryByText("Working")).toBeNull();
  expect(within(card("Backups")).getByText("Needs attention")).toBeTruthy();
  expect(within(card("Backups")).getByText("Run scripts/pull_backups.sh on your Mac.")).toBeTruthy();
  expect(within(card("Backups")).getByText("never")).toBeTruthy();   // no off-server copy yet
  expect(within(card("Discovery")).getByText("Not working")).toBeTruthy();
  expect(within(card("Agents")).queryByText(/What to do/)).toBeNull();
  expect(screen.getByText("stopped unexpectedly")).toBeTruthy();
});
