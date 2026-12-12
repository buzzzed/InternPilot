import { useMutation, useQuery } from "@tanstack/react-query";
import type { ReactNode } from "react";
import { Link } from "react-router-dom";
import { api, post } from "../../api/client";
import { Dot } from "../../components/kit";
import { Button, ErrorState, Loading } from "../../components/ui";
import { ago } from "../../lib/format";

// Connected accounts: what each connection is, whether it works now, and how it is made. Secrets never reach the page.

interface Accounts {
  sign_in: { cloud: boolean; sessions: number | null; url: string | null };
  ai: { connected: boolean; source: string; model: string; fast_model: string; daily_budget_usd: number; problems?: string[] };
  email: { connected: boolean; configured: boolean; provider: string | null; label: string | null; account: string | null;
           last_sync: number | null; last_error: string | null };
  linkedin: { connected: boolean; method: string };
  runway: { connected: boolean; enabled: boolean; method: string };
}

function Row({ name, tone, status, children, action }: {
  name: string; tone: "good" | "warn" | "muted" | "bad"; status: string; children: ReactNode; action?: ReactNode;
}) {
  return (
    <div className="flex flex-col gap-3 px-5 py-4 sm:flex-row sm:items-start sm:justify-between sm:gap-6">
      <div className="min-w-0">
        <div className="flex items-center gap-2 text-[14px] text-ink">{name}
          <span className="flex items-center gap-1.5 text-[12px] text-ink-3"><Dot tone={tone} />{status}</span>
        </div>
        <div className="mt-1 text-[12.5px] leading-relaxed text-ink-2">{children}</div>
      </div>
      {action && <div className="flex shrink-0 gap-2">{action}</div>}
    </div>
  );
}

export default function AccountsPage() {
  const q = useQuery({ queryKey: ["accounts"], queryFn: () => api<Accounts>("/api/accounts"), refetchInterval: 15_000 });
  const signOut = useMutation({
    mutationFn: (everywhere: boolean) => post("/api/auth/logout", { everywhere }),
    onSuccess: () => window.location.assign("/login"),
  });
  if (q.isLoading) return <Loading rows={5} />;
  if (q.error) return <ErrorState error={q.error} />;
  const a = q.data!;
  const sourceLabel = { environment: "server environment", keychain: "secure storage", none: "not set" }[a.ai.source] ?? a.ai.source;
  return (
    <div className="max-w-3xl">
      <h1 className="font-display text-[40px] leading-none">Accounts</h1>
      <p className="mb-8 mt-2 text-[14px] text-ink-2">Every connection InternPilot uses, and whether it's working.</p>
      <div className="divide-y divide-white/[0.06] surface">
        <Row name="InternPilot sign-in" tone="good" status={a.sign_in.cloud ? "Signed in" : "This computer only"}
          action={a.sign_in.cloud ? (
            <>
              <Button size="sm" onClick={() => signOut.mutate(false)} disabled={signOut.isPending}>Sign out</Button>
              <Button size="sm" variant="ghost" onClick={() => window.confirm("Sign out on every device?") && signOut.mutate(true)}
                disabled={signOut.isPending}>Everywhere</Button>
            </>
          ) : undefined}>
          {a.sign_in.cloud
            ? <>Password plus authenticator code. {a.sign_in.sessions} active session{a.sign_in.sessions === 1 ? "" : "s"}; each lasts 30 days.</>
            : <>Running locally: only this computer can open the dashboard.</>}
        </Row>
        <Row name="Email" tone={a.email.connected ? (a.email.last_error ? "warn" : "good") : "muted"}
          status={a.email.connected ? `${a.email.label} connected` : "Not connected"}
          action={<Link to="/settings/email"><Button size="sm">{a.email.connected ? "Manage" : "Connect"}</Button></Link>}>
          {a.email.connected
            ? <>Read-only: confirmations, interviews, assessments, rejections and recruiter replies are matched to your applications.
                {a.email.account ? <> {a.email.account}.</> : null} {a.email.last_sync ? <>Last checked {ago(a.email.last_sync)}.</> : null}
                {a.email.last_error ? <span className="block text-warn">{a.email.last_error}</span> : null}</>
            : <>Connect Gmail or Outlook so application updates appear next to each application.</>}
        </Row>
        <Row name="AI (Anthropic)" tone={!a.ai.connected ? "bad" : a.ai.problems?.length ? "warn" : "good"}
             status={!a.ai.connected ? "No API key" : a.ai.problems?.length ? "Needs attention" : "Connected"}>
          Writes answers and checks recruiters with <span className="font-mono text-[12px] text-ink">{a.ai.model}</span>,
          classifies with <span className="font-mono text-[12px] text-ink">{a.ai.fast_model}</span>. Key: {sourceLabel}.
          Spending stops for the day at ${a.ai.daily_budget_usd}.
          {a.ai.problems?.map((p) => <span key={p} className="block text-warn">{p}</span>)}
        </Row>
        <Row name="LinkedIn" tone="muted" status="Your own browser">
          LinkedIn has no API that lets individuals search people or send messages, and automating linkedin.com breaks its
          terms. Outreach finds recruiters with web search, checks them, and gives direct profile links that open in your
          own signed-in browser, with your message copied and ready to send.
        </Row>
        <Row name="Internship discovery" tone="good" status="Built in" action={<Link to="/settings/sources" className="text-[12.5px] text-ink-2 hover:text-ink">Sources</Link>}>
          InternPilot finds internships itself, directly from employers' public job boards, on the server. No Runway account or
          subscription is needed (InternPilot never signs in to Runway). A posting you find anywhere else can still be added with Add in
          Explore.
        </Row>
      </div>
    </div>
  );
}
