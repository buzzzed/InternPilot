import { useJobAction } from "../api/queries";
import { SuccessCheck } from "../components/kit";
import { useCallback, useEffect, useRef, useState, type KeyboardEvent, type PointerEvent, type WheelEvent } from "react";
import { Link, useParams } from "react-router-dom";
import * as Icon from "../components/icons";
import { Button, cx } from "../components/ui";

// The "Open browser" window, shown in the website. The agent's browser tab for this application streams here
// (JPEG frames, only when the page changes); your clicks, scrolling and typing go back into the same tab. You clear
// the check or sign in yourself; the agent then finishes the application. Works from a phone too.

type State = "connecting" | "starting" | "live" | "ended" | "unavailable" | "closed";

const KEYS = new Set(["Enter", "Tab", "Backspace", "Delete", "Escape", "ArrowUp", "ArrowDown", "ArrowLeft",
  "ArrowRight", "Home", "End", "PageUp", "PageDown"]);

const ENDED: Record<string, string> = {
  submitted: "Submitted. The confirmation is saved with the application.",
  dry_run_ok: "Finished as a dry run: everything is filled and saved, nothing was submitted.",
  needs_human: "The window closed before the check was finished. It's still in Needs Attention.",
  needs_login: "The window closed before signing in. It's still in Needs Attention.",
  needs_input: "The form has questions only you can answer. They're in Profile, under Saved answers.",
};

