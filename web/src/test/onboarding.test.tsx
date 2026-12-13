// A brand-new student's first minutes: an empty profile, postings that all score low, a paused agent, statuses that
// must say what happens next, and the confirm-email page before the app opens.
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactNode } from "react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { ApplyResult } from "../api/types";
import { unlockHint } from "../components/AutoSubmit";
import { StatusBadge } from "../components/ui";
import { ConfirmEmail } from "../gateway/Gate";
import Explore, { EmptyList, missingList, NextStep, queuedNote, shortError } from "../pages/Explore";

function wrap(ui: ReactNode) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(<QueryClientProvider client={qc}><MemoryRouter>{ui}</MemoryRouter></QueryClientProvider>);
}

const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });

function mockApi(routes: Record<string, (url: string, init?: RequestInit) => unknown>) {
  return vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
    const url = String(input);
    const hit = routes[url.split("?")[0]!];
    if (!hit) return json({ detail: `unmocked ${url}` }, 404);
    const out = hit(url, init);
    return out instanceof Response ? out : json(out);
  });
}

afterEach(() => vi.restoreAllMocks());

const NEW_ACCOUNT_MISSING = [
  { id: "resume", label: "Resume (PDF)", section: "resume" },
  { id: "name", label: "Legal first and last name", section: "personal" },
  { id: "email", label: "Email address", section: "personal" },
  { id: "phone", label: "Phone number", section: "personal" },
];
const result = (r: Partial<ApplyResult>): ApplyResult => ({
  count: 0, already_queued: 0, excluded: {}, live: false, mode: "running", agent_alive: true, ...r,
});

describe("Explore for a new account", () => {
  it("explains that everything found scored low because the profile is empty, and offers both ways forward", async () => {
    const statuses: string[][] = [];
    mockApi({
      "/api/explorer": (url) => {
        statuses.push(new URL(url, "http://x").searchParams.getAll("status"));
        return { items: [], total: 0, offset: 0, limit: 200, facets: { ats: {}, status: { skipped: 11, rejected: 1 } } };
      },
      "/api/apply": () => result({ count: 0, profile_missing: NEW_ACCOUNT_MISSING }),
    });
    wrap(<Explore />);
    expect(await screen.findByText("No strong matches yet")).toBeInTheDocument();
    expect(screen.queryByText("No internships yet")).not.toBeInTheDocument();
    expect(screen.getByText(/found 12 internships/)).toBeInTheDocument();
    // The profile notice and the empty state both lead to My Profile.
    expect(await screen.findByTestId("profile-notice")).toHaveTextContent("Finish My Profile before applying.");
    expect(screen.getAllByRole("link", { name: /Set up My Profile/ })[0]).toHaveAttribute("href", "/profile");

    await userEvent.click(screen.getByRole("button", { name: "Show all 12 low matches" }));
    await waitFor(() => expect(statuses.at(-1)?.join(",")).toBe("skipped,rejected"));
  });

  it("still says nothing has been found when discovery has found nothing", () => {
    wrap(<EmptyList facets={{}} profileMissing={undefined} onShowLow={() => {}} />);
    expect(screen.getByText("No internships yet")).toBeInTheDocument();
    expect(screen.queryByRole("link")).not.toBeInTheDocument();
  });

  it("shows a queue error as a warning, not with the success tick", async () => {
    mockApi({
      "/api/explorer": () => ({ items: [{ id: "j1", company: "Acme", title: "Firmware Intern", location: "Austin, TX", remote: 0,
        score: 88, posted_at: null, discovered_at: null, status: "queued_review", lifecycle: null, ats: "greenhouse", apply_url: "",
        url: "", retry_count: 0, source: "greenhouse:acme", matched: [], missing: [], rejections: [], priority: false }],
      total: 1, offset: 0, limit: 200, facets: { ats: {}, status: { queued_review: 1 } } }),
      "/api/apply": (_u, init) => (JSON.parse(String(init!.body)).preview
        ? result({ count: 1 })
        : json({ detail: "Finish your profile first: add your resume, name and email in My Profile." }, 409)),
    });
    wrap(<Explore />);
    const trigger = await screen.findByTestId("apply-all");
    await waitFor(() => expect(trigger).toHaveTextContent("Apply all 1"));
    await userEvent.click(trigger);
    await userEvent.click(screen.getByRole("button", { name: "Queue 1" }));
    const notice = await screen.findByRole("status");
    expect(notice).toHaveTextContent("Finish your profile first");
    expect(notice.querySelector(".success-check")).toBeNull();
  });
});

