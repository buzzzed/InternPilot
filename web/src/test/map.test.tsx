import { describe, it, expect, vi, afterEach } from "vitest";
import { fireEvent, render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { QueryClientProvider, QueryClient } from "@tanstack/react-query";
import { locate } from "../lib/places";
import MapHome, { submitted } from "../pages/MapHome";
import { api } from "../api/client";

vi.mock("../api/client", () => ({ api: vi.fn() }));
const request = vi.mocked(api);
afterEach(() => vi.resetAllMocks());
const base = {
  id: 1,
  job_id: "A",
  job_status: "submitted",
  status: "submitted",
  company: "Example",
  location: "Austin, TX",
};
function openMap(items: object[]) {
  request.mockImplementation(async (path) => path === "/api/logos"
    ? { companies: {}, pending: 0 } : { items, total: items.length });
  render(
    <MemoryRouter>
      <QueryClientProvider client={new QueryClient()}>
        <MapHome />
      </QueryClientProvider>
    </MemoryRouter>,
  );
}
describe("Application destinations", () => {
  it("only maps unambiguous supported city and region pairs", () => {
    expect(locate("Austin, Texas, United States")).toEqual(locate("Austin, TX"));
    expect(locate("Austin, TX")?.[0]).toBeCloseTo(-97.74);
    expect(locate("London, UK")?.[1]).toBeCloseTo(51.51);
    expect(locate("Austin, TX", true)).toBeNull();
    expect(locate("Austin, TX / Boston, MA")).toBeNull();
    expect(locate("Portland")).toBeNull();
    expect(locate("Remote, US")).toBeNull();
  });
  it("loads every page, deduplicates jobs, keeps remote entries and skips non-submissions", async () => {
    request
      .mockResolvedValueOnce({ items: [base, { ...base, job_status: "dry_run_ok", job_id: "dry" }], total: 4 })
      .mockResolvedValueOnce({ items: [base, { ...base, job_id: "B", workplace: "remote" }], total: 4 });
    const rows = await submitted(new AbortController().signal);
    expect(rows).toHaveLength(2);
    expect(rows[1]?.point).toBeNull();
    expect(request.mock.calls[1]?.[0]).toContain("offset=2");
  });
  it("offers a route to Explore with no simulated pins", async () => {
    openMap([]);
    expect(await screen.findByText(/No submissions yet/)).toBeVisible();
    expect(screen.getByText(/Explore internships/)).toHaveAttribute("href", "/explore");
    expect(screen.queryByRole("button", { name: /Show/ })).toBeNull();
  });
  it("cycles co-located roles and links to their own application records", async () => {
    openMap([base, { ...base, job_id: "B", id: 2, company: "Another" }]);
    const pin = await screen.findByRole("button", { name: /Show Another/ });
    expect(pin.querySelector('[data-testid="company-logo"]')).toHaveTextContent("Ex");
    fireEvent.click(pin);
    expect(pin.querySelector('[data-testid="company-logo"]')).toHaveTextContent("An");
    expect(screen.getByText("View application →")).toHaveAttribute("href", "/applications?app=2");
    fireEvent.focus(screen.getByRole("button", { name: /^Example/ }));
    expect(screen.getByText("View application →")).toHaveAttribute("href", "/applications?app=1");
  });
});

it("previews every role at a city and flies from the previously selected city", async () => {
  openMap([
    base,
    { ...base, id: 2, job_id: "b", location: "Chicago, IL", company: "Lakes", title: "Controls Intern" },
    { ...base, id: 3, job_id: "c", location: "Chicago, IL", company: "Wind", title: "Energy Intern" },
  ]);
  const city = await screen.findByRole("button", { name: /^Chicago/ });
  expect(document.querySelector(".fly")).toBeNull();
  fireEvent.pointerEnter(city, { pointerType: "mouse" });
  const preview = document.querySelector(".city-preview");
  expect(preview).toHaveTextContent("Controls Intern");
  expect(preview).toHaveTextContent("Energy Intern");
  const start = document.querySelector(".flight-line")!.getAttribute("d")!.split(" ");
  const plane = document.querySelector(".fly");
  fireEvent.click(city);
  expect(document.querySelector(".fly")).toBe(plane);
  fireEvent.click(screen.getByRole("button", { name: /^Austin/ }));
  const end = document.querySelector(".flight-line")!.getAttribute("d")!.split(" ");
  expect(start.slice(1, 3)).toEqual(end.slice(-2));
  expect(start.slice(-2)).toEqual(end.slice(1, 3));
  fireEvent.keyDown(city, { key: "Escape" });
  expect(document.querySelector(".city-preview")).toBeNull();
});
it("rotates with the keyboard and leaves remote applications unpinned", async () => {
  openMap([base, { ...base, id: 2, job_id: "b", location: "Remote", company: "Away" }]);
  const globe = await screen.findByRole("group", { name: /Application globe/ });
  const outline = globe.querySelector("path")!;
  const initial = outline.getAttribute("d");
  fireEvent.keyDown(globe, { key: "ArrowRight" });
  expect(outline.getAttribute("d")).not.toBe(initial);
  expect(globe.querySelectorAll(".map-pin")).toHaveLength(1);
  fireEvent.focus(screen.getByRole("button", { name: /^Away/ }));
  expect(document.querySelector(".fly")).toBeNull();
  expect(screen.getByText("View application →")).toHaveAttribute("href", "/applications?app=2");
});

it("uses a local HQ estimate only for unmapped, non-remote submissions", async () => {
  const jobs = [null, "Chicago, IL", "Remote", "United States", "United States"].map((location, id) =>
    ({ ...base, company: "NVIDIA Corporation", job_id: String(id), id, location,
      workplace: id === 3 ? "remote" : "onsite" }));
  request.mockResolvedValueOnce({ items: jobs, total: jobs.length });
  const rows = await submitted(new AbortController().signal);
  expect(rows[0]).toMatchObject({ location: null, hq: "Santa Clara, CA", point: locate("Santa Clara, CA") });
  expect(rows[1]?.point).toEqual(locate("Chicago, IL"));
  expect(rows[1]?.hq).toBeUndefined();
  expect(rows[2]?.point).toBeNull();
  expect(rows[3]?.point).toBeNull();
  expect(rows[4]).toMatchObject({ location: "United States", hq: "Santa Clara, CA" });
});

it("labels email-based HQ estimates and lets users enter an actual city", async () => {
  request.mockImplementation(async (path) => path === "/api/mail/destinations"
    ? [{ id: -42, company: "Tesla, Inc.", external: true, title: "Intern", location: null }]
    : path === "/api/logos" ? { companies: {}, pending: 0 } : { items: [], total: 0 });
  render(<MemoryRouter><QueryClientProvider client={new QueryClient()}><MapHome /></QueryClientProvider></MemoryRouter>);
  const pin = await screen.findByRole("button", { name: /HQ estimate · Austin, TX · 1 · Show Tesla/ });
  expect(pin).toHaveAttribute("data-estimate", "HQ");
  expect(screen.getByText(/HQ estimate · Austin, TX · Email confirmation/)).toBeVisible();
  fireEvent.click(screen.getByRole("button", { name: "Edit map location" }));
  expect(screen.getByRole("textbox", { name: /City and state/ })).toHaveValue("");
  expect(screen.queryByRole("button", { name: "Reset" })).toBeNull();
});
