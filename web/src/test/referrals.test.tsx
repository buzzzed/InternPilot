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
