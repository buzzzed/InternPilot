import { expect, it } from "vitest";
import type { LogEvent } from "../api/events.gen";
import { pick } from "../components/LiveTimeline";

const ev = (id: number, agent: string, message: string, level = "info"): LogEvent =>
  ({ type: "log", id, ts: "2026-12-17T12:00:00Z", level, agent, job_id: null, message, data: {} });

it("shows the agent's own steps, newest first, each line once", () => {
  const rows = pick([ev(1, "discovery", "Found 12 new internships"), ev(2, "llm", "cache hit"),
    ev(3, "supervisor", "Daily cap reached"), ev(4, "application", "Applying (dry run): Intern @ Acme"),
    ev(5, "supervisor", "Daily cap reached"), ev(6, "workers", "Running 1 of 2 workers", "warn"),
    ev(7, "matching", "debug detail", "debug")]);
  expect(rows.map((r) => r.id)).toEqual([5, 4, 1]);
});
