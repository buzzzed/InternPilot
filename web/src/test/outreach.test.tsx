import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactNode } from "react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import { nameFromProfile, type OutreachView } from "../api/outreach";
import Outreach from "../pages/Outreach";

function wrap(ui: ReactNode) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(<QueryClientProvider client={qc}><MemoryRouter>{ui}</MemoryRouter></QueryClientProvider>);
}
const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });

function mockApi(routes: Record<string, (init?: RequestInit) => unknown>) {
  return vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
    const path = String(input).split("?")[0]!;
    const hit = routes[path];
    if (!hit) return json({ detail: `unmocked ${path}` }, 404);
    return json(hit(init));
  });
}

const presets = [
  { id: 1, name: "Applied, say hello", guidance: "Mention the role I applied to.", channel: "linkedin_note" as const, is_default: 1 },
  { id: 2, name: "Follow-up after connecting", guidance: "Thank them for connecting.", channel: "linkedin_message" as const, is_default: 0 },
];
const base: OutreachView = {
  groups: [], presets, run: { active: false }, research: { companies: 0, usd: 0, avg_seconds: 0 },
  settings: { daily_cap: 10, per_company: 2, research_budget: 5, research: true, sources: { hunter: false, brave: false } },
  today: { sent: 0, cap: 10 },
  channels: { linkedin_note: { label: "LinkedIn connection note", max_chars: 300 }, linkedin_message: { label: "LinkedIn message", max_chars: 900 }, email: { label: "Email", max_chars: 1200 } },
};
const body = "Hi Jane, I'm a Computer Engineering student and applied for the Firmware Intern role. Open to connecting?";
const withDraft = (opened: string | null = null): OutreachView => ({
  ...base,
  groups: [{
    company: "Acme", applied: true, job: { id: "j1", title: "Firmware Intern" },
    links: [{ label: "University recruiters", url: "https://www.linkedin.com/search/results/people/?keywords=university+recruiter+Acme" }],
    research: null,
    recruiters: [{
      id: 5, name: "Jane Doe", title: "University Recruiter", reason: "Recruits interns and new grads", relevance: 85,
      source: "hunter", linkedin_url: "https://www.linkedin.com/in/jane-doe", has_email: true,
      confidence: null, headline: null, location: null, focus: null, doubts: null, checks: [], evidence: [], verified_at: null,
      message: { id: 9, channel: "linkedin_note", subject: null, body, status: "draft", preset_id: 1, edited: false,
        opened_at: opened, sent_at: null, updated_at: null, max_chars: 300 },
    }],
  }],
});

afterEach(() => vi.restoreAllMocks());

