import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { Outcomes, type OutcomesView } from "../components/Outcomes";

const json = (body: unknown) => new Response(JSON.stringify(body), { status: 200, headers: { "Content-Type": "application/json" } });
afterEach(() => vi.restoreAllMocks());
const rates = (n: number, r: number, i: number) => ({ applications: n, responses: r, interviews: i, response_rate: n ? r / n : null, interview_rate: n ? i / n : null, thin: n < 10 });
const view = (n: number): OutcomesView => ({
  totals: { ...rates(n, 3, 1), offers: 0, rejections: 1 },
  by_resume: n ? [{ resume: "tailored", ...rates(4, 2, 1) }, { resume: "uploaded", ...rates(12, 1, 0) }] : [],
  by_score: [], by_platform: [],
  outreach: { companies_messaged: 2, replied: 1, reply_rate: 0.5, thin: true },
  latency_hours: { median: 6, n }, days_to_first_reply: { median: 2, n: 1 }, min_n: 10,
});
const mount = (ui: React.ReactNode) => render(<QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>{ui}</QueryClientProvider>);

it("compares résumé versions and flags groups too small to read", async () => {
  vi.spyOn(globalThis, "fetch").mockResolvedValue(json(view(16)));
  mount(<Outcomes />);
  expect(await screen.findByText("By résumé")).toBeInTheDocument();
  expect(screen.getByText("tailored").parentElement).toHaveTextContent("(too few to compare)");
  expect(screen.getByText("uploaded").parentElement).not.toHaveTextContent("too few");
  expect(screen.getByText("1 of 2 companies messaged")).toBeInTheDocument();
});

it("stays out of the Applications page until something was submitted", async () => {
  vi.spyOn(globalThis, "fetch").mockResolvedValue(json(view(0)));
  const { container } = mount(<Outcomes compact />);
  await new Promise((r) => setTimeout(r, 50));
  expect(container).toBeEmptyDOMElement();
});
