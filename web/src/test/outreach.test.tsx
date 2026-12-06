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
  groups: [], presets, run: { active: false },
  settings: { daily_cap: 10, per_company: 2, sources: { hunter: false, brave: false } },
  today: { sent: 0, cap: 10 },
  channels: { linkedin_note: { label: "LinkedIn connection note", max_chars: 300 }, linkedin_message: { label: "LinkedIn message", max_chars: 900 }, email: { label: "Email", max_chars: 1200 } },
};
const body = "Hi Jane, I'm a Computer Engineering student and applied for the Firmware Intern role. Open to connecting?";
const withDraft = (opened: string | null = null): OutreachView => ({
  ...base,
  groups: [{
    company: "Acme", applied: true, job: { id: "j1", title: "Firmware Intern" },
    links: [{ label: "University recruiters", url: "https://www.linkedin.com/search/results/people/?keywords=university+recruiter+Acme" }],
    recruiters: [{
      id: 5, name: "Jane Doe", title: "University Recruiter", reason: "Recruits interns and new grads", relevance: 85,
      source: "hunter", linkedin_url: "https://www.linkedin.com/in/jane-doe", has_email: true,
      message: { id: 9, channel: "linkedin_note", subject: null, body, status: "draft", preset_id: 1, edited: false,
        opened_at: opened, sent_at: null, updated_at: null, max_chars: 300 },
    }],
  }],
});

afterEach(() => vi.restoreAllMocks());

describe("Outreach", () => {
  it("starts empty with one obvious next step", async () => {
    mockApi({ "/api/outreach": () => base, "/api/logos": () => ({ companies: {}, pending: 0 }) });
    wrap(<Outreach />);
    expect(await screen.findByText("Say hello to the people who hire interns")).toBeInTheDocument();
    expect(screen.getByText("0 of 10 today")).toBeInTheDocument();
    expect(screen.getAllByRole("button", { name: /New outreach/ }).length).toBeGreaterThan(0);
  });

  it("picks companies and a preset, then starts", async () => {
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
    await userEvent.click((await screen.findAllByRole("button", { name: /New outreach/ }))[0]!);
    const drawer = await screen.findByRole("dialog", { name: "New outreach" });
    await userEvent.click(within(drawer).getByRole("tab", { name: /Applied/ }));
    expect(within(drawer).queryByLabelText("Globex")).not.toBeInTheDocument();
    await userEvent.click(within(drawer).getByLabelText("Acme"));
    await userEvent.click(within(drawer).getByLabelText(/Follow-up after connecting/));
    await userEvent.click(within(drawer).getByRole("button", { name: "Find recruiters at 1 company" }));
    await waitFor(() => expect(starts).toEqual([{ companies: ["Acme"], preset_id: 2 }]));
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
    await userEvent.click(await screen.findByRole("button", { name: /Copy and open profile/ }));
    expect(await screen.findByRole("alert")).toHaveTextContent("today's 10 messages");
    expect(tab.close).toHaveBeenCalled();
  });

  it("guesses a name from a LinkedIn profile link", () => {
    expect(nameFromProfile("https://www.linkedin.com/in/jane-doe-4a1b2c3/")).toBe("Jane Doe");
    expect(nameFromProfile("https://example.com/jane")).toBe("");
  });
});
