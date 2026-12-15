// Live event stream: one EventSource per tab, kept in a small external store so only the components that read a
// slice re-render. The database stays authoritative; events only tell the UI which queries are now stale.
import type { HelloEvent, LogEvent, MetricsEvent, TransitionEvent } from "../api/events.gen";

export type ConnectionStatus = "connecting" | "live" | "reconnecting" | "stale" | "offline";

export interface LiveState {
  status: ConnectionStatus;
  cursor: string | null;
  lastEventAt: number | null;
  connectedAt: number | null;
  reconnects: number;
  logs: LogEvent[]; // newest last, bounded
  transitions: TransitionEvent[]; // newest last, bounded
  metrics: MetricsEvent | null;
  verification: { job: string; company: string; attempt: number } | null;
}

export interface StreamHandlers {
  onTransition?: (e: TransitionEvent) => void;
  onLog?: (e: LogEvent) => void;
  onResync?: (reason: "gap" | "fresh") => void;
}

interface EventSourceLike {
  readyState: number;
  onopen: ((ev: Event) => unknown) | null;
  onerror: ((ev: Event) => unknown) | null;
  addEventListener(type: string, listener: (ev: MessageEvent) => void): void;
  close(): void;
}

export type EventSourceFactory = (url: string) => EventSourceLike;

export const LOG_LIMIT = 500;
export const TRANSITION_LIMIT = 300;
const STALE_MS = 20_000; // metrics arrive every 2 s while the server is healthy
const CLOSED = 2;

export class LiveStore {
  private state: LiveState = {
    status: "connecting", cursor: null, lastEventAt: null, connectedAt: null, reconnects: 0, logs: [],
    transitions: [], metrics: null, verification: null,
  };
  private listeners = new Set<() => void>();
  private es: EventSourceLike | null = null;
  private retryTimer: ReturnType<typeof setTimeout> | null = null;
  private staleTimer: ReturnType<typeof setInterval> | null = null;
  private backoff = 1000;
  private everConnected = false;
  private stopped = false;

  constructor(
    private url: string,
    private readonly handlers: StreamHandlers = {},
    private readonly factory: EventSourceFactory = (u) => new EventSource(u) as unknown as EventSourceLike,
    private readonly now: () => number = () => Date.now(),
  ) {}

  getState = (): LiveState => this.state;

  subscribe = (fn: () => void): (() => void) => {
    this.listeners.add(fn);
    return () => this.listeners.delete(fn);
  };

  private set(patch: Partial<LiveState>): void {
    this.state = { ...this.state, ...patch };
    this.listeners.forEach((fn) => fn());
  }

  setStream(url: string): void {
    if (url === this.url) return;
    this.stop();
    this.url = url;
    this.start();
  }

  start(): void {
    this.stopped = false;
    this.open();
    this.staleTimer = setInterval(() => this.checkStale(), 5000);
  }

  stop(): void {
    this.stopped = true;
    this.es?.close();
    this.es = null;
    if (this.retryTimer) clearTimeout(this.retryTimer);
    if (this.staleTimer) clearInterval(this.staleTimer);
  }

  private open(): void {
    const url = this.state.cursor ? `${this.url}${this.url.includes("?") ? "&" : "?"}lastEventId=${encodeURIComponent(this.state.cursor)}` : this.url;
    const es = this.factory(url);
    this.es = es;
    es.onopen = () => {
      this.backoff = 1000;
      this.set({ status: "live", connectedAt: this.now(), lastEventAt: this.now() });
    };
    es.onerror = () => {
      if (this.stopped) return;
      if (es.readyState === CLOSED) {
        // The browser gave up (HTTP error or server gone): reconnect ourselves with backoff.
        es.close();
        this.scheduleReconnect();
      } else {
        this.set({ status: "reconnecting" }); // the browser is retrying on its own, sending Last-Event-ID
      }
    };
    es.addEventListener("hello", (m) => this.onHello(JSON.parse(m.data) as HelloEvent, m.lastEventId));
    es.addEventListener("log", (m) => this.onLog(JSON.parse(m.data) as LogEvent, m.lastEventId));
    es.addEventListener("transition", (m) => this.onTransition(JSON.parse(m.data) as TransitionEvent, m.lastEventId));
    es.addEventListener("verification", m => {
      if (es === this.es) this.set({ verification: JSON.parse(m.data) as LiveState["verification"] });
    });
    es.addEventListener("metrics", (m) => this.set({ metrics: JSON.parse(m.data) as MetricsEvent, lastEventAt: this.now(), status: "live" }));
  }

  private scheduleReconnect(): void {
    this.set({ status: this.everConnected ? "reconnecting" : "offline", reconnects: this.state.reconnects + 1 });
    if (this.retryTimer) clearTimeout(this.retryTimer);
    this.retryTimer = setTimeout(() => this.open(), this.backoff);
    this.backoff = Math.min(this.backoff * 2, 15_000);
  }

  private checkStale(): void {
    const last = this.state.lastEventAt;
    if (this.state.status === "live" && last !== null && this.now() - last > STALE_MS) this.set({ status: "stale" });
  }

  onHello(h: HelloEvent, id?: string): void {
    const reconnect = this.everConnected;
    this.everConnected = true;
    this.set({ status: "live", lastEventAt: this.now(), cursor: id || this.state.cursor || h.cursor });
    if (h.gap) this.handlers.onResync?.("gap");
    else if (reconnect && !h.resumed) this.handlers.onResync?.("fresh");
  }

  onLog(e: LogEvent, id?: string): void {
    const logs = this.state.logs.length >= LOG_LIMIT ? this.state.logs.slice(-(LOG_LIMIT - 1)) : this.state.logs.slice();
    logs.push(e);
    this.set({ logs, lastEventAt: this.now(), cursor: id || this.state.cursor, status: "live" });
    this.handlers.onLog?.(e);
  }

  onTransition(e: TransitionEvent, id?: string): void {
    const t = this.state.transitions.length >= TRANSITION_LIMIT
      ? this.state.transitions.slice(-(TRANSITION_LIMIT - 1))
      : this.state.transitions.slice();
    t.push(e);
    this.set({ transitions: t, lastEventAt: this.now(), cursor: id || this.state.cursor, status: "live" });
    this.handlers.onTransition?.(e);
  }
}

/** Collects keys and flushes them once per window, so a burst of 50 transitions costs one refetch per query. */
export class Debouncer<K> {
  private pending = new Set<K>();
  private timer: ReturnType<typeof setTimeout> | null = null;
  constructor(private readonly flush: (keys: K[]) => void, private readonly ms = 800) {}
  add(...keys: K[]): void {
    keys.forEach((k) => this.pending.add(k));
    if (!this.timer) {
      this.timer = setTimeout(() => {
        const ks = [...this.pending];
        this.pending.clear();
        this.timer = null;
        this.flush(ks);
      }, this.ms);
    }
  }
}
