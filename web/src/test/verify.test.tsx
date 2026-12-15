import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, fireEvent, render, screen } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { afterEach, expect, it, vi } from "vitest";
import Verify from "../pages/Verify";

afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

it("reattaches a dropped viewer without requesting another application attempt", () => {
  vi.useFakeTimers();
  const sockets: Socket[] = [];
  class Socket {
    onclose: (() => void) | null = null;
    onmessage: ((e: { data: string }) => void) | null = null;
    constructor(readonly url: string) { sockets.push(this); }
    close() {}
  }
  vi.stubGlobal("WebSocket", Socket);
  vi.stubGlobal("fetch", vi.fn());
  render(<QueryClientProvider client={new QueryClient()}>
    <MemoryRouter initialEntries={["/verify/demo"]}>
      <Routes><Route path="/verify/:jobId" element={<Verify />} /></Routes>
    </MemoryRouter>
  </QueryClientProvider>);
  act(() => sockets[0]!.onclose?.());
  act(() => { vi.advanceTimersByTime(751); });
  expect(sockets).toHaveLength(2);
  expect(sockets[1]!.url).toBe(sockets[0]!.url);
  act(() => {
    sockets[1]!.onmessage?.({ data: JSON.stringify({ type: "status", state: "unavailable" }) });
    sockets[1]!.onclose?.();
    vi.advanceTimersByTime(5000);
  });
  const reopen = screen.getByRole("button", { name: /Open browser/ });
  expect(screen.queryByLabelText("Type into the page")).toBeNull();
  expect(fireEvent.keyDown(reopen, { key: "Tab" })).toBe(true);
  expect(fireEvent.keyDown(reopen, { key: "Enter" })).toBe(true);
  expect(sockets).toHaveLength(2);
  expect(fetch).not.toHaveBeenCalled();
});
