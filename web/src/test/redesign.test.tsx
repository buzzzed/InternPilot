import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactNode } from "react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { Attention as AttentionData } from "../api/types";
import Attention from "../pages/Attention";
import { SavedAnswers } from "../pages/profile/SavedAnswers";
import Explore from "../pages/Explore";
import { attentionCount, statusView } from "../lib/status";

function wrap(ui: ReactNode) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(<QueryClientProvider client={qc}><MemoryRouter>{ui}</MemoryRouter></QueryClientProvider>);
}

const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });

/** Route fetch by path; records every call. */
function mockApi(routes: Record<string, (init?: RequestInit) => unknown>) {
  return vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
    const path = String(input).split("?")[0]!;
    const hit = routes[path];
    if (!hit) return json({ detail: `unmocked ${path}` }, 404);
    return json(hit(init));
  });
}

const emptyAttention: AttentionData = {
  authentication: [], verification: [], questions: [], uncertain: [], failed: [], retries: [],
  counts: { authentication: 0, verification: 0, questions: 0, uncertain: 0, failed: 0, retries: 0 },
};

afterEach(() => vi.restoreAllMocks());

describe("statusView", () => {
  it("never lets a filled dry run read as submitted", () => {
    expect(statusView("dry_run_ok").label).toBe("Filled · not submitted");
    expect(statusView("submitted").label).toBe("Submitted");
    expect(statusView("dry_run_ok").tone).not.toBe(statusView("submitted").tone);
  });

  it("falls back to readable text for unknown statuses", () => {
    expect(statusView("some_new_state").label).toBe("some new state");
    expect(statusView(null).label).toBe("—");
  });
});

describe("attentionCount", () => {
  it("counts only items that need the person, not scheduled retries", () => {
    expect(attentionCount({ authentication: 1, verification: 2, questions: 3, uncertain: 1, failed: 4, retries: 9 })).toBe(11);
    expect(attentionCount(undefined)).toBe(0);
  });
});

