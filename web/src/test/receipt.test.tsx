import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { ApplicationView } from "../api/types";
import { ApplicationReceipt } from "../components/ApplicationReceipt";
import Applications from "../pages/Applications";

const motion = vi.hoisted(() => ({ start: vi.fn(), revert: vi.fn() }));
vi.mock("gsap", () => ({
  gsap: {
    context(callback: () => void) { callback(); return { revert: motion.revert }; },
    timeline: motion.start.mockReturnValue({ from: vi.fn().mockReturnThis(), fromTo: vi.fn() }),
  },
}));

const job = { id: "demo", company: "Sample Works", title: "Process Intern", location: "Denver" };
const attempt: ApplicationView = {
  id: 7, job_id: job.id, status: "submitted", started_at: "2026-12-12T16:04:00Z",
  finished_at: "2026-12-12T16:07:00Z", attempt: 1, ats: "sample", confirmation: null,
  error: null, dry_run: false, checkpoint: null, answers: {}, duration_s: 180, fields_completed: 0,
  screenshot_urls: [], receipt_url: null,
  evidence: { verification: { verdict: "confirmed", kinds: ["reference_number"], at: "2026-12-12T16:06:57Z", confirmation: "DEMO-72" } },
};

function client() {
  const cache = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity } } });
  cache.setQueryData(["logos"], { companies: {}, pending: 0 });
  return cache;
}

function setup(initial: Partial<ApplicationView> = {}, reduced = false) {
  const cache = client();
  vi.stubGlobal("matchMedia", () => ({ matches: reduced, addEventListener: vi.fn(), removeEventListener: vi.fn() }));
  const summary = (patch: Partial<ApplicationView>) => (
    <QueryClientProvider client={cache}>
      <ApplicationReceipt application={{ ...attempt, ...patch }} job={job}>Ordinary summary</ApplicationReceipt>
    </QueryClientProvider>
  );
  const view = render(summary(initial));
  return { ...view, change: (patch: Partial<ApplicationView>) => view.rerender(summary(patch)) };
}

afterEach(() => {
  vi.restoreAllMocks();
  vi.clearAllMocks();
  vi.unstubAllGlobals();
});

