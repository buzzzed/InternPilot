import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { gw } from "./api";

interface Prefs { flight_report: boolean; email_ready: boolean; send_hour_utc: number }

/** Opt-in email of the Daily Flight Report (sent once a day; off by default). */
export function Notifications() {
  const qc = useQueryClient();
  const q = useQuery({ queryKey: ["gw-notifications"], queryFn: () => gw<Prefs>("/gw/me/notifications") });
  const save = useMutation({
    mutationFn: (on: boolean) => gw<Prefs>("/gw/me/notifications", { flight_report: on }, "PUT"),
    onSuccess: (p) => qc.setQueryData(["gw-notifications"], p),
  });
  const p = q.data;
  if (q.error) return <p className="text-[13.5px] text-ink-3">Notification settings are unavailable right now.</p>;
  if (!p) return <div className="h-12" aria-busy="true" />;
  return (
    <div className="grid gap-2">
      <label className="flex items-start gap-3 text-[13.5px] text-ink">
        <input type="checkbox" className="mt-1" checked={p.flight_report} disabled={save.isPending}
          onChange={(e) => save.mutate(e.target.checked)} />
        <span>
          Email me the Daily Flight Report
          <span className="block text-[12.5px] text-ink-3">Once a day, in the morning: what was found, submitted and waiting for you. Sent only on days your agent ran.</span>
        </span>
      </label>
      {p.flight_report && !p.email_ready && <p className="text-[12.5px] text-warn-ink">Email isn't set up on the server yet, so reports start once it is.</p>}
      {save.error && <p role="alert" className="text-[13px] text-bad-ink">{save.error instanceof Error ? save.error.message : String(save.error)}</p>}
    </div>
  );
}