describe("Explore copy", () => {
  it("tells the student when a paused agent will not start what they just queued", () => {
    expect(queuedNote(result({ count: 3, mode: "paused" }))).toBe("Queued 3 applications · dry run · the agent is paused: resume it from the Agent menu to begin");
    expect(queuedNote(result({ count: 1, mode: "running" }))).toBe("Queued 1 application · dry run");
    expect(queuedNote(result({ count: 1, agent_alive: false }))).toContain("start the agent to begin");
  });

  it("lists missing profile items as written, not lower-cased", () => {
    expect(missingList([{ id: "gpa", label: "GPA at Example Institute of Technology", section: "education" }])).toBe("GPA at Example Institute of Technology");
    expect(missingList(NEW_ACCOUNT_MISSING)).toBe("Resume (PDF); Legal first and last name; Email address and 1 more");
  });

  it("turns Auto Submit's server reason into a next step", () => {
    expect(unlockHint("no successful dry run in the last 14 days")).toBe("unlocks after one application is filled in dry run");
  });
});

describe("Posting sheet next step", () => {
  it("sends a waiting application to Needs Attention", () => {
    wrap(<NextStep status="needs_login" />);
    expect(screen.getByRole("link", { name: "Resolve it in Needs Attention" })).toHaveAttribute("href", "/attention");
  });

  it("says a filled dry run was not submitted and where to see it", () => {
    wrap(<NextStep status="dry_run_ok" />);
    expect(screen.getByTestId("next-step")).toHaveTextContent("Submit was not pressed");
    expect(screen.getByRole("link", { name: "See what was entered" })).toHaveAttribute("href", "/applications");
  });

  it("gives the reason for a retry in one readable line", () => {
    const err = "transient: browser: Error: BrowserType.launch: Executable doesn't exist at /x/chrome\n╔════ banner";
    expect(shortError(err)).toBe("browser: Error: BrowserType.launch: Executable doesn't exist at /x/chrome");
    wrap(<NextStep status="retry_scheduled" error={err} />);
    expect(screen.getByTestId("next-step")).toHaveTextContent("nothing was submitted");
  });

  it("shows nothing for a posting not applied to", () => {
    const { container } = wrap(<NextStep status="queued_review" />);
    expect(container).toBeEmptyDOMElement();
  });
});

describe("Status words", () => {
  it("StatusBadge uses the app's words for job statuses", () => {
    render(<StatusBadge status="dry_run_ok" />);
    expect(screen.getByText("Filled · not submitted")).toBeInTheDocument();
  });
});

describe("Confirm your email", () => {
  it("offers to check again, not a link that can't be sent, when the beta has no email", async () => {
    const fetchMock = mockApi({ "/gw/me": () => json({ detail: "signed out" }, 401) });
    wrap(<ConfirmEmail email="student@example.edu" emailConfigured={false} />);
    expect(screen.queryByRole("button", { name: "Send the link again" })).not.toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Check again" }));
    expect(await screen.findByText(/Not confirmed yet/)).toBeInTheDocument();
    expect(fetchMock.mock.calls.some(([u]) => String(u).includes("/gw/verify/resend"))).toBe(false);
  });

  it("can resend when email is set up", () => {
    wrap(<ConfirmEmail email="student@example.edu" emailConfigured />);
    expect(screen.getByRole("button", { name: "Send the link again" })).toBeInTheDocument();
  });
});
