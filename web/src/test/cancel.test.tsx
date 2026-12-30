// Changing your mind after Apply: the Cancel button wherever an application is still on its way, and what it says.
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactNode } from "react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { CancelResult } from "../api/types";
import { BatchProgress } from "../App";
import { cancelNote } from "../lib/status";
import Applications from "../pages/Applications";
import Explore from "../pages/Explore";

const NONE: CancelResult = { cancelled: [], stopping: [], too_late: [], not_active: [] };
let sent: unknown[] = [];

function mockApi(routes: Record<string, () => unknown>, result: () => CancelResult) {
  vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
    const path = String(input).split("?")[0]!;
    if (path === "/api/apply/cancel") {
      sent.push(JSON.parse(String(init!.body)));
      return Response.json(result());
    }
    if (path === "/api/logos") return Response.json({ companies: {}, pending: 0 });
    const hit = routes[path];
    return hit ? Response.json(hit()) : Response.json({ items: [] });
  });
}

function wrap(ui: ReactNode, at = "/") {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(<QueryClientProvider client={qc}><MemoryRouter initialEntries={[at]}>{ui}</MemoryRouter></QueryClientProvider>);
}

beforeEach(() => {
  sent = [];
  // The list only renders rows that fit its height, which jsdom reports as zero.
  vi.spyOn(HTMLElement.prototype, "clientHeight", "get").mockReturnValue(600);
  vi.spyOn(HTMLElement.prototype, "clientWidth", "get").mockReturnValue(1200);
});
afterEach(() => vi.restoreAllMocks());

const row = (over = {}) => ({ id: "j1", company: "Acme", title: "Process Intern", location: "Austin, TX", remote: 0, score: 82,
  posted_at: null, discovered_at: "2026-12-01T00:00:00Z", status: "queued_auto", lifecycle: "QUEUED", ats: "greenhouse", apply_url: "https://example.test",
  url: "https://example.test", retry_count: 0, source: "test", matched: [], missing: [], rejections: [], priority: false, ...over });

describe("Explore", () => {
  const explore = (rows: () => unknown[]) => ({
    "/api/explorer": () => ({ items: rows(), total: 1, offset: 0, limit: 200, facets: { ats: {} } }),
    "/api/apply": () => ({ count: 0, already_queued: 0, excluded: {}, live: false, mode: "running", agent_alive: true }),
  });

  it("swaps Apply for Cancel while queued, and back again once cancelled", async () => {
    let status = "queued_auto";
    mockApi(explore(() => [row({ status })]), () => { status = "queued_review"; return { ...NONE, cancelled: ["j1"] }; });
    wrap(<Explore />);
    const button = await screen.findByRole("button", { name: "Cancel application: Process Intern at Acme" });
    expect(screen.queryByRole("button", { name: "Apply" })).toBeNull();
    await userEvent.click(button);
    expect(sent).toEqual([{ ids: ["j1"] }]);
    expect(await screen.findByRole("status")).toHaveTextContent("Cancelled Process Intern at Acme. Nothing was submitted.");
    expect(screen.getByRole("status")).toHaveClass("fixed"); // in the page flow it would move the rows under the pointer
    expect(await screen.findByRole("button", { name: "Apply" })).toBeInTheDocument();
    expect(screen.queryByRole("dialog")).toBeNull(); // pressing it does not also open the posting
  });

  it("says Cancelling while the form is being stopped, and offers no second Cancel", async () => {
    mockApi(explore(() => [row({ status: "applying", cancelling: true })]), () => NONE);
    wrap(<Explore />);
    expect((await screen.findAllByText("Cancelling")).length).toBeGreaterThan(0);
    expect(screen.queryByRole("button", { name: /Cancel application/ })).toBeNull();
  });

  it.each(["submitted", "submit_uncertain", "needs_input", "dry_run_ok"])("offers no Cancel for %s", async (status) => {
    mockApi(explore(() => [row({ status })]), () => NONE);
    wrap(<Explore />);
    await screen.findByText("Process Intern");
    expect(screen.queryByRole("button", { name: /Cancel application/ })).toBeNull();
  });
});

