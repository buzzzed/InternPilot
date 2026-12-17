import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import Referrals from "../pages/outreach/Referrals";

const json = (body: unknown) => new Response(JSON.stringify(body), { status: 200, headers: { "Content-Type": "application/json" } });
afterEach(() => vi.restoreAllMocks());

describe("Referrals", () => {
  it("adds a confirmed referral to the profile and explains the default No", async () => {
    let referrals: unknown[] = [];
    const puts: unknown[] = [];
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
      const path = String(input).split("?")[0]!;
      if (path === "/api/logos") return json({ companies: {}, pending: 0 });
      if (path === "/api/profile/referrals" && init?.method === "PUT") {
        const body = JSON.parse(String(init.body)) as { value: unknown[] };
        puts.push(body.value); referrals = body.value;
      }
      return json({ profile: { referrals }, editable: ["referrals"] });
    });
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(<QueryClientProvider client={qc}><MemoryRouter><Referrals /></MemoryRouter></QueryClientProvider>);
    expect(await screen.findByText("No confirmed referrals")).toBeInTheDocument();
    await userEvent.type(screen.getByLabelText("Company"), "Acme Robotics");
    await userEvent.type(screen.getByLabelText("Who referred you"), "Sam Rivera");
    await userEvent.click(screen.getByRole("button", { name: /Add referral/ }));
    await waitFor(() => expect(puts).toEqual([[{ company: "Acme Robotics", name: "Sam Rivera", email: "", relationship: "" }]]));
    expect(await screen.findByText(/Referred by Sam Rivera/)).toBeInTheDocument();
  });
});

describe("FlightReport", () => {
  it("shows the period's numbers, the estimate's basis and next actions", async () => {
    const { FlightReport } = await import("../components/FlightReport");
    const calls: string[] = [];
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const url = String(input); calls.push(url);
      if (url.startsWith("/api/logos")) return json({ companies: {}, pending: 0 });
      return json({
        hours: url.includes("168") ? 168 : 24, discovered: 12, qualified: 4,
        top_matches: [{ id: "j1", company: "Acme", title: "Firmware Intern", score: 88.4, location: null }],
        submitted: 2, prepared: 1, failed: 0, uncertain: 0, needs_review: 3, recruiters_found: 0,
        responses: { interview: 1 }, upcoming: [], time_saved_minutes: 60,
        time_saved_basis: "20 minutes per application filled for you (an estimate)",
        next_actions: [{ label: "Clear 3 items in Needs Attention", to: "/attention" }],
      });
    });
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(<QueryClientProvider client={qc}><MemoryRouter><FlightReport /></MemoryRouter></QueryClientProvider>);
    expect(await screen.findByText("1 h")).toBeInTheDocument();
    expect(screen.getByText(/20 minutes per application filled for you \(an estimate\)/)).toBeInTheDocument();
    expect(screen.getByRole("link", { name: /Clear 3 items in Needs Attention/ })).toHaveAttribute("href", "/attention");
    expect(screen.getByText("Acme · Firmware Intern")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "This week" }));
    await waitFor(() => expect(calls.some((u) => u.includes("hours=168"))).toBe(true));
  });
});
