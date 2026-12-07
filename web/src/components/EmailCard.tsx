import { useState } from "react";
import { KIND_LABEL } from "../api/mail";
import type { MailEmail } from "../api/types";
import { ago } from "../lib/format";
import * as Icon from "./icons";
import { Badge, Button, cx } from "./ui";

const TONE: Record<string, "good" | "bad" | "accent" | "warn" | "serious" | "neutral" | "info"> = {
  confirmation: "good", rejection: "bad", interview: "accent", recruiter_response: "accent", assessment: "warn",
  status_update: "info", needs_attention: "serious",
};

/** A verification code from an email, shown for you to copy and type yourself. InternPilot never types it. */
export function CodeChip({ code }: { code: string }) {
  const [copied, setCopied] = useState(false);
  return (
    <span className="inline-flex items-center gap-1.5">
      <code className="rounded-[6px] bg-white/[0.08] px-2 py-0.5 font-mono text-[14px] tracking-[0.12em] text-ink">{code}</code>
      <Button size="sm" variant="ghost" aria-label="Copy code" onClick={() => { void navigator.clipboard?.writeText(code); setCopied(true); setTimeout(() => setCopied(false), 1500); }}>
        {copied ? <Icon.Check size={12} /> : <Icon.Copy size={12} />}
      </Button>
    </span>
  );
}

export function KindBadge({ kind, code }: { kind: string; code?: boolean }) {
  return <Badge tone={TONE[kind] ?? "neutral"}>{code ? "Verification code" : KIND_LABEL[kind] ?? kind}</Badge>;
}

const mailLink = (u: string | null) => (u && /^https:\/\/(outlook\.(office|office365|live)\.com|mail\.google\.com)\//.test(u) ? u : null);

export function EmailRow({ e, showJob = true, className }: { e: MailEmail; showJob?: boolean; className?: string }) {
  const link = mailLink(e.web_link);
  const who = e.company ?? e.sender_name ?? e.sender_address ?? "Unknown sender";
  return (
    <div className={cx("min-w-0 py-2.5", className)}>
      <div className="flex flex-wrap items-center gap-2 text-[12.5px]">
        <KindBadge kind={e.kind} code={!!e.code} />
        <span className="text-ink">{who}</span>
        {showJob && e.title && <span className="truncate text-ink-3">· {e.title}</span>}
        <span className="ml-auto shrink-0 text-ink-3" title={e.received_at}>{ago(e.received_at)}</span>
      </div>
      <div className="mt-1 truncate text-[13px] text-ink-2">{e.subject || "(no subject)"}</div>
      {e.code && <div className="mt-1.5"><CodeChip code={e.code} /></div>}
      <div className="mt-1 flex flex-wrap gap-x-3 text-[11.5px] text-ink-3">
        {e.action && <span className="text-ink-2">{e.action}</span>}
        {e.match === "ambiguous" && <span>Several applications at this company; not linked for certain</span>}
        {e.match === "none" && <span>Not linked to an application</span>}
        {e.classified_by === "llm" && <span>Labelled by the model</span>}
        {e.classified_by === "default" && <span>An email about this application</span>}
        {link && <a href={link} target="_blank" rel="noreferrer" className="underline-offset-2 hover:text-ink hover:underline">{link.includes("mail.google.com") ? "Open in Gmail ↗" : "Open in Outlook ↗"}</a>}
      </div>
    </div>
  );
}