export default function Verify({ embeddedJob }: { embeddedJob?: string }) {
  const { jobId: routeJob } = useParams();
  const jobId = embeddedJob ?? routeJob ?? "";
  const [state, setState] = useState<State>("connecting");
  const [src, setSrc] = useState<string | null>(null);
  const [url, setUrl] = useState("");
  const [ended, setEnded] = useState<string | null>(null);
  const [zoom, setZoom] = useState(false);
  const [text, setText] = useState("");
  const action = useJobAction();
  const [connection, reconnect] = useState(0);
  const retries = useRef(0);
  const ws = useRef<WebSocket | null>(null);
  const touch = useRef<{ y: number; moved: boolean } | null>(null);
  const lastScroll = useRef(0);

  useEffect(() => {
    let timer: number | undefined;
    let done = false;
    setState("connecting");
    setText("");
    setSrc(null);
    setUrl("");
    const proto = window.location.protocol === "https:" ? "wss" : "ws";
    const sock = new WebSocket(`${proto}://${window.location.host}/api/remote/${encodeURIComponent(jobId)}/ws`);
    sock.binaryType = "blob";
    ws.current = sock;
    let current: string | null = null;
    sock.onmessage = (ev) => {
      if (typeof ev.data !== "string") {
        const next = URL.createObjectURL(ev.data as Blob);
        if (current) URL.revokeObjectURL(current);
        current = next;
        setSrc(next);
        retries.current = 0;
        setState("live");
        return;
      }
      const msg = JSON.parse(ev.data) as { type: string; state?: string; url?: string; status?: string | null };
      if (msg.type === "frame") setUrl(msg.url ?? "");
      else if (msg.state === "starting") setState("starting");
      else if (msg.state === "unavailable") { done = true; setState("unavailable"); }
      else if (msg.state === "ended") { done = true; setState("ended"); setEnded(msg.status ?? null); }
    };
    sock.onclose = () => {
      if (done) return;
      setSrc(null);
      // A lost viewer may reattach, but must never launch another application attempt.
      if (retries.current < 3) {
        setState("connecting");
        timer = window.setTimeout(() => reconnect(n => n + 1), 750 * 2 ** retries.current++);
      } else setState("closed");
    };
    return () => {
      clearTimeout(timer);
      sock.onclose = sock.onmessage = null;
      sock.close();
      if (current) URL.revokeObjectURL(current);
    };
  }, [jobId, connection]);

  const send = useCallback((msg: Record<string, unknown>) => {
    if (ws.current?.readyState === WebSocket.OPEN) ws.current.send(JSON.stringify(msg));
  }, []);

  const point = (e: { clientX: number; clientY: number; currentTarget: Element }) => {
    const r = e.currentTarget.getBoundingClientRect();
    return { x: (e.clientX - r.left) / r.width, y: (e.clientY - r.top) / r.height };
  };

  const onPointerUp = (e: PointerEvent<HTMLImageElement>) => {
    if (e.pointerType === "touch" && touch.current?.moved) return; // that was a scroll, not a tap
    send({ type: "click", ...point(e) });
    (e.currentTarget.parentElement as HTMLElement | null)?.focus();
  };
  const onWheel = (e: WheelEvent<HTMLImageElement>) => {
    const now = Date.now();
    if (now - lastScroll.current < 40) return;
    lastScroll.current = now;
    send({ type: "scroll", dy: e.deltaY });
  };
  const onTouchStart = (e: React.TouchEvent) => { touch.current = { y: e.touches[0]!.clientY, moved: false }; };
  const onTouchMove = (e: React.TouchEvent) => {
    const t = touch.current;
    if (!t) return;
    const dy = t.y - e.touches[0]!.clientY;
    if (Math.abs(dy) > 12) {
      t.moved = true;
      t.y = e.touches[0]!.clientY;
      send({ type: "scroll", dy: dy * 2.5 });
    }
  };
  const onKeyDown = (e: KeyboardEvent<HTMLDivElement>) => {
    if (e.metaKey || e.ctrlKey || e.altKey) return;
    if (KEYS.has(e.key)) { e.preventDefault(); send({ type: "key", key: e.key }); }
    else if (e.key === " ") { e.preventDefault(); send({ type: "key", key: "Space" }); }
    else if (e.key.length === 1) { e.preventDefault(); send({ type: "text", text: e.key }); }
  };
  const onPaste = (e: React.ClipboardEvent) => {
    const t = e.clipboardData.getData("text");
    if (t) { e.preventDefault(); send({ type: "text", text: t }); }
  };
  const sendText = () => { if (text) { send({ type: "text", text }); setText(""); } };

  const host = (() => { try { return new URL(url).host; } catch { return ""; } })();
  const live = state === "live";

  return (
    <div className="mx-auto flex h-full max-w-6xl flex-col px-3 py-3 sm:px-6 sm:py-5">
      <div className="mb-3 flex flex-wrap items-center gap-2">
        {!embeddedJob && <Link to="/attention" className="flex h-8 items-center gap-1 rounded-[8px] px-2 text-[13.5px] text-ink-2 hover:bg-white/[0.08] hover:text-ink">
          <Icon.ChevronLeft size={14} /> Needs Attention
        </Link>}
        {live && <>
          <div className="flex h-8 min-w-0 flex-1 items-center gap-2 rounded-[8px] bg-white/[0.04] px-3 text-[12.5px] text-ink-2">
            <Icon.Shield size={12} className="shrink-0 text-ink-3" />
            <span className="truncate">{host}</span>
          </div>
          <Button size="sm" variant="ghost" aria-pressed={zoom} onClick={() => setZoom(z => !z)}>{zoom ? "Fit" : "Zoom"}</Button>
          {!embeddedJob && <Button size="sm" variant="ghost" onClick={() => send({ type: "back" })} title="Back">Back</Button>}
          {!embeddedJob && <Button size="sm" variant="ghost" onClick={() => send({ type: "reload" })} title="Reload"><Icon.Retry size={13} /></Button>}
          {!embeddedJob && <Button size="sm" onClick={() => window.confirm("Close this window and check Applications for the result?") && send({ type: "close" })}>
            Close window
          </Button>}
        </>}
      </div>

      <div tabIndex={live ? 0 : undefined} onKeyDown={live ? onKeyDown : undefined} onPaste={live ? onPaste : undefined} aria-label="Application browser"
        className={cx("relative min-h-[320px] flex-1 surface outline-none ring-white/20 focus:ring-1", zoom ? "overflow-auto" : "overflow-hidden")}>
        {src && state !== "ended" ? (
          <img src={src} alt="The application page" draggable={false}
            onPointerUp={onPointerUp} onWheel={zoom ? undefined : onWheel} onTouchStart={onTouchStart} onTouchMove={zoom ? undefined : onTouchMove}
            className={cx("mx-auto block w-auto cursor-pointer select-none", zoom ? "max-w-none" : "max-h-full max-w-full touch-none", !live && "opacity-50")} />
        ) : (
          <div aria-live="polite" className="flex h-full min-h-[320px] flex-col items-center justify-center gap-2 px-6 text-center">
            {embeddedJob && state === "unavailable" ? (
              <p>This session is no longer open. Check Applications for the result.</p>
            ) : state === "ended" ? (
              <>
                {ended === "submitted" ? <SuccessCheck size={32} /> : <Icon.Window size={18} />}
                <div className="text-[15px] text-ink">Session finished</div>
                <div className="max-w-sm text-[13px] text-ink-2">{(ended && ENDED[ended]) || "The agent took it from here. Check Applications for the result."}</div>
                <div className="mt-2 flex gap-2">
                  <Link to="/applications"><Button size="sm">Applications</Button></Link>
                  <Link to="/attention"><Button size="sm" variant="ghost">Needs Attention</Button></Link>
                </div>
              </>
            ) : state === "unavailable" || state === "closed" ? (
              <>
                <div className="text-[15px] text-ink">{state === "closed" ? "Connection interrupted" : "This window has closed"}</div>
                <p className="max-w-sm text-[13px] text-ink-2">{state === "closed"
                  ? "Reconnect to the same application without restarting it."
                  : "Open the form here to continue. If you already submitted it, check Applications first."}</p>
                {action.error && <p role="alert">{action.error.message}</p>}
                <Button variant="primary" disabled={action.isPending} onClick={() => {
                  retries.current = 0;
                  if (embeddedJob || state === "closed") reconnect(n => n + 1);
                  else action.mutate({ id: jobId, action: "human" }, { onSuccess: () => reconnect(n => n + 1) });
                }}>{state === "closed" ? "Reconnect" : action.isPending ? "Opening…" : "Open browser"}</Button>
                {!embeddedJob && <Link to="/applications" className="mt-1 text-sm underline underline-offset-4">Check Applications</Link>}
              </>
            ) : (
              <>
                <span className="size-4 animate-spin rounded-full border-2 border-line border-t-ink" aria-hidden />
                <div className="text-[13px] text-ink-2">Opening the application…</div>
              </>
            )}
          </div>
        )}
      </div>

      {live && <>
        <div className="mt-3 flex flex-wrap items-center gap-2">
          <input value={text} onChange={(e) => setText(e.target.value)} onKeyDown={(e) => { if (e.key === "Enter") { e.preventDefault(); sendText(); } }}
            placeholder="Type here" aria-label="Type into the page"
            autoComplete="off" autoCapitalize="off" autoCorrect="off" spellCheck={false}
            className="h-9 min-w-0 flex-1 rounded-[10px] border border-transparent bg-white/[0.06] px-3 text-[13.5px] text-ink outline-none placeholder:text-ink-3 focus:border-champagne/50" />
          <Button size="sm" variant="primary" disabled={!text} onClick={sendText}>Type</Button>
          {(["Tab", "Enter", "Backspace"] as const).map((k) => (
            <Button key={k} size="sm" variant="ghost" onClick={() => send({ type: "key", key: k })}>{k === "Backspace" ? "⌫" : k}</Button>
          ))}
        </div>
        <p className="mt-2 text-[12px] text-ink-3">
          {zoom ? "Drag to move around the form. Choose Fit to scroll the page." : "Select a field on the form to type. InternPilot continues after verification."}
        </p>
      </>}
    </div>
  );
}
