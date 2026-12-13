import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { MfaSetup } from "../gateway/Account";

afterEach(() => vi.unstubAllGlobals());

it("uses the autofilled password verbatim and waits for recovery confirmation", async () => {
  const request = vi.fn()
    .mockResolvedValueOnce(Response.json({ secret: "example", qr: "data:," }))
    .mockResolvedValueOnce(Response.json({ recovery_codes: ["sample-recovery"] }));
  vi.stubGlobal("fetch", request);
  const done = vi.fn();
  render(<QueryClientProvider client={new QueryClient()}>
    <MfaSetup email="owner@example.test" onDone={done} />
  </QueryClientProvider>);
  const field = screen.getByLabelText("Your password") as HTMLInputElement;
  field.value = "  test autofill  "; // no input or change event
  fireEvent.click(screen.getByText("Set up authenticator app"));
  const code = await screen.findByPlaceholderText("6-digit code");
  expect(JSON.parse(request.mock.calls[0]![1].body)).toEqual({ password: field.value });
  fireEvent.change(code, { target: { value: "123456" } });
  fireEvent.click(screen.getByText("Turn on"));
  await screen.findByText("sample-recovery");
  expect(done).not.toHaveBeenCalled();
  fireEvent.click(screen.getByText("I've saved them"));
  expect(done).toHaveBeenCalledOnce();
});
