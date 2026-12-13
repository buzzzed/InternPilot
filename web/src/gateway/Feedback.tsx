// "Send feedback": a small form any signed-in beta user can open from the header or the floating button.
import { useMutation } from "@tanstack/react-query";
import { useState } from "react";
import { useLocation } from "react-router-dom";
import * as Icon from "../components/icons";
import { SuccessCheck } from "../components/kit";
import { Button, cx, Drawer, Select } from "../components/ui";
import { GwError, gw } from "./api";
import { Notice } from "./AuthPages";

const KINDS = [
  { value: "bug", label: "Something broke" },
  { value: "inaccurate_answer", label: "An answer was wrong" },
  { value: "broken_listing", label: "A listing is broken or closed" },
  { value: "application_failure", label: "An application failed" },
  { value: "improvement", label: "An idea or improvement" },
  { value: "general", label: "Something else" },
];

export function FeedbackButton() {
  const [open, setOpen] = useState(false);
  return (
    <>
      <button type="button" onClick={() => setOpen(true)} aria-label="Send feedback"
        className="glass fixed bottom-[calc(80px+env(safe-area-inset-bottom))] right-4 z-30 flex h-10 items-center gap-2 rounded-[7px] px-4 text-[13px] text-ink-2 transition-colors hover:text-ink md:bottom-5 md:right-5">
        <Icon.Message size={14} /> Feedback
      </button>
      <FeedbackDrawer open={open} onClose={() => setOpen(false)} />
    </>
  );
}

export function FeedbackDrawer({ open, onClose }: { open: boolean; onClose: () => void }) {
  const loc = useLocation();
  const [kind, setKind] = useState("bug");
  const [message, setMessage] = useState("");
  const [context, setContext] = useState(true);
  const jobId = new URLSearchParams(loc.search).get("job") ?? loc.pathname.match(/^\/verify\/([^/]+)/)?.[1] ?? "";
  const m = useMutation({
    mutationFn: () => gw("/gw/feedback", { kind, message, page: loc.pathname, job_id: jobId, include_context: context }),
    onSuccess: () => setMessage(""),
  });
  const close = () => { m.reset(); onClose(); };
  return (
    <Drawer open={open} onClose={close} title="Send feedback" width={460}>
      {m.isSuccess ? (
        <div className="flex flex-col items-start gap-3">
          <SuccessCheck size={36} />
          <p className="text-[14px] text-ink-2">Thanks. The beta administrator reads every note.</p>
          <Button onClick={close}>Close</Button>
        </div>
      ) : (
        <form className="space-y-4" onSubmit={(e) => { e.preventDefault(); m.mutate(); }}>
          {m.error && <Notice>{m.error instanceof GwError ? m.error.message : "Couldn't send it. Try again."}</Notice>}
          <div className="flex flex-col gap-1.5">
            <span className="text-[12.5px] font-medium text-ink-2">What's it about?</span>
            <Select label="Feedback type" value={kind} onChange={setKind} options={KINDS} />
          </div>
          <label className="block">
            <span className="mb-1.5 block text-[12.5px] font-medium text-ink-2">Tell us what happened</span>
            <textarea value={message} onChange={(e) => setMessage(e.target.value)} rows={7} maxLength={4000} required
              placeholder="What you did, what you expected, and what happened instead."
              className="w-full rounded-[12px] border border-white/[0.07] bg-white/[0.05] px-3.5 py-2.5 text-[14px] text-ink placeholder:text-ink-3 focus:border-champagne/60 focus:outline-none" />
          </label>
          <label className="flex items-start gap-2.5 text-[13px] leading-snug text-ink-2">
            <input type="checkbox" className="mt-0.5" checked={context} onChange={(e) => setContext(e.target.checked)} />
            <span>Include the page I'm on{jobId ? " and this internship's id" : ""} and my browser type. Nothing from your profile or resume is attached.</span>
          </label>
          <Button variant="primary" type="submit" disabled={m.isPending || message.trim().length < 3} className={cx("w-full")}>
            {m.isPending ? "Sending…" : "Send feedback"}
          </Button>
        </form>
      )}
    </Drawer>
  );
}