describe("Needs Attention", () => {
  it("shows the caught-up state when nothing is waiting", async () => {
    mockApi({ "/api/attention": () => emptyAttention });
    wrap(<Attention />);
    expect(await screen.findByText("You're all caught up.")).toBeInTheDocument();
  });

  it("keeps parked questions and failures out of the way when InternPilot answers for the person", async () => {
    const paused = { job_id: "q1", company: "Acme", title: "Firmware Intern", status: "needs_input",
      questions: [{ id: 1, question: "Do you agree to arbitration?", field_type: "select", options: ["Yes", "No"], reason: "attestation", sensitive: true }] };
    const captcha = { id: "c1", company: "Beta", title: "Robotics Intern",
      stop: { kind: "verify", title: "Human check needed", why: "A CAPTCHA stopped the form.", need: "Open the browser.", next: "" } };
    const failed = { ...captcha, id: "f1", title: "Broken Intern" };
    mockApi({ "/api/attention": () => ({ ...emptyAttention, asks: false, questions: [paused], verification: [captcha], failed: [failed],
      counts: { ...emptyAttention.counts, items: 1 } }) });
    wrap(<Attention />);
    expect(await screen.findByText("1 item waiting for you.")).toBeVisible();
    expect(screen.getByText("A CAPTCHA stopped the form.")).toBeVisible();
    expect(screen.queryByText("Do you agree to arbitration?")).not.toBeInTheDocument();
    expect(screen.queryByText("Broken Intern")).not.toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Answer in Profile" })).toHaveAttribute("href", "/profile?section=answers");
    expect(screen.getByRole("link", { name: "Review in Applications" })).toHaveAttribute("href", "/applications?show=failed");
  });

  it("offers to pick up older stopped applications as dry runs, and only runs them on a click", async () => {
    const plan = { actionable: 1, rechecks: 1, steps: [
      { job_id: "j9", company: "Acme", title: "Test Intern", status: "queued_review", action: "recheck_dry_run",
        why: "Nothing was submitted. Re-checked as a dry run.", questions_closed: [], questions_left: 0 },
      { job_id: "j8", company: "Beta", title: "Other Intern", status: "submit_uncertain", action: "person",
        why: "Only you can say whether it went through.", questions_closed: [], questions_left: 0 },
    ] };
    const fetchMock = mockApi({ "/api/attention": () => emptyAttention, "/api/recovery": () => plan });
    wrap(<Attention />);
    expect(await screen.findByText(/1 older application can be re-checked as a dry run/)).toBeInTheDocument();
    expect(screen.getByText(/Nothing is submitted/)).toBeInTheDocument();
    expect(screen.queryByText("Other Intern")).not.toBeInTheDocument();  // the person's items are not offered here
    expect(fetchMock.mock.calls.some(([, init]) => init?.method === "POST")).toBe(false);
    await userEvent.click(screen.getByRole("button", { name: "Pick these up" }));
    await waitFor(() => expect(fetchMock.mock.calls.some(([u, init]) => String(u) === "/api/recovery" && init?.method === "POST")).toBe(true));
  });

  it("keeps a failed role and its retry action together and refreshes its status", async () => {
    let retried = false;
    const fetchMock = mockApi({
      "/api/attention": () => retried ? emptyAttention : {
        ...emptyAttention, counts: { ...emptyAttention.counts, failed: 1 },
        failed: [{ id: "failed1", company: "Acme", title: "Controls Intern",
          stop: { why: "The portal timed out.", need: "Retry the form.", next: "Nothing sent." } }],
      },
      "/api/jobs/failed1/action": () => { retried = true; return { ok: true }; },
    });
    wrap(<Attention />);
    expect(await screen.findByText("The portal timed out.")).toBeVisible();
    await userEvent.click(screen.getByRole("button", { name: "Retry" }));
    expect(await screen.findByText("You're all caught up.")).toBeVisible();
    const call = fetchMock.mock.calls.find(([url]) => String(url).endsWith("/failed1/action"));
    expect(JSON.parse(String(call?.[1]?.body))).toEqual({ action: "retry" });
  });

  it("groups identical prompts by employer and offers editable evidence without saving it", async () => {
    const groups = ["Example", "Example", "Second"].map((company, i) => ({
      job_id: String(i), company, title: "Role " + i, status: "needs_input",
      questions: [{ id: i, question: "Two projects", field_type: "textarea", options: [], reason: "unknown",
        sensitive: false, suggestion: "First project" }],
    }));
    const requests = mockApi({ "/api/attention": () => ({ ...emptyAttention, questions: groups, counts: { questions: 3 } }) });
    wrap(<Attention />);
    expect(await screen.findByText(/One answer covers all 2 roles/)).toBeVisible();
    const fields = screen.getAllByRole("textbox");
    expect(fields).toHaveLength(2);
    await userEvent.click(screen.getAllByText("Use project details")[0]!);
    expect(fields[0]).toHaveValue("First project");
    expect(fields[1]).toHaveValue("");
    expect(requests.mock.calls.some(([u]) => String(u).startsWith("/api/questions/"))).toBe(false);
  });

  it("shows answers written by AI beside the questions still waiting, labelled as such", async () => {
    const group = {
      job_id: "w1", company: "Example Robotics", title: "Software Intern", status: "needs_input",
      questions: [{ id: 2, question: "Tell us about a time you failed.", field_type: "textarea", options: [],
        reason: "personal_story", sensitive: false }],
      written: [{ id: 1, question: "Why this internship?", answer: "On SensorBot, I built a Raspberry Pi robot.",
        source: "ai" }],
      waiting_on_writer: false,
    };
    mockApi({ "/api/attention": () => ({ ...emptyAttention, questions: [group], counts: { questions: 1 } }) });
    wrap(<Attention />);
    expect(await screen.findByText(/1 answer written by AI from your verified facts/)).toBeVisible();
    await userEvent.click(screen.getByText(/1 answer written by AI/));
    expect(screen.getByText("Written by AI")).toBeVisible();
    expect(screen.getByText(/I built a Raspberry Pi robot/)).toBeVisible();
  });

  it("says nothing is needed when only the writer is waiting", async () => {
    const group = {
      job_id: "w2", company: "Example Robotics", title: "Software Intern", status: "needs_input",
      questions: [{ id: 3, question: "Why us?", field_type: "textarea", options: [], reason: "writing_unavailable",
        sensitive: false }],
      written: [], waiting_on_writer: true,
    };
    mockApi({ "/api/attention": () => ({ ...emptyAttention, questions: [group], counts: { questions: 0 } }) });
    wrap(<Attention />);
    expect(await screen.findByText(/1 waits for AI writing to come back, then continues by itself/)).toBeVisible();
  });

  it("offers the same editable evidence and answer action in Profile", async () => {
    const q = { id: 9, question: "Share two projects", field_type: "textarea", options: [], reason: "unknown", sensitive: false };
    const requests = mockApi({
      "/api/attention": () => ({ ...emptyAttention, questions: [{ questions: [{ ...q, suggestion: "Two examples" }] }] }),
      "/api/answers": () => [], "/api/questions/9": () => ({ ok: true, resumed: [] }),
    });
    wrap(<SavedAnswers open={[{ ...q, applications: 2, companies: ["Example"], category: "other", scope: "company:example" }]} />);
    expect(screen.getByText(/Only for this employer/)).toBeVisible();
    await userEvent.click(await screen.findByText("Use project details"));
    const field = screen.getByLabelText(q.question);
    expect(field.tagName).toBe("TEXTAREA");
    expect(field).toHaveValue("Two examples");
    await userEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(requests.mock.calls.filter(([url]) => url === "/api/questions/9")).toHaveLength(1));
  });

  const checking = (proposed: string, options: string[]): AttentionData => ({
    ...emptyAttention,
    questions: [{
      job_id: "j1", company: "Acme", title: "Firmware Intern", status: "needs_input",
      questions: [{ id: 8, question: "Can you work weekends?", field_type: "select", options, reason: "check", sensitive: false,
        proposed, why: ["The wording is different from the question you answered"] }],
    }],
    counts: { ...emptyAttention.counts, questions: 1 },
  });

  it("shows a Check this answer with its reason, and confirms it as it stands", async () => {
    const fetchMock = mockApi({ "/api/attention": () => checking("Yes", ["Yes", "No"]), "/api/questions/8": () => ({ ok: true, resumed: [] }) });
    wrap(<Attention />);
    const group = await screen.findByRole("group", { name: "Can you work weekends?" });
    expect(screen.getByText("Check this")).toBeInTheDocument();
    expect(within(group).getByText("Yes")).toBeInTheDocument();
    expect(within(group).getByText(/Why it was flagged: The wording is different/)).toBeInTheDocument();
    expect(document.body.textContent).not.toMatch(/\d%/);
    await userEvent.click(within(group).getByRole("button", { name: "Confirm answer" }));
    await waitFor(() => expect(fetchMock.mock.calls.some(([u]) => String(u) === "/api/questions/8")).toBe(true));
    const [, init] = fetchMock.mock.calls.find(([u]) => String(u) === "/api/questions/8")!;
    expect(JSON.parse(String(init!.body))).toEqual({ answer: "Yes" });
  });

  it("lets a Check this answer be changed, starting from what InternPilot had", async () => {
    const fetchMock = mockApi({ "/api/attention": () => checking("Yes", ["Yes", "No"]), "/api/questions/8": () => ({ ok: true, resumed: [] }) });
    wrap(<Attention />);
    await userEvent.click(await screen.findByRole("button", { name: "Change it" }));
    const field = screen.getByLabelText("Can you work weekends?");
    expect(field).toHaveValue("Yes");
    await userEvent.selectOptions(field, "No");
    await userEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(fetchMock.mock.calls.some(([u]) => String(u) === "/api/questions/8")).toBe(true));
    const [, init] = fetchMock.mock.calls.find(([u]) => String(u) === "/api/questions/8")!;
    expect(JSON.parse(String(init!.body))).toEqual({ answer: "No" });
  });

  it("explains a question and saves the answer to the server", async () => {
    const data: AttentionData = {
      ...emptyAttention,
      questions: [{
        job_id: "j1", company: "Acme", title: "Firmware Intern", status: "needs_input",
        questions: [{ id: 7, question: "Are you authorized to work in the US?", field_type: "text", options: [], reason: "attestation", sensitive: true }],
      }],
      counts: { ...emptyAttention.counts, questions: 1 },
    };
    const fetchMock = mockApi({ "/api/attention": () => data, "/api/questions/7": () => ({ ok: true }) });
    wrap(<Attention />);
    expect(await screen.findByText("Acme")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Answer questions in Profile" })).toHaveAttribute("href", "/profile?section=answers");
    expect(screen.getByText("Attestation")).toBeInTheDocument();
    expect(screen.getByText(/never guesses these/)).toBeInTheDocument();
    const save = screen.getByRole("button", { name: "Save" });
    expect(save).toBeDisabled();
    await userEvent.type(screen.getByLabelText("Are you authorized to work in the US?"), "Yes");
    await userEvent.click(save);
    await waitFor(() => expect(fetchMock.mock.calls.some(([u]) => String(u) === "/api/questions/7")).toBe(true));
    const [, init] = fetchMock.mock.calls.find(([u]) => String(u) === "/api/questions/7")!;
    expect(JSON.parse(String(init!.body))).toEqual({ answer: "Yes" });
  });
});