describe("Applications", () => {
  const app = (over = {}) => ({ id: 7, job_id: "j1", company: "Acme", title: "Process Intern", status: "running", started_at: "2026-12-30T10:00:00Z",
    finished_at: null, attempt: 1, ats: "greenhouse", error: null, dry_run: true, checkpoint: null, lifecycle: null, score: 82, duration_s: null,
    job_status: "applying", answers: {}, screenshot_urls: [], receipt_url: null, confirmation: null, fields_completed: 0, ...over });

  it("cancels from the row, and says so when Submit was already clicked", async () => {
    mockApi({ "/api/applications/page": () => ({ items: [app()] }) }, () => ({ ...NONE, too_late: ["j1"] }));
    wrap(<Applications />);
    await userEvent.click(await screen.findByRole("button", { name: /Cancel application: Process Intern/ }));
    expect(sent).toEqual([{ ids: ["j1"] }]);
    expect(await screen.findByText("Too late to cancel Process Intern at Acme: Submit was already clicked.")).toBeInTheDocument();
  });

  it("cancels from the open application", async () => {
    let cancelling = false;
    const detail = () => ({ job: { ...row({ status: "applying" }), cancelling, description: "" }, application: app(), applications: [app()], questions: [] });
    mockApi({ "/api/applications/page": () => ({ items: [app()] }), "/api/applications/7": detail },
      () => { cancelling = true; return { ...NONE, stopping: ["j1"] }; });
    wrap(<Applications />, "/applications?app=7");
    const panel = within(await screen.findByRole("dialog"));
    await userEvent.click(await panel.findByRole("button", { name: "Cancel application" }));
    expect(await panel.findByRole("button", { name: "Cancelling…" })).toBeDisabled();
    expect(panel.getByRole("status")).toHaveTextContent("It won't be submitted.");
  });

  it("shows a claimed job that has no attempt yet as cancelling", async () => {
    mockApi({ "/api/explorer": () => ({ items: [row({ status: "applying", cancelling: true })] }) }, () => NONE);
    wrap(<Applications />);
    await screen.findByText("Process Intern");
    expect(screen.getAllByText("Cancelling").length).toBeGreaterThan(0);
    expect(screen.queryByRole("button", { name: /Cancel application/ })).toBeNull();
  });

  it("shows a cancelled attempt as cancelled, not failed", async () => {
    mockApi({ "/api/applications/page": () => ({ items: [app({ status: "cancelled", job_status: "queued_review" })] }) }, () => NONE);
    wrap(<Applications />);
    expect((await screen.findAllByText("Cancelled")).length).toBeGreaterThan(0);
    expect(screen.queryByRole("button", { name: /Cancel application/ })).toBeNull();
  });
});

it("cancels everything left in the batch from the header", async () => {
  let active = 3;
  mockApi({ "/api/batch": () => ({ total: 4, done: 4 - active, active, submitted: 0, filled: 1, needs_you: 0, failed: 0, cancelled: 3 - active,
    cancelling: 0, other: 0, live: false, mode: "running", agent_alive: true, started: "x" }) },
  () => { active = 0; return { ...NONE, cancelled: ["a", "b", "c"] }; });
  wrap(<BatchProgress />);
  await userEvent.click(await screen.findByRole("button", { name: /Application progress/ }));
  await userEvent.click(screen.getByRole("button", { name: "Cancel remaining (3)" }));
  expect(sent).toEqual([{ batch: true }]);
  expect(await screen.findByText("Cancelled 3 applications. None will be submitted.")).toBeInTheDocument();
  await waitFor(() => expect(screen.queryByRole("button", { name: /Cancel remaining/ })).toBeNull());
});

it("never claims more than what happened", () => {
  expect(cancelNote({ ...NONE, cancelled: ["a"], too_late: ["b"] })).toEqual({ ok: false,
    text: "Cancelled 1 application. Nothing was submitted. Submit was already clicked for one, so it can't be cancelled." });
  expect(cancelNote({ ...NONE, not_active: ["a"] }).ok).toBe(false);
});
