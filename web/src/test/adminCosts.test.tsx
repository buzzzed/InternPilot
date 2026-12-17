import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import baseline from "./fixtures/cost-baseline.json";
import { CostsTab, type Costs } from "../gateway/Admin";

afterEach(() => vi.unstubAllGlobals());

// The measured December baseline (copy of docs/benchmarks/cost-baseline.json: the image build sees only web/).
const report = {
  ...baseline, unreadable_accounts: 1,
  limits: { daily_ai_usd: 1, daily_ai_usd_platform: 5, monthly_ai_usd_platform: 60, per_application_ai_usd: 0.03 },
  targets: { usd_per_completed_application: 0.01, ceiling_per_application: 0.03, share_without_model: 0.7, gross_margin: 0.8 },
} as unknown as Costs;

it("shows cost per completed application against its target and every breakdown", async () => {
  const fetch = vi.fn().mockResolvedValue(Response.json(report));
  vi.stubGlobal("fetch", fetch);
  render(<QueryClientProvider client={new QueryClient()}><CostsTab /></QueryClientProvider>);
  const per = await screen.findByRole("group", { name: "Per completed application" });
  expect(per.textContent).toContain("$0.014target $0.010 · ceiling $0.030");
  expect(fetch.mock.calls[0]?.[0]).toBe("/gw/admin/costs?days=30");
  for (const t of ["By agent", "By model", "By provider", "By tier", "By account", "Savings against the old routing"]) {
    expect(screen.getByRole("heading", { name: t })).toBeTruthy();
  }
  expect(screen.getByText("claude-opus-5-5")).toBeTruthy();
  expect(screen.getByText(/couldn't be read/)).toBeTruthy();
});
