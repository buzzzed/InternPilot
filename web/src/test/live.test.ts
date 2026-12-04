import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { Debouncer, LiveStore, LOG_LIMIT } from "../lib/live";

class FakeES {
  static all: FakeES[] = [];
  readyState = 0;
  onopen: ((e: Event) => unknown) | null = null;
  onerror: ((e: Event) => unknown) | null = null;
  listeners = new Map<string, Array<(m: MessageEvent) => void>>();
  closed = false;
  constructor(public url: string) { FakeES.all.push(this); }
  addEventListener(t: string, fn: (m: MessageEvent) => void) { this.listeners.set(t, [...(this.listeners.get(t) ?? []), fn]); }
  close() { this.closed = true; this.readyState = 2; }
  open() { this.readyState = 1; this.onopen?.(new Event("open")); }
  emit(type: string, data: unknown, id = "") {
    for (const fn of this.listeners.get(type) ?? []) fn(new MessageEvent(type, { data: JSON.stringify(data), lastEventId: id }));
  }
  fail() { this.readyState = 2; this.onerror?.(new Event("error")); }
}

const log = (id: number) => ({ type: "log", id, ts: "2026-12-04T00:00:00Z", level: "info", agent: "test", job_id: null, message: `m${id}`, data: {} });
const transition = (id: number) => ({ type: "transition", id, ts: "2026-12-04T00:00:00Z", job_id: "j1", application_id: null, kind: "status", from_status: null, to_status: "queued_auto", from_state: "SCORED", to_state: "QUEUED", actor: "agent", reason: null });
const hello = (cursor: string, extra: Partial<{ resumed: boolean; gap: boolean }> = {}) => ({ type: "hello", cursor, server_time: 0, resumed: false, gap: false, ...extra });

describe("LiveStore", () => {
  beforeEach(() => { FakeES.all = []; vi.useFakeTimers(); });
  afterEach(() => vi.useRealTimers());

  const make = (handlers = {}) => {
    const s = new LiveStore("/api/stream", handlers, (u) => new FakeES(u));
    s.start();
    return s;
  };

  it("connects, tracks the cursor and applies events incrementally", () => {
    const onTransition = vi.fn();
    const s = make({ onTransition });
    const es = FakeES.all[0]!;
    expect(es.url).toBe("/api/stream");
    expect(s.getState().status).toBe("connecting");
    es.open();
    es.emit("hello", hello("10.4"));
    expect(s.getState()).toMatchObject({ status: "live", cursor: "10.4" });
    es.emit("log", log(11), "11.4");
    es.emit("transition", transition(5), "11.5");
    expect(s.getState().logs.map((l) => l.id)).toEqual([11]);
    expect(s.getState().transitions).toHaveLength(1);
    expect(s.getState().cursor).toBe("11.5");
    expect(onTransition).toHaveBeenCalledOnce();
    s.stop();
  });

  it("reconnects with backoff and resumes from the last event id", () => {
    const onResync = vi.fn();
    const s = make({ onResync });
    let es = FakeES.all[0]!;
    es.open();
    es.emit("hello", hello("1.1"));
    es.emit("log", log(2), "2.1");
    es.fail();
    expect(s.getState().status).toBe("reconnecting");
    expect(es.closed).toBe(true);
    vi.advanceTimersByTime(1000);
    es = FakeES.all[1]!;
    expect(es.url).toBe("/api/stream?lastEventId=2.1");
    es.open();
    es.emit("hello", hello("2.1", { resumed: true }));
    expect(onResync).not.toHaveBeenCalled(); // replay covered the gap: no refetch needed
    expect(s.getState().status).toBe("live");
    s.stop();
  });

  it("asks for a full resync when the server reports a gap", () => {
    const onResync = vi.fn();
    const s = make({ onResync });
    const es = FakeES.all[0]!;
    es.open();
    es.emit("hello", hello("9.9", { gap: true }));
    expect(onResync).toHaveBeenCalledWith("gap");
    s.stop();
  });

  it("resyncs after reconnecting to a server that could not resume", () => {
    const onResync = vi.fn();
    const s = make({ onResync });
    FakeES.all[0]!.open();
    FakeES.all[0]!.emit("hello", hello("1.1"));
    FakeES.all[0]!.fail();
    vi.advanceTimersByTime(1000);
    FakeES.all[1]!.open();
    FakeES.all[1]!.emit("hello", hello("1.1", { resumed: false }));
    expect(onResync).toHaveBeenCalledWith("fresh");
    s.stop();
  });

  it("backs off exponentially up to 15 s and reports offline before the first connection", () => {
    const s = make();
    FakeES.all[0]!.fail();
    expect(s.getState().status).toBe("offline");
    const delays = [1000, 2000, 4000, 8000, 15000, 15000];
    for (const [i, d] of delays.entries()) {
      vi.advanceTimersByTime(d - 1);
      expect(FakeES.all).toHaveLength(i + 1);
      vi.advanceTimersByTime(1);
      expect(FakeES.all).toHaveLength(i + 2);
      FakeES.all[i + 1]!.fail();
    }
    s.stop();
  });

  it("keeps the log buffer bounded", () => {
    const s = make();
    const es = FakeES.all[0]!;
    es.open();
    for (let i = 1; i <= LOG_LIMIT + 120; i++) es.emit("log", log(i), `${i}.0`);
    const logs = s.getState().logs;
    expect(logs).toHaveLength(LOG_LIMIT);
    expect(logs[0]!.id).toBe(121);
    expect(logs.at(-1)!.id).toBe(LOG_LIMIT + 120);
    s.stop();
  });

  it("marks the stream stale when events stop arriving", () => {
    let now = 0;
    const s = new LiveStore("/s", {}, (u) => new FakeES(u), () => now);
    s.start();
    FakeES.all[0]!.open();
    now = 25_000;
    vi.advanceTimersByTime(5000);
    expect(s.getState().status).toBe("stale");
    s.stop();
  });

  it("stops cleanly: no reconnect after stop", () => {
    const s = make();
    const es = FakeES.all[0]!;
    s.stop();
    es.fail();
    vi.advanceTimersByTime(60_000);
    expect(FakeES.all).toHaveLength(1);
  });
});

describe("Debouncer", () => {
  it("coalesces a burst into one flush with unique keys", () => {
    vi.useFakeTimers();
    const flush = vi.fn();
    const d = new Debouncer<string>(flush, 800);
    for (let i = 0; i < 50; i++) d.add("overview", "explorer", `job:${i % 3}`);
    expect(flush).not.toHaveBeenCalled();
    vi.advanceTimersByTime(800);
    expect(flush).toHaveBeenCalledOnce();
    expect(flush.mock.calls[0]![0]).toEqual(["overview", "explorer", "job:0", "job:1", "job:2"]);
    vi.useRealTimers();
  });
});
