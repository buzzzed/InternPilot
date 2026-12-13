import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, expect, it, vi } from "vitest";
import { Root } from "../gateway/Gate";
import { detectGateway } from "../gateway/api";

afterEach(() => {
  vi.unstubAllGlobals();
  delete window.__ipGateway;
});

const config = { beta: true, registration_enabled: false, waitlist_enabled: false };

function visit(path: string, request: ReturnType<typeof vi.fn>) {
  vi.stubGlobal("fetch", request);
  render(<QueryClientProvider client={new QueryClient()}>
    <MemoryRouter initialEntries={[path]}><Root /></MemoryRouter>
  </QueryClientProvider>);
}

it.each(["/join?invite=sample", "/request-access"])("offers sign-in when both entry points are closed at %s", async path => {
  const request = vi.fn().mockResolvedValueOnce(Response.json(config)).mockResolvedValueOnce(Response.json({ user: null }));
  visit(path, request);
  const card = within(await screen.findByRole("main"));
  expect(card.getByRole("link", { name: /sign in/i })).toHaveAttribute("href", "/login");
  expect(card.queryByRole("link", { name: /request access|accept an invitation/i })).toBeNull();
  expect(request).toHaveBeenCalledTimes(2);
});

it("keeps invitations available when only the waitlist is closed", async () => {
  visit("/waitlist", vi.fn().mockResolvedValueOnce(Response.json({ ...config, registration_enabled: true }))
    .mockResolvedValueOnce(Response.json({ user: null })));
  expect(await screen.findByRole("link", { name: "Accept an invitation" })).toHaveAttribute("href", "/join");
});

it("retries a gateway outage without losing the requested page", async () => {
  const request = vi.fn().mockResolvedValueOnce(new Response("Unavailable", { status: 503 }))
    .mockResolvedValueOnce(Response.json(config)).mockResolvedValueOnce(Response.json({ user: null }));
  visit("/login", request);
  fireEvent.click(await screen.findByRole("button", { name: "Try again" }));
  expect(await screen.findByRole("heading", { name: "Welcome back" })).toBeInTheDocument();
});

it("distinguishes the personal app shell from connection errors and unexpected responses", async () => {
  const html = (body: string) => new Response(body, { headers: { "content-type": "text/html" } });
  vi.stubGlobal("fetch", vi.fn().mockRejectedValueOnce(new Error("offline"))
    .mockResolvedValueOnce(html("<p>Proxy error</p>")).mockResolvedValueOnce(Response.json({}))
    .mockResolvedValueOnce(html('<div id="root"></div>')));
  await expect(detectGateway()).rejects.toThrow("offline");
  await expect(detectGateway()).rejects.toThrow();
  await expect(detectGateway()).rejects.toThrow();
  await expect(detectGateway()).resolves.toBeNull();
});