describe("Submission receipt", () => {
  it("records the employer, role, reference and actual verification time without replaying history", () => {
    setup();
    const receipt = within(screen.getByRole("article", { name: "Application receipt" }));
    expect(receipt.getByRole("status")).toHaveTextContent("Submission confirmed");
    expect(receipt.getByText("Process Intern")).toBeVisible();
    expect(receipt.getByText(/Sample Works/)).toBeVisible();
    expect(receipt.getByText("DEMO-72")).toBeVisible();
    expect(receipt.getByText(/2026/)).toHaveAttribute("datetime", attempt.evidence!.verification!.at);
    expect(motion.start).not.toHaveBeenCalled();
  });

  it("does not invent a reference or mistake a start time for a submission time", () => {
    setup({ evidence: { verification: { verdict: "confirmed", kinds: ["confirmation_message"] } }, finished_at: null });
    expect(screen.queryByText("Reference")).toBeNull();
    expect(screen.getByText("Time unavailable")).toBeVisible();
  });

  it("requires a matching, live, submitted attempt with a confirmed portal verdict", () => {
    const { change } = setup({ status: "running" });
    for (const patch of [
      { status: "queued_auto" }, { status: "uncertain" }, { status: "dry_run_ok" }, { status: "failed" },
      { dry_run: true }, { evidence: undefined }, { job_id: "other" },
      { evidence: { verification: { verdict: "uncertain" as const, kinds: [] } } },
    ]) {
      change(patch);
      expect(screen.queryByRole("article")).toBeNull();
    }
    expect(motion.start).not.toHaveBeenCalled();
  });

  it("issues once for an observed transition on the same attempt, with unmount cleanup", async () => {
    const { change, unmount } = setup({ status: "running" });
    change({});
    await waitFor(() => expect(motion.start).toHaveBeenCalledTimes(1));
    change({ confirmation: "DEMO-72" });
    expect(motion.start).toHaveBeenCalledTimes(1);
    unmount();
    expect(motion.revert).toHaveBeenCalledTimes(1);
  });

  it("keeps the receipt static with reduced motion", async () => {
    const { change } = setup({ status: "running" }, true);
    change({});
    await vi.dynamicImportSettled();
    expect(screen.getByText("Submission confirmed")).toBeVisible();
    expect(motion.start).not.toHaveBeenCalled();
  });

  it("keeps a manually resolved attempt distinct and opens its history by keyboard", async () => {
    const manual = { ...attempt, status: "uncertain", evidence: { verification: { verdict: "uncertain", kinds: [] } } };
    const fetchMock = vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const path = String(input);
      const detail = { job: { ...job, status: "submitted", url: "https://example.test" }, application: manual,
        stop: { kind: "submitted", why: "The portal confirmed it." }, questions: [], applications: [manual] };
      if (path === "/api/applications/7") return Response.json(detail);
      if (path.startsWith("/api/applications/page")) return Response.json({ items: [{ ...manual, ...job, id: 7, job_status: "submitted" }] });
      return Response.json({ items: [] });
    });
    render(<QueryClientProvider client={client()}><MemoryRouter><Applications /></MemoryRouter></QueryClientProvider>);
    await screen.findByRole("link", { name: /Process Intern/ });
    await userEvent.click(screen.getByRole("button", { name: "Submitted" }));
    const link = await screen.findByRole("link", { name: /Process Intern/ });
    link.focus();
    await userEvent.keyboard("{Enter}");
    const panel = within(await screen.findByRole("dialog"));
    expect(await panel.findByText("Marked submitted")).toBeVisible();
    expect(panel.queryByText(/The portal confirmed it/)).toBeNull();
    expect(panel.queryByRole("article")).toBeNull();
    expect(fetchMock.mock.calls.filter(([path]) => String(path).startsWith("/api/explorer"))).toHaveLength(1);
  });

  it.each([
    ["enforce", "An automatic Submit pauses until you confirm."],
    ["shadow", "This is a trial: nothing was held back or changed."],
  ] as const)("shows which answers are marked Check this, and why (%s)", async (mode, note) => {
    const dry: ApplicationView = { ...attempt, status: "dry_run_ok", dry_run: true, answers: { "Can you travel?": "Yes", Email: "a@example.test" },
      answer_sources: { "Can you travel?": "kb", Email: "profile" },
      evidence: { confidence: { mode, answers: [
        { question: "Can you travel?", level: "medium", score: 0.6, reasons: ["The question was worded differently"], required: true, action: "check" },
        { question: "Email", level: "high", score: 0.92, reasons: ["From your profile"], required: true, action: "fill" },
      ] } } };
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const path = String(input);
      if (path === "/api/applications/7") return Response.json({ job: { ...job, status: "dry_run_ok", url: "https://example.test" }, application: dry, questions: [], applications: [dry] });
      if (path.startsWith("/api/applications/page")) return Response.json({ items: [{ ...dry, ...job, id: 7, job_status: "dry_run_ok" }] });
      return Response.json({ items: [] });
    });
    render(<QueryClientProvider client={client()}><MemoryRouter initialEntries={["/applications?app=7"]}><Applications /></MemoryRouter></QueryClientProvider>);
    const panel = within(await screen.findByRole("dialog"));
    expect(await panel.findByText(`1 answer is marked Check this. ${note}`)).toBeVisible();
    expect(panel.getAllByText("Check this")).toHaveLength(1);
    expect(panel.getByText(/The question was worded differently/)).toBeVisible();
    expect(panel.queryByText(/0\.6|60%|From your profile/)).toBeNull();
  });
});
