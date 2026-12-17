import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, expect, it, vi } from "vitest";
import { ResumeFit, type ResumeFitView } from "../components/ResumeFit";

const json = (body: unknown) => new Response(JSON.stringify(body), { status: 200, headers: { "Content-Type": "application/json" } });
afterEach(() => vi.restoreAllMocks());

it("shows coverage, never offers to add missing skills, and makes an approved version", async () => {
  const view: ResumeFitView = {
    fit: { score: 72, matched: ["i2c"], related: ["spi"], missing: ["kubernetes"], keywords: [
      { skill: "i2c", weight: 3, section: "required", status: "matched", related: "", where: ["project: SensorBot"] },
      { skill: "spi", weight: 3, section: "required", status: "related", related: "i2c", where: [] },
      { skill: "kubernetes", weight: 1.5, section: "preferred", status: "missing", related: "", where: [] }] },
    has_description: true, mode: "approved", versions: [],
  };
  const posts: string[] = [];
  vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
    const path = String(input);
    if (init?.method === "POST") {
      posts.push(path);
      view.versions = [{ id: 4, created_at: "2026-12-17T12:00:00Z", coverage: 72, approved: true, keywords: {} }];
      return json(view.versions[0]);
    }
    return json(view);
  });
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(<QueryClientProvider client={qc}><ResumeFit jobId="j1" /></QueryClientProvider>);
  expect(await screen.findByText("72%")).toBeInTheDocument();
  expect(screen.getByText(/kubernetes/)).toBeInTheDocument();
  expect(screen.getByText(/Missing skills are never added/)).toBeInTheDocument();
  await userEvent.click(screen.getByRole("button", { name: /Make a tailored résumé/ }));
  await waitFor(() => expect(posts).toEqual(["/api/jobs/j1/tailored-resume?approve=true"]));
  expect(await screen.findByText("Attached to this application")).toBeInTheDocument();
  expect(screen.getByRole("link", { name: "Word" })).toHaveAttribute("href", "/api/tailored-resumes/4/file?format=docx");
});