describe("Outreach", () => {
  it("offers submitted employers without running research and retries empty results on request", async () => {
    const starts: unknown[] = [];
    const company = "Acme";
    const links = [{ label: "University recruiters", url: "https://www.linkedin.com/search/results/people/?keywords=Acme" }];
    mockApi({
      "/api/logos": () => ({ companies: {}, pending: 0 }),
      "/api/outreach": () => ({ ...base,
        suggestions: [{ company, applied: true, job: { title: "Firmware Intern" }, links, recruiters: [] }],
        run: { active: false, results: [{ company, notes: ["No matching profiles"], links: [] }] },
      }),
      "/api/outreach/start": init => { starts.push(JSON.parse(String(init!.body))); return { active: true }; },
    });
    wrap(<Outreach />);
    expect(await screen.findByText("Firmware Intern")).toBeVisible();
    expect(screen.getByText("No matching profiles")).toBeVisible();
    expect(screen.getByRole("link", { name: /University recruiters/ })).toHaveAttribute("href", links[0]!.url);
    expect(starts).toEqual([]);
    await userEvent.click(screen.getByRole("button", { name: "Search again" }));
    await waitFor(() => expect(starts).toEqual([{ companies: ["Acme"], refresh: true }]));
  });

  it("starts empty with one obvious next step", async () => {
    mockApi({ "/api/outreach": () => base, "/api/logos": () => ({ companies: {}, pending: 0 }) });
    wrap(<Outreach />);
    expect(await screen.findByText("No recruiter profiles yet")).toBeInTheDocument();
    expect(screen.getByText("0 of 10 today")).toBeInTheDocument();
    expect(screen.getAllByRole("button", { name: /Find recruiters/ }).length).toBeGreaterThan(0);
  });

  it("picks companies from history or any typed company, then researches them", async () => {
    const starts: unknown[] = [];
    mockApi({
      "/api/outreach": () => base, "/api/logos": () => ({ companies: {}, pending: 0 }),
      "/api/outreach/companies": () => [
        { company: "Acme", applied: true, jobs: 2, job: { id: "j1", title: "Firmware Intern", score: 90, status: "submitted" }, contacts: 0, drafts: 0, sent: 0 },
        { company: "Globex", applied: false, jobs: 1, job: { id: "j2", title: "Hardware Intern", score: 80, status: "queued_review" }, contacts: 0, drafts: 0, sent: 0 },
      ],
      "/api/outreach/start": (init) => { starts.push(JSON.parse(String(init!.body))); return { active: true }; },
    });
    wrap(<Outreach />);
    await userEvent.click((await screen.findAllByRole("button", { name: /Find recruiters/ }))[0]!);
    const drawer = await screen.findByRole("dialog", { name: "Find recruiters" });
    await userEvent.click(within(drawer).getByRole("tab", { name: /Applied/ }));
    expect(within(drawer).queryByLabelText("Globex")).not.toBeInTheDocument();
    await userEvent.click(within(drawer).getByLabelText("Acme"));
    await userEvent.type(within(drawer).getByLabelText("Search or add a company"), "NVIDIA");
    await userEvent.click(within(drawer).getByRole("button", { name: /Add “NVIDIA”/ }));
    expect(within(drawer).getByLabelText("NVIDIA")).toBeChecked();
    await userEvent.click(within(drawer).getByRole("button", { name: "Find recruiters at 2 companies" }));
    await waitFor(() => expect(starts).toEqual([{ companies: ["Acme", "NVIDIA"] }]));
  });

  it("lists profiles under companies before opening any draft", async () => {
    mockApi({ "/api/outreach": () => withDraft(), "/api/logos": () => ({ companies: {}, pending: 0 }) });
    wrap(<Outreach />);
    const company = await screen.findByRole("region", {name: "Acme"});
    expect(within(company).getByRole("link", { name: /LinkedIn profile for Jane Doe/ }))
      .toHaveAttribute("href", "https://www.linkedin.com/in/jane-doe");
    expect(screen.queryByRole("button", {name:/Copy and open/})).toBeNull();
  });

  it("copies the note and opens the recruiter's profile in a new tab, then asks whether it was sent", async () => {
    let view = withDraft();
    const opens: string[] = [];
    mockApi({
      "/api/outreach": () => view, "/api/logos": () => ({ companies: {}, pending: 0 }),
      "/api/outreach/messages/9/open": () => { opens.push("open"); view = withDraft("2026-12-06T12:00:00Z"); return { url: "https://www.linkedin.com/in/jane-doe", body, subject: null, channel: "linkedin_note", profile: true, sent_today: 1, cap: 10 }; },
    });
    const writeText = vi.fn().mockResolvedValue(undefined);
    Object.defineProperty(navigator, "clipboard", { value: { writeText }, configurable: true });
    const tab = { opener: {}, location: { href: "about:blank" }, close: vi.fn() };
    const openSpy = vi.spyOn(window, "open").mockReturnValue(tab as unknown as Window);
    wrap(<Outreach />);
    await userEvent.click(await screen.findByRole("tab", {name: /Messages/}));
    expect(await screen.findByText("Jane Doe")).toBeInTheDocument();
    expect(screen.getByText(`${body.length} / 300`)).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: /Copy and open profile/ }));
    await waitFor(() => expect(tab.location.href).toBe("https://www.linkedin.com/in/jane-doe"));
    expect(writeText).toHaveBeenCalledWith(body);
    expect(openSpy).toHaveBeenCalledWith("about:blank", "_blank");
    expect(tab.opener).toBeNull();
    expect(opens).toEqual(["open"]);
    expect(await screen.findByRole("button", { name: /I sent it/ })).toBeInTheDocument();
  });

  it("closes the blank tab and explains when today's limit is reached", async () => {
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const path = String(input).split("?")[0]!;
      if (path === "/api/outreach/messages/9/open") return json({ detail: "That's today's 10 messages." }, 429);
      if (path === "/api/outreach") return json(withDraft());
      return json({ companies: {}, pending: 0 });
    });
    Object.defineProperty(navigator, "clipboard", { value: { writeText: vi.fn().mockResolvedValue(undefined) }, configurable: true });
    const tab = { opener: {}, location: { href: "about:blank" }, close: vi.fn() };
    vi.spyOn(window, "open").mockReturnValue(tab as unknown as Window);
    wrap(<Outreach />);
    await userEvent.click(await screen.findByRole("tab", {name: /Messages/}));
    await userEvent.click(await screen.findByRole("button", { name: /Copy and open profile/ }));
    expect(await screen.findByRole("alert")).toHaveTextContent("today's 10 messages");
    expect(tab.close).toHaveBeenCalled();
  });

  it("shows why a researched recruiter was kept, and writes messages for the ones you select", async () => {
    const drafts: unknown[] = [];
    const researched: OutreachView = {
      ...base,
      groups: [{
        company: "Acme", applied: true, job: { id: "j1", title: "Firmware Intern" }, links: [],
        research: { started_at: new Date().toISOString(), seconds: 41, searches: 11, cost_usd: 0.52, kept: 2, candidates: 3,
          dropped: [{ name: "Old Recruiter", why: "marked as a former employee" }], notes: "Two university recruiters." },
        recruiters: [
          { id: 5, name: "Jane Doe", title: "University Recruiter", reason: "Recruits interns and new grads", relevance: 95,
            source: "research", linkedin_url: "https://www.linkedin.com/in/jane-doe", has_email: false, confidence: "verified",
            headline: "University Recruiter - Acme", location: "Austin, TX", focus: "university", doubts: null,
            checks: ["LinkedIn profile link appeared in the search results", "LinkedIn headline shows Acme"],
            evidence: [{ url: "https://www.linkedin.com/in/jane-doe", title: "Jane Doe - University Recruiter - Acme" },
              { url: "https://acme.com/careers/team", title: "Meet the team" }],
            verified_at: new Date().toISOString(), message: null },
          { id: 6, name: "Sam Lee", title: "Technical Recruiter", reason: "Technical recruiter", relevance: 45,
            source: "research", linkedin_url: "https://www.linkedin.com/in/sam-lee", has_email: false, confidence: "unconfirmed",
            headline: "Acme", location: null, focus: "technical", doubts: "Headline doesn't show a title.", checks: [], evidence: [],
            verified_at: null, message: null },
        ],
      }],
    };
    mockApi({
      "/api/outreach": () => researched, "/api/logos": () => ({ companies: {}, pending: 0 }),
      "/api/outreach/draft": (init) => { drafts.push(JSON.parse(String(init!.body))); return { drafted: [9, 10], skipped: [] }; },
    });
    wrap(<Outreach />);
    await userEvent.click(await screen.findByRole("tab", {name: /Messages/}));
    expect(await screen.findByText("Jane Doe")).toBeInTheDocument();
    expect(screen.getByText("Verified")).toBeInTheDocument();
    expect(screen.getByText("Unconfirmed")).toBeInTheDocument();
    expect(screen.getByText(/2 of 3 people passed verification · 11 searches/)).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: /1 left out/ }));
    expect(screen.getByText(/marked as a former employee/)).toBeInTheDocument();
    await userEvent.click(screen.getAllByRole("button", { name: /Why this person/ })[0]!);
    expect(screen.getByText("LinkedIn headline shows Acme")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: /acme\.com/ })).toHaveAttribute("href", "https://acme.com/careers/team");

    await userEvent.click(screen.getByLabelText("Select Jane Doe"));
    await userEvent.click(screen.getByLabelText("Select Sam Lee"));
    const bar = screen.getByRole("region", { name: "Write messages" });
    await userEvent.selectOptions(within(bar).getByLabelText("Preset"), "2");
    await userEvent.click(within(bar).getByRole("button", { name: "Write 2 messages" }));
    await waitFor(() => expect(drafts).toEqual([{ contact_ids: [5, 6], preset_id: 2 }]));
  });

  it("guesses a name from a LinkedIn profile link", () => {
    expect(nameFromProfile("https://www.linkedin.com/in/jane-doe-4a1b2c3/")).toBe("Jane Doe");
    expect(nameFromProfile("https://example.com/jane")).toBe("");
  });
});
