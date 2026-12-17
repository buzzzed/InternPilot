import { useMutation, useQuery } from "@tanstack/react-query";
import { Button, cx } from "../components/ui";
import { gw } from "./api";

interface PlanInfo { label: string; price_usd: number; applications_month: number; trial_total?: number | null; buyable: boolean }
export interface BillingView {
  open: boolean; test_mode: boolean;
  entitlement: { plan: string; label: string; applications_month: number; trial_total?: number | null; overridden: boolean };
  used?: { month: number; total: number } | null;
  plans: Record<string, PlanInfo>;
  subscription: { status: string | null; plan: string | null; current_period_end: number | null; manageable: boolean };
}

const ORDER = ["economy", "business", "first_class"];

/** Plan and billing. Stripe test mode only: no real card is ever charged from here. */
export function Billing() {
  const q = useQuery({ queryKey: ["gw-billing"], queryFn: () => gw<BillingView>("/gw/billing") });
  const go = useMutation({
    mutationFn: (path: { url: string; plan?: string }) => gw<{ url: string }>(path.url, path.plan ? { plan: path.plan } : {}),
    onSuccess: (r) => { window.location.assign(r.url); },
  });
  const v = q.data;
  if (q.error) return <p className="text-[13.5px] text-ink-3">Billing is unavailable right now.</p>;
  if (!v) return <div className="h-24" aria-busy="true" />;
  const current = v.entitlement.plan;
  const pastDue = v.subscription.status === "past_due";
  return (
    <div className="grid gap-4">
      {v.used && (
        <p className="text-[13.5px] text-ink-2">
          {v.entitlement.trial_total
            ? <>You've used <span className="num text-ink">{Math.min(v.used.total, v.entitlement.trial_total)}</span> of your {v.entitlement.trial_total} free trial applications.</>
            : <>This month you've used <span className="num text-ink">{v.used.month}</span> of {v.entitlement.applications_month} applications. It resets on the 1st.</>}
        </p>
      )}
      {!v.open && !v.entitlement.trial_total && <p className="text-[13.5px] text-ink-2">Paid plans aren't open yet. During the beta your allowance is {v.entitlement.applications_month} applications a month at no cost.</p>}
      {pastDue && <p role="alert" className="text-[13.5px] text-bad-ink">Your last payment didn't go through. Update your card in Manage billing to keep your plan.</p>}
      <div className="grid gap-3 sm:grid-cols-3">
        {ORDER.filter((k) => v.plans[k]).map((k) => {
          const p = v.plans[k]!;
          const here = current === k;
          return (
            <div key={k} className={cx("rounded-[14px] border p-4", here ? "border-champagne/60 bg-white/[0.05]" : "border-line")}>
              <div className="flex items-baseline justify-between gap-2">
                <h3 className="text-[15px] font-semibold text-ink">{p.label}</h3>
                {here && <span className="text-[12px] text-champagne">Your plan</span>}
              </div>
              <p className="num mt-1 text-[22px] font-semibold text-ink">{p.price_usd ? `$${p.price_usd.toFixed(2)}` : "Free"}<span className="text-[12.5px] font-normal text-ink-3">{p.price_usd ? " / month" : ""}</span></p>
              <p className="mt-1 text-[13px] text-ink-2">{p.trial_total ? `${p.trial_total} autonomous applications to try it, once` : `${p.applications_month} autonomous applications a month`}</p>
              {v.open && p.buyable && !here && !v.subscription.manageable && (
                <Button className="mt-3 w-full" variant="primary" disabled={go.isPending}
                  onClick={() => go.mutate({ url: "/gw/billing/checkout", plan: k })}>Choose {p.label}</Button>
              )}
            </div>
          );
        })}
      </div>
      <p className="text-[12.5px] text-ink-3">An application uses one credit when it's submitted, or filled in and handed to you to submit. Discovery, matching, tracking and drafts are included on every plan. Failed attempts and the agent's own retries never count.</p>
      {v.subscription.manageable && (
        <div><Button disabled={go.isPending} onClick={() => go.mutate({ url: "/gw/billing/portal" })}>Manage billing</Button></div>
      )}
      {go.error && <p role="alert" className="text-[13.5px] text-bad-ink">{go.error instanceof Error ? go.error.message : String(go.error)}</p>}
    </div>
  );
}
