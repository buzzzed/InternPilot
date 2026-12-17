import { useQueryClient } from "@tanstack/react-query";
import { createContext, useContext, useEffect, useRef, useSyncExternalStore, type ReactNode } from "react";
import { Debouncer, LiveStore, type LiveState } from "./live";

const Ctx = createContext<LiveStore | null>(null);

// Which cached queries an event makes stale. Everything else stays cached until its own staleTime.
const ON_TRANSITION = ["overview", "explorer", "pipeline", "attention", "applications", "monitor", "analytics", "batch", "apply-preview"];

export function LiveProvider({ children, url = "/api/stream" }: { children: ReactNode; url?: string }) {
  const qc = useQueryClient();
  const ref = useRef<LiveStore | null>(null);
  if (ref.current === null) {
    const debounce = new Debouncer<string>((keys) => {
      for (const k of keys) {
        const [head, id] = k.split(":");
        void qc.invalidateQueries({ queryKey: id ? [head, id] : [head] });
      }
    });
    ref.current = new LiveStore(url, {
      onTransition: (e) => debounce.add(...ON_TRANSITION, `job:${e.job_id}`),
      onLog: (e) => {
        if (e.level === "error" || e.level === "warn") debounce.add("monitor");
        if (e.agent === "dashboard" || e.agent === "supervisor") debounce.add("overview", "config");
        if (e.agent === "mail") debounce.add("attention", "mail", ...(e.job_id ? [`job:${e.job_id}`] : []));
      },
      onResync: () => void qc.invalidateQueries(), // missed too much (or server restarted): refetch everything
    });
  }
  useEffect(() => {
    const s = ref.current!;
    const visibility = () => s.setStream(document.hidden ? url : url + "?verification=1");
    s.start();
    visibility();
    document.addEventListener("visibilitychange", visibility);
    return () => {
      document.removeEventListener("visibilitychange", visibility);
      s.stop();
    };
  }, []);
  return <Ctx.Provider value={ref.current}>{children}</Ctx.Provider>;
}

export function useLive<T>(select: (s: LiveState) => T): T {
  const store = useContext(Ctx);
  if (!store) throw new Error("useLive outside LiveProvider");
  return useSyncExternalStore(store.subscribe, () => select(store.getState()));
}

const noSubscribe = () => () => {};

/** useLive for components that may render without the stream (tests, static previews): `fallback` must be stable. */
export function useLiveOr<T>(select: (s: LiveState) => T, fallback: T): T {
  const store = useContext(Ctx);
  return useSyncExternalStore(store ? store.subscribe : noSubscribe, () => (store ? select(store.getState()) : fallback));
}
