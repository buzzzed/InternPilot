import { useEffect, useRef, type ReactNode } from "react";
import type { ApplicationView, Job } from "../api/types";
import { CompanyLogo, useCompanyName } from "./CompanyLogo";
import { Mark } from "./Logo";

const stamp = new Intl.DateTimeFormat("en-US", {
  year: "numeric",
  month: "short",
  day: "numeric",
  hour: "numeric",
  minute: "2-digit",
  timeZoneName: "short",
});

interface ReceiptProps {
  application: ApplicationView;
  job: Pick<Job, "id" | "company" | "title" | "location">;
  children: ReactNode;
}

// A job can be marked submitted by the student after an uncertain result. Only the portal's
// recorded verdict for this exact attempt can issue a receipt. History must never replay it.
export function ApplicationReceipt({ application: a, job, children }: ReceiptProps) {
  const company = useCompanyName(job.company);
  const verification = a.evidence?.verification;
  const confirmed =
    a.job_id === job.id && a.status === "submitted" && a.dry_run === false && verification?.verdict === "confirmed";
  const ticket = useRef<HTMLElement>(null);
  const pending = useRef<number | null>(null);

  useEffect(() => {
    const issue = confirmed && pending.current === a.id;
    pending.current = a.status === "running" && a.dry_run === false ? a.id : null;
    const node = ticket.current;
    if (!issue || !node || !window.matchMedia) return;

    const reduced = window.matchMedia("(prefers-reduced-motion: reduce)");
    if (reduced.matches) return;
    let active = true;
    let context: { revert(): void } | undefined;
    const cancel = () => {
      active = false;
      context?.revert();
      reduced.removeEventListener("change", cancel);
    };
    reduced.addEventListener("change", cancel);
    // Content renders synchronously. If the chunk takes too long, leave the ticket in place.
    const start = performance.now();
    void import("gsap")
      .then(({ gsap }) => {
        if (!active || performance.now() - start > 120) return;
        context = gsap.context(() => {
          gsap
            .timeline({ defaults: { ease: "power3.out" } })
            .from(node, { yPercent: -8, opacity: 0.4, duration: 0.3 })
            .fromTo(
              "[data-stamp]",
              { clipPath: "inset(0 100% 0 0)" },
              { clipPath: "inset(0 0% 0 0)", duration: 0.2 },
              0.12,
            );
        }, node);
      })
      .catch(cancel);
    return cancel;
  }, [a.id, a.status, a.dry_run, confirmed]);

  if (!confirmed) return children;
  const at = verification.at || a.finished_at;
  const reference = verification.confirmation?.trim() || a.confirmation?.trim();
  return (
    <div className="overflow-clip">
      <article
        data-testid="submission-receipt"
        ref={ticket}
        aria-label="Application receipt"
        className="border border-line-strong border-t-[3px] border-t-ink bg-panel text-ink [overflow-wrap:anywhere]"
      >
        <header className="flex flex-wrap items-center justify-between gap-2 px-4 pt-4 sm:px-5">
          <div className="flex items-center gap-2 font-mono text-[11px] uppercase tracking-wider">
            <Mark size={18} /> Application receipt
          </div>
          <strong role="status" className="flex items-center gap-1.5 text-sm font-semibold text-good-ink">
            <svg data-stamp="" width="18" height="18" viewBox="0 0 18 18" aria-hidden="true">
              <path d="M2 9l4.5 4.5L16 4" fill="none" stroke="currentColor" strokeWidth="2.5" />
            </svg>
            Submission confirmed
          </strong>
        </header>
        <div className="flex items-center gap-3 px-4 py-5 sm:px-5">
          <CompanyLogo company={job.company} size={44} />
          <div className="min-w-0">
            <h2 className="font-display text-[26px] leading-tight">{job.title}</h2>
            <div className="mt-1 text-sm">
              {company} · {job.location || "Location not listed"}
            </div>
          </div>
        </div>
        <dl className="flex flex-wrap justify-between gap-3 px-4 pb-4 sm:px-5">
          <div>
            <dt className="label">Confirmed</dt>
            <dd className="mt-1 font-mono text-xs">
              {at && Number.isFinite(Date.parse(at)) ? (
                <time dateTime={at}>{stamp.format(new Date(at))}</time>
              ) : (
                "Time unavailable"
              )}
            </dd>
          </div>
          {reference && (
            <div className="min-w-0">
              <dt className="label">Reference</dt>
              <dd className="mt-1 font-mono text-xs">{reference}</dd>
            </div>
          )}
        </dl>
        <p className="border-t border-dashed border-line-strong px-4 py-3 text-[13px] text-ink-2 sm:px-5">
          Keep this receipt. Check your inbox and the employer’s portal for next steps.
        </p>
      </article>
    </div>
  );
}
