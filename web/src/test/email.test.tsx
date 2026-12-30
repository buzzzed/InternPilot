import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, expect, it, vi } from "vitest";
import type { MailStatus } from "../api/mail";
import Email from "../pages/settings/Email";

const base: MailStatus = {
  provider: "gmail", label: "Gmail", managed: true, google_client_id: null, has_google_secret: true, configured: true,
  connected: false, tenant: "organizations", account: null, last_sync: null, last_error: null, last_result: null,
  sign_in: null, reads: "Reads new messages.", scopes: ["gmail.readonly (read-only)"],
};

function show(status: Partial<MailStatus>) {
  vi.stubGlobal("fetch", vi.fn(async (url: RequestInfo | URL) => new Response(
    JSON.stringify(String(url).includes("/emails") ? [] : { ...base, ...status }),
    { status: 200, headers: { "Content-Type": "application/json" } })));
  render(<QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
    <MemoryRouter><Email /></MemoryRouter></QueryClientProvider>);
}
afterEach(() => vi.unstubAllGlobals());

it("lets a hosted account connect its own Gmail with nothing to set up", async () => {
  show({});
  expect(await screen.findByRole("button", { name: "Connect Gmail" })).toBeEnabled();
  expect(screen.getByText(/tick the box/)).toBeVisible();
  expect(screen.queryByText(/Google Cloud/)).toBeNull();
  expect(screen.queryByText(/Keychain/)).toBeNull();
  expect(screen.queryByRole("radiogroup")).toBeNull();
});

it("tells a hosted account when no inbox can be connected yet", async () => {
  show({ configured: false, provider: "outlook", label: "Outlook" });
  expect(await screen.findByText(/administrator has to turn it on/)).toBeVisible();
  expect(screen.queryByText(/Entra|Google Cloud/)).toBeNull();
  expect(screen.queryByRole("button", { name: /Connect/ })).toBeNull();
});

it("keeps the owner's own setup on a personal install", async () => {
  show({ managed: false, configured: false });
  expect(await screen.findByText(/Google Cloud project that you own/)).toBeVisible();
  expect(screen.getByRole("radiogroup", { name: "Mailbox" })).toBeVisible();
});
