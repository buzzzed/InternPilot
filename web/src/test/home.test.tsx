import { fireEvent, render, screen, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { beforeAll, describe, expect, it, vi } from "vitest";
import Home from "../gateway/Home";

beforeAll(() => {
  // jsdom has no IntersectionObserver: the reveal falls back to showing content at once.
  vi.stubGlobal("IntersectionObserver", undefined);
});

const hrefs = (name: RegExp) => screen.getAllByRole("link", { name }).map((a) => a.getAttribute("href"));

describe("public homepage", () => {
  it("offers the three ways in, all to real pages, and never open sign-up", () => {
    render(<MemoryRouter><Home /></MemoryRouter>);
    expect(screen.getByRole("heading", { level: 1 })).toHaveTextContent(/^Find your next internship$/i);
    expect(hrefs(/request access/i).every((h) => h === "/waitlist")).toBe(true);
    expect(hrefs(/invitation/i).every((h) => h === "/join")).toBe(true);
    expect(hrefs(/^sign in$/i).every((h) => h === "/login")).toBe(true);
    expect(screen.queryByRole("link", { name: /go to app/i })).toBeNull();
    // Invitation-only: no open sign-up language, no testimonials, no promise of offers.
    const text = document.body.textContent ?? "";
    expect(text).not.toMatch(/sign up free|create a free account|get started free/i);
    expect(text).toMatch(/invitation-only/i);
    expect(text).toMatch(/can't promise interviews or offers/i);
    expect(text).toMatch(/fictional/i);
  });

  it("every link on the page goes to a route the gateway serves or an anchor on it", () => {
    render(<MemoryRouter><Home /></MemoryRouter>);
    const known = new Set(["/", "/login", "/join", "/waitlist", "/forgot", "/terms", "/privacy", "/assets/campuses/credits.html"]);
    for (const a of screen.getAllByRole("link")) {
      const h = a.getAttribute("href") ?? "";
      if (h.startsWith("#")) expect(document.getElementById(h.slice(1))).not.toBeNull();
      else expect(known.has(h)).toBe(true);
    }
  });

  it("signed in: a way back into the app instead of the ways in", () => {
    render(<MemoryRouter><Home signedIn /></MemoryRouter>);
    expect(hrefs(/go to (app|your internpilot)/i).every((h) => h === "/")).toBe(true);
    expect(screen.queryByRole("link", { name: /request access/i })).toBeNull();
    const footer = screen.getByRole("navigation", { name: /footer/i });
    expect(within(footer).queryByRole("link", { name: /^sign in$/i })).toBeNull();
  });
});

it("follows a selected profile to the point where the student must answer", () => {
  render(<MemoryRouter><Home /></MemoryRouter>);
  const example = within(screen.getByRole("region", {name: /inside internpilot/i}));
  fireEvent.change(example.getByLabelText(/sample profile/i), { target: { value: "1" } });
  expect(example.getByText("Water Resources Intern")).toBeVisible();
  fireEvent.click(example.getByText("See why it fits"));
  expect(example.getByText(/hydrology/)).toBeVisible();
  fireEvent.click(example.getByText("Preview form"));
  expect(example.getByText(/B.S. in Civil Engineering/)).toBeVisible();
  fireEvent.click(example.getByText("Review draft"));
  expect(example.getByText("Nothing sent")).toBeVisible();
  fireEvent.click(example.getByText("Back to discovery"));
  expect(example.getByText("New on the careers page")).toBeVisible();
});

it("opens a sample match and carries the selected project into the fictional follow-up", () => {
  render(<MemoryRouter><Home /></MemoryRouter>);
  fireEvent.click(screen.getByRole("link", {name: /sample match/i}));
  expect(screen.getByText("Why this role fits")).toBeVisible();
  fireEvent.change(screen.getByLabelText("Sample profile"), {target: {value: "4"}});
  expect(screen.getByText(/We’d love.*prosthetic grip study/)).toBeVisible();
  expect(screen.getByRole("link", {name: /sample match/i})).toHaveTextContent("Medical Devices Intern");
});

it("keeps a change local to one board row and separates a simulated send from confirmation", () => {
  render(<MemoryRouter><Home /></MemoryRouter>);
  const board = within(screen.getByRole("region", {name: /inside internpilot/i}));
  fireEvent.click(board.getByRole("button",{name:/Larch Labs/}));
  expect(board.getByText("Nothing sent")).toBeVisible();
  fireEvent.click(board.getByText("Simulate submission"));
  expect(board.getByText("No receipt yet")).toBeVisible();
  expect(board.getByRole("button",{name:/Helio Works/})).toHaveTextContent("Discovered");
  fireEvent.click(board.getByText("See confirmation"));
  expect(board.getByText("Example only · No application sent")).toBeVisible();
  expect(board.queryByRole("article")).toBeNull();
});

it("lets visitors pause and resume the company orbit without losing the company logos", () => {
  render(<MemoryRouter><Home /></MemoryRouter>);
  const ring=screen.getByRole("group",{name:"Company logos"});
  fireEvent.click(screen.getByRole("button",{name:"Pause company rotation"}));
  expect(ring).toHaveAttribute("data-paused","true");
  const logos = Array.from(ring.querySelectorAll("img"));
  expect(new Set(logos.map(img => img.alt)).size).toBe(10);
  const trail = Array.from(document.querySelectorAll<HTMLImageElement>(".paper-wave img"));
  const pins = Array.from(document.querySelectorAll(".demo-orbits image"), el => el.getAttribute("href"));
  const assets = [...logos, ...trail].map(img => img.getAttribute("src"));
  expect(new Set([...assets, ...pins]).size).toBe(26);
  expect(screen.getByRole("button", {name:"Play demo"})).toBeVisible();
  for (const img of logos) {
    expect(img.getAttribute("src")).toBe(`/assets/companies/${img.alt.toLowerCase()}.svg`);
    expect(img.closest("figure")?.style.backgroundColor).toBeTruthy();
  }
  fireEvent.click(screen.getByRole("button",{name:"Play company rotation"}));
  expect(ring).toHaveAttribute("data-paused","false");
});

it("walks through a sample without changing the board's application status", () => {
  render(<MemoryRouter><Home /></MemoryRouter>);
  const guide = within(screen.getByRole("region", { name: "How it works" }));
  const row = screen.getByRole("button", { name: /Helio Works/ });
  const views = new Set([guide.getByRole("img").getAttribute("aria-label")]);
  const stops = within(guide.getByRole("group", { name: "Follow the example application" }));
  const entries = stops.getAllByRole("button");
  expect(entries).toHaveLength(6);
  for (const entry of entries) {
    fireEvent.click(entry);
    views.add(guide.getByRole("img").getAttribute("aria-label"));
    expect(guide.getAllByRole("button", { expanded: true })).toEqual([entry]);
  }
  expect(views.size).toBe(6);
  expect(guide.getByRole("img")).toHaveAttribute("src", expect.stringContaining("trip-landing"));
  expect(guide.getByRole("button", { name: "Play journey" })).toBeVisible();
  expect(guide.getByText(/portal confirms it received/)).toBeVisible();
  fireEvent.click(guide.getByRole("button", {name: /May 17/}));
  expect(guide.getByText(/enter May 24/)).toBeVisible();
  expect(row).toHaveTextContent("Discovered");
});