describe("Explore · Apply all", () => {
  it("shows how many will be queued, then queues exactly the current filter", async () => {
    const applyBodies: Array<Record<string, unknown>> = [];
    mockApi({
      "/api/explorer": () => ({ items: [], total: 0, offset: 0, limit: 200, facets: { ats: {} } }),
      "/api/apply": (init) => {
        const body = JSON.parse(String(init!.body));
        applyBodies.push(body);
        return { count: 7, already_queued: 0, excluded: {}, live: false, mode: "running", agent_alive: true };
      },
    });
    wrap(<Explore />);
    const trigger = await screen.findByTestId("apply-all");
    await waitFor(() => expect(trigger).toHaveTextContent("Apply all 7"));
    // The count comes from a preview: nothing is queued yet.
    expect(applyBodies.every((b) => b.preview === true)).toBe(true);

    await userEvent.click(trigger);
    expect(screen.getByRole("heading", { name: "Queue 7 internships?" })).toBeInTheDocument();
    expect(screen.getByText(/Dry run is on/)).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Queue 7" }));

    await waitFor(() => expect(applyBodies.some((b) => !b.preview)).toBe(true));
    const real = applyBodies.find((b) => !b.preview)!;
    expect(real.ids).toBeUndefined();
    expect(real.status).toContain("queued_review");
    expect(await screen.findByRole("status")).toHaveTextContent("Queued 7 applications");
  });
});

