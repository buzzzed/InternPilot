import { useState } from "react";
import { useProfile, useSaveProfile } from "../../api/queries";
import type { Referral } from "../../api/types";
import { CompanyLogo } from "../../components/CompanyLogo";
import * as Icon from "../../components/icons";
import { EmptyState } from "../../components/kit";
import { Button, ErrorState, Loading } from "../../components/ui";

const field = "h-9 w-full rounded-[8px] border border-line bg-white/[0.04] px-3 text-[13.5px] text-ink placeholder:text-ink-3";

/** Confirmed referrals: the only source of a "Yes" when an application asks whether you were referred. */
export default function Referrals() {
  const q = useProfile();
  const save = useSaveProfile();
  const [draft, setDraft] = useState<Referral>({ company: "", name: "", email: "", relationship: "" });
  if (q.isLoading) return <Loading rows={3} />;
  if (q.error) return <ErrorState error={q.error} />;
  const list = q.data?.profile.referrals ?? [];
  const put = (next: Referral[]) => save.mutate({ section: "referrals", value: next });
  const add = () => {
    if (!draft.company.trim() || !draft.name.trim()) return;
    put([...list, { ...draft, company: draft.company.trim(), name: draft.name.trim(), email: draft.email?.trim() ?? "" }]);
    setDraft({ company: "", name: "", email: "", relationship: "" });
  };

  return (
    <div className="grid max-w-3xl gap-4">
      <p className="text-[13.5px] leading-relaxed text-ink-2">
        Add a company only when someone there has actually referred you. When an application asks whether you were
        referred, InternPilot answers <span className="text-ink">Yes</span> with this name for these companies
        and <span className="text-ink">No</span> everywhere else.
      </p>
      {list.length ? (
        <ul className="divide-y divide-white/[0.06] overflow-hidden surface">
          {list.map((r, i) => (
            <li key={`${r.company}-${i}`} className="flex items-center gap-3 px-4 py-3">
              <CompanyLogo company={r.company} size={28} />
              <div className="min-w-0 flex-1">
                <div className="text-[13.5px] font-medium text-ink">{r.company}</div>
                <div className="truncate text-[12.5px] text-ink-3">
                  Referred by {r.name}{r.relationship ? ` · ${r.relationship}` : ""}{r.email ? ` · ${r.email}` : ""}
                </div>
              </div>
              <Button aria-label={`Remove referral at ${r.company}`} disabled={save.isPending}
                onClick={() => put(list.filter((_, j) => j !== i))}>Remove</Button>
            </li>
          ))}
        </ul>
      ) : (
        <EmptyState title="No confirmed referrals" icon={<Icon.Message size={18} />}>
          Until you add one, every “Were you referred?” question is answered No.
        </EmptyState>
      )}
      <form className="grid gap-2 surface p-4 sm:grid-cols-2" onSubmit={(e) => { e.preventDefault(); add(); }}>
        <label className="grid gap-1 text-[12.5px] text-ink-2">Company
          <input className={field} required value={draft.company} onChange={(e) => setDraft({ ...draft, company: e.target.value })} placeholder="Acme Robotics" />
        </label>
        <label className="grid gap-1 text-[12.5px] text-ink-2">Who referred you
          <input className={field} required value={draft.name} onChange={(e) => setDraft({ ...draft, name: e.target.value })} placeholder="Their full name" />
        </label>
        <label className="grid gap-1 text-[12.5px] text-ink-2">Their work email (optional)
          <input className={field} type="email" value={draft.email ?? ""} onChange={(e) => setDraft({ ...draft, email: e.target.value })} />
        </label>
        <label className="grid gap-1 text-[12.5px] text-ink-2">How you know them (optional)
          <input className={field} value={draft.relationship ?? ""} onChange={(e) => setDraft({ ...draft, relationship: e.target.value })} placeholder="Former teammate" />
        </label>
        <div className="sm:col-span-2">
          <Button variant="primary" type="submit" disabled={save.isPending || !draft.company.trim() || !draft.name.trim()}>
            <Icon.Plus size={13} /> Add referral
          </Button>
        </div>
        {save.error && <div className="sm:col-span-2"><ErrorState error={save.error} /></div>}
      </form>
    </div>
  );
}
