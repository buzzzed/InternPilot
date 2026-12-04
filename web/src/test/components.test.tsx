import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactNode } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { PipelineData } from "../api/types";
import { groupOutcomes } from "../components/charts";
import { DataTable } from "../components/DataTable";
import { JobActions } from "../components/JobDrawer";
import { LifecycleMap, STAGES } from "../components/Lifecycle";
import { StatusBadge } from "../components/ui";

function wrap(ui: ReactNode) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(<QueryClientProvider client={qc}>{ui}</QueryClientProvider>);
}

afterEach(() => vi.restoreAllMocks());

describe("StatusBadge", () => {
  it("always pairs color with a glyph and a text label", () => {
    render(<StatusBadge status="submit_uncertain" />);
    expect(screen.getByText("Submit uncertain")).toBeInTheDocument();
    expect(screen.getByText("◆")).toBeInTheDocument();
  });
  it("renders a dash for no status", () => {
    render(<StatusBadge status={null} />);
    expect(screen.getByText("—")).toBeInTheDocument();
  });
});

describe("LifecycleMap", () => {
  it("shows all 17 states with their counts and reports selection", async () => {
    const all = STAGES.flatMap((s) => s.states);
    expect(new Set(all).size).toBe(17);
    const data: PipelineData = { states: all.map((s, i) => ({ state: s, count: i, checkpoint: false })), edges: [], status_map: {} };
    const onSelect = vi.fn();
    render(<LifecycleMap data={data} selected={null} onSelect={onSelect} />);
    expect(screen.getAllByRole("listitem")).toHaveLength(17);
    await userEvent.click(screen.getByText("Human verification required"));
    expect(onSelect).toHaveBeenCalledWith("HUMAN_VERIFICATION_REQUIRED");
  });
});

describe("DataTable", () => {
  it("renders only visible rows and reports sort clicks", async () => {
    const rows = Array.from({ length: 1000 }, (_, i) => ({ id: i, name: `row ${i}` }));
    const onSort = vi.fn();
    render(<DataTable label="t" rows={rows} rowKey={(r) => r.id} sort={{ key: "name", desc: true }} onSort={onSort}
      columns={[{ key: "name", header: "Name", width: "1fr", sortable: true, render: (r) => r.name }]} />);
    expect(screen.getByRole("table")).toHaveAttribute("aria-rowcount", "1000");
    // jsdom has no layout, so the virtualizer renders at most its overscan window, never all 1000 rows.
    expect(screen.queryAllByRole("row").length).toBeLessThan(50);
    await userEvent.click(screen.getByRole("button", { name: /Name/ }));
    expect(onSort).toHaveBeenCalledWith("name");
    expect(screen.getByRole("columnheader")).toHaveAttribute("aria-sort", "descending");
  });
});

describe("JobActions", () => {
  it("offers only the resolution actions for an uncertain submission", () => {
    wrap(<JobActions id="j1" status="submit_uncertain" />);
    expect(screen.getByRole("button", { name: "It was submitted" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "It was not submitted" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Retry|Approve/ })).toBeNull();
  });

  it("sends the CSRF header and shows a lifecycle rejection from the server", async () => {
    const fetchMock = vi.spyOn(globalThis, "fetch").mockResolvedValue(
      new Response(JSON.stringify({ detail: "cannot retry a job that is submitted" }), { status: 409 }),
    );
    wrap(<JobActions id="j1" status="failed" />);
    await userEvent.click(screen.getByRole("button", { name: "Retry" }));
    await waitFor(() => expect(screen.getByRole("alert")).toHaveTextContent("cannot retry a job that is submitted"));
    const [url, init] = fetchMock.mock.calls[0]!;
    expect(url).toBe("/api/jobs/j1/action");
    expect((init!.headers as Headers).get("X-InternPilot")).toBe("1");
    expect(init!.body).toBe(JSON.stringify({ action: "retry" }));
  });

  it("offers nothing for a verified submission", () => {
    const { container } = wrap(<JobActions id="j1" status="submitted" />);
    expect(container).toBeEmptyDOMElement();
  });
});

describe("groupOutcomes", () => {
  it("folds application statuses into fixed outcome groups", () => {
    const [r] = groupOutcomes([{ day: "2026-12-01", submitted: 2, dry_run_ok: 3, needs_human: 1, needs_input: 1, failed: 1, running: 4 }]);
    expect(r).toEqual({ day: "12-01", submitted: 2, dry_run: 3, needs_you: 2, failed: 1, other: 4 });
  });
});