describe("Explore · Refresh internships", () => {
  it("asks the agent to discover (never to apply) and reports when the new list is in", async () => {
    const calls: string[] = [];
    let finished = 100;
    let running = false;
    const status = () => ({
      interval_minutes: 60, last_success: finished, pending: false, mode: "paused",
      last_run: { ok: true, finished, seconds: 3, new: 4, changed: 1, expired: 0, boards: 10, board_errors: 0, errors: 0, fetched: 40 },
      progress: { running, phase: running ? "employer boards" : "done", done: 3, total: 10, new: 1, started: 0 },
      directory: { employers: 10, failing: 0, disabled: 0, with_internships: 8, never_read: 0, by_ats: {} },
      community: { enabled: false, last_read: null, error: null, stats: null },
    });
    mockApi({
      "/api/explorer": () => ({ items: [], total: 0, offset: 0, limit: 200, facets: { ats: {} } }),
      "/api/apply": (init) => { if (!JSON.parse(String(init!.body)).preview) calls.push("apply"); return { count: 0, already_queued: 0, excluded: {}, live: false, mode: "paused", agent_alive: true }; },
      "/api/discovery": () => status(),
      "/api/discovery/run": () => {
        calls.push("discover");
        running = true;
        setTimeout(() => { running = false; finished = Date.now() / 1000 + 5; }, 50); // the agent finishes discovering and scoring
        return { ok: true };
      },
    });
    wrap(<Explore />);
    const btn = await screen.findByRole("button", { name: /Refresh internships/ });
    await waitFor(() => expect(btn).toBeEnabled());
    await userEvent.click(btn);
    expect(calls).toEqual(["discover"]);
    expect(await screen.findByRole("status", {}, { timeout: 8000 })).toHaveTextContent("Internships refreshed: 4 new");
    expect(screen.getByRole("button", { name: /Refresh internships/ })).toBeEnabled();
  });
});
