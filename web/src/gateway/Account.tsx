import { SignInMethods } from "./SignInMethods";
import { Billing } from "./Billing";
import { Notifications } from "./Notifications";
// The signed-in person's account: password, authenticator app, devices, agent permission, export and deletion.
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { type ReactNode, useRef, useState } from "react";
import { Link } from "react-router-dom";
import { PageHeader, SuccessCheck } from "../components/kit";
import { Button, cx, Input } from "../components/ui";
import { day, GwError, gw, type GwUser, signOut, useMe, useRefreshMe, when } from "./api";
import { Notice } from "./AuthPages";

function Section({ title, sub, children, danger }: { title: string; sub?: ReactNode; children: ReactNode; danger?: boolean }) {
  return (
    <section className={cx("surface rounded-[20px] p-5 md:p-6", danger && "shadow-[inset_0_0_0_1px_rgb(226_100_92/0.25)]")}>
      <h2 className="font-display text-[24px] leading-tight text-ink">{title}</h2>
      {sub && <p className="mt-1 max-w-2xl text-[13.5px] leading-relaxed text-ink-2">{sub}</p>}
      <div className="mt-4">{children}</div>
    </section>
  );
}

function errText(e: unknown) {
  return e instanceof GwError ? e.message : e ? "Something went wrong." : null;
}

/** Turn on an authenticator app: scan, confirm a code, keep the recovery codes. */
export function MfaSetup({ email, onDone }: { email: string; onDone?: () => void }) {
  const [begin, setBegin] = useState<{ secret: string; qr: string } | null>(null);
  const [code, setCode] = useState("");
  const [codes, setCodes] = useState<string[] | null>(null);
  const passwordForm = useRef<HTMLFormElement>(null);
  const start = useMutation({
    gcTime: 0,
    mutationFn: () => {
      // Password managers may fill the native control without firing a React change event.
      const password = new FormData(passwordForm.current!).get("password");
      return gw<{ secret: string; qr: string }>("/gw/account/mfa/begin", { password });
    },
    onSuccess: (r) => setBegin(r),
  });
  const enable = useMutation({
    gcTime: 0,
    mutationFn: () => gw<{ recovery_codes: string[] }>("/gw/account/mfa/enable", { code }),
    onSuccess: (r) => setCodes(r.recovery_codes),
  });
  if (codes) {
    return (
      <div className="space-y-3">
        <div className="flex items-center gap-2 text-[14px] text-good-ink"><SuccessCheck size={22} /> Authenticator app is on.</div>
        <p className="text-[13.5px] text-ink-2">Save these recovery codes somewhere safe. Each one signs you in once if you lose your phone. They won't be shown again.</p>
        <div className="grid max-w-md grid-cols-2 gap-1.5 rounded-[14px] bg-black/25 p-3 font-mono text-[13px] text-ink">
          {codes.map((c) => <span key={c}>{c}</span>)}
        </div>
        <Button variant="primary" onClick={onDone}>I've saved them</Button>
      </div>
    );
  }
  if (!begin) {
    return (
      <form ref={passwordForm} className="space-y-2" onSubmit={(e) => { e.preventDefault(); start.mutate(); }}>
        <p className="break-words text-sm">Confirm your InternPilot password for <strong>{email}</strong>.</p>
        <input type="hidden" name="username" autoComplete="username" value={email} />
        {start.error && <Notice>{errText(start.error)}</Notice>}
        <div className="flex flex-wrap gap-2">
          <Input type="password" autoComplete="current-password" placeholder="Your password" aria-label="Your password" name="password" required className="h-[34px] w-56" />
          <Button variant="primary" type="submit" disabled={start.isPending}>Set up authenticator app</Button>
        </div>
      </form>
    );
  }
  return (
    <div className="flex flex-col gap-5 sm:flex-row">
      <img src={begin.qr} alt="QR code for your authenticator app" className="size-44 shrink-0 rounded-[14px] bg-white p-2" />
      <div className="min-w-0 space-y-3">
        <p className="text-[13.5px] leading-relaxed text-ink-2">Within 10 minutes, scan the code with an authenticator app (1Password, Google Authenticator, Authy…). Can't scan? Enter this key:</p>
        <code className="block break-all rounded-[10px] bg-black/25 px-3 py-2 text-[12.5px] text-ink">{begin.secret}</code>
        <form className="flex flex-wrap gap-2" onSubmit={(e) => { e.preventDefault(); enable.mutate(); }}>
          <Input inputMode="numeric" autoComplete="one-time-code" placeholder="6-digit code" value={code} onChange={(e) => setCode(e.target.value)} className="h-[34px] w-36" />
          <Button variant="primary" type="submit" disabled={enable.isPending || code.length < 6}>Turn on</Button>
        </form>
        {enable.error && <Notice>{errText(enable.error)}</Notice>}
        <Button disabled={enable.isPending} onClick={() => { setBegin(null); setCode(""); start.reset(); enable.reset(); }}>Start again</Button>
      </div>
    </div>
  );
}

function PasswordForm() {
  const [cur, setCur] = useState("");
  const [next, setNext] = useState("");
  const [confirm, setConfirm] = useState("");
  const m = useMutation({
    mutationFn: () => {
      if (next !== confirm) throw new GwError(400, "The two new passwords don't match.");
      return gw("/gw/account/password", { current: cur, new: next });
    },
    onSuccess: () => { setCur(""); setNext(""); setConfirm(""); },
  });
  return (
    <form className="grid max-w-md gap-2.5" onSubmit={(e) => { e.preventDefault(); m.mutate(); }}>
      {m.error && <Notice>{errText(m.error)}</Notice>}
      {m.isSuccess && <Notice tone="good">Password changed. Your other devices were signed out.</Notice>}
      <Input type="password" autoComplete="current-password" placeholder="Current password" value={cur} onChange={(e) => setCur(e.target.value)} className="h-10" />
      <Input type="password" autoComplete="new-password" placeholder="New password (12+ characters)" value={next} onChange={(e) => setNext(e.target.value)} className="h-10" />
      <Input type="password" autoComplete="new-password" placeholder="Confirm new password" value={confirm} onChange={(e) => setConfirm(e.target.value)} className="h-10" />
      <div><Button type="submit" disabled={m.isPending || !cur || !next}>Change password</Button></div>
    </form>
  );
}

type Sess = { id: string; created_at: number; seen_at: number; ip: string; agent: string; current: boolean };

function device(ua: string) {
  const b = /Edg\//.test(ua) ? "Edge" : /Chrome\//.test(ua) ? "Chrome" : /Firefox\//.test(ua) ? "Firefox" : /Safari\//.test(ua) ? "Safari" : "Browser";
  const os = /iPhone|iPad/.test(ua) ? "iOS" : /Android/.test(ua) ? "Android" : /Mac OS/.test(ua) ? "macOS" : /Windows/.test(ua) ? "Windows" : /Linux/.test(ua) ? "Linux" : "";
  return os ? `${b} on ${os}` : b;
}

function Sessions() {
  const qc = useQueryClient();
  const q = useQuery({ queryKey: ["gw", "sessions"], queryFn: () => gw<Sess[]>("/gw/account/sessions") });
  const revoke = useMutation({ mutationFn: (id: string) => gw(`/gw/account/sessions/${id}`, undefined, "DELETE"), onSuccess: () => qc.invalidateQueries({ queryKey: ["gw", "sessions"] }) });
  const all = useMutation({ mutationFn: () => gw("/gw/logout-all", {}), onSuccess: () => qc.invalidateQueries({ queryKey: ["gw", "sessions"] }) });
  return (
    <div className="space-y-2">
      {(q.data ?? []).map((s) => (
        <div key={s.id} className="flex items-center justify-between gap-3 rounded-[14px] bg-white/[0.04] px-3.5 py-2.5">
          <div className="min-w-0">
            <div className="text-[13.5px] text-ink">{device(s.agent)} {s.current && <span className="ml-1.5 rounded-[7px] bg-sage/15 px-2 py-0.5 text-[11px] text-sage">This device</span>}</div>
            <div className="text-[12px] text-ink-3">Signed in {when(s.created_at)} · last active {when(s.seen_at)}</div>
          </div>
          {!s.current && <Button size="sm" variant="ghost" onClick={() => revoke.mutate(s.id)} disabled={revoke.isPending}>Sign out</Button>}
        </div>
      ))}
      <div className="flex flex-wrap gap-2 pt-1">
        <Button onClick={() => all.mutate()} disabled={all.isPending}>Sign out other devices and forget trusted browsers</Button>
        <Button variant="ghost" onClick={() => void signOut()}>Sign out here</Button>
        {all.isSuccess && <p role="status">Other sessions and trusted browsers cleared.</p>}
      </div>
    </div>
  );
}

function AgentPermission({ user }: { user: GwUser }) {
  const refresh = useRefreshMe();
  const m = useMutation({ mutationFn: (authorized: boolean) => gw("/gw/account/agent", { authorized }), onSuccess: () => refresh() });
  return (
    <div className="flex flex-wrap items-center gap-3">
      <span className={cx("rounded-[7px] px-2.5 py-1 text-[12.5px]", user.agent_authorized ? "bg-good/15 text-good-ink" : "bg-warn/15 text-warn-ink")}>
        {user.agent_authorized ? "Allowed to work for you" : "Paused: permission revoked"}
      </span>
      <Button variant={user.agent_authorized ? "danger" : "primary"} onClick={() => m.mutate(!user.agent_authorized)} disabled={m.isPending}>
        {user.agent_authorized ? "Revoke permission" : "Allow again"}
      </Button>
    </div>
  );
}

function DeleteAccount() {
  const [password, setPassword] = useState("");
  const [confirm, setConfirm] = useState("");
  const m = useMutation({
    mutationFn: () => gw("/gw/account/delete", { password, confirm }),
    onSuccess: () => window.location.assign("/login"),
  });
  return (
    <form className="grid max-w-md gap-2.5" onSubmit={(e) => { e.preventDefault(); m.mutate(); }}>
      {m.error && <Notice>{errText(m.error)}</Notice>}
      <Input type="password" autoComplete="current-password" placeholder="Your password" value={password} onChange={(e) => setPassword(e.target.value)} className="h-10" />
      <Input placeholder='Type DELETE to confirm' value={confirm} onChange={(e) => setConfirm(e.target.value)} className="h-10" />
      <div><Button variant="danger" type="submit" disabled={m.isPending || confirm !== "DELETE" || !password}>Delete my account and data</Button></div>
    </form>
  );
}

export default function Account() {
  const me = useMe();
  const refresh = useRefreshMe();
  const [mfaOpen, setMfaOpen] = useState(false);
  const [pw, setPw] = useState("");
  const disable = useMutation({ mutationFn: () => gw("/gw/account/mfa/disable", { password: pw }), onSuccess: () => { setPw(""); void refresh(); } });
  const u = me.data?.user;
  if (!u) return null;
  return (
    <div className="mx-auto max-w-4xl pb-16">
      <PageHeader title="Account" sub={<>{u.email} · member since {day(u.created_at)}</>} />
      <div className="space-y-4 px-4 md:px-8">
        <Section title="Your data" sub={<>Your profile, resume and answers are edited in <Link to="/profile" className="text-champagne underline underline-offset-2 hover:text-ink">My Profile</Link>; connected email and outreach keys in <Link to="/settings" className="text-champagne underline underline-offset-2 hover:text-ink">Settings</Link>. Everything stays private to this account.</>}>
          <a href="/gw/account/export" className="inline-flex h-[34px] items-center rounded-[7px] bg-white/[0.08] px-4 text-[13.5px] font-medium text-ink hover:bg-white/[0.13]">Download everything (.zip)</a>
        </Section>
        <Section title="Plan" sub="Your allowance of autonomous applications."><Billing /></Section>
        <Section title="Notifications"><Notifications /></Section>
        <Section title="Password"><PasswordForm /></Section>
        <Section title="Sign-in methods"><SignInMethods account protectedAccount={u.role === "admin" || u.mfa} /></Section>
        <Section title="Authenticator app" sub="A code from your phone at sign-in, so a stolen password isn't enough.">
          {u.mfa ? (
            u.role === "admin" ? <p className="text-[13.5px] text-good-ink">On for email sign-in. Use a passkey to sign in without an app code.</p> : (
              <form className="flex flex-wrap items-center gap-2" onSubmit={(e) => { e.preventDefault(); disable.mutate(); }}>
                <span className="mr-2 text-[13.5px] text-good-ink">On</span>
                <Input type="password" placeholder="Password to turn off" value={pw} onChange={(e) => setPw(e.target.value)} className="h-[34px] w-56" />
                <Button type="submit" variant="ghost" disabled={!pw || disable.isPending}>Turn off</Button>
                {disable.error && <Notice>{errText(disable.error)}</Notice>}
              </form>
            )
          ) : mfaOpen ? <MfaSetup email={u.email} onDone={() => { setMfaOpen(false); void refresh(); }} /> : <Button variant="primary" onClick={() => setMfaOpen(true)}>Set up authenticator app</Button>}
        </Section>
        <Section title="Devices" sub="Where your account is signed in."><Sessions /></Section>
        <Section title="Agent permission" sub="InternPilot only acts for you while this is allowed. Revoking it pauses your agent at once: nothing is discovered, filled or researched until you allow it again.">
          <AgentPermission user={u} />
        </Section>
        {u.role !== "admin" && (
          <Section danger title="Delete account" sub="Removes your account, profile, resume, documents, answers, applications, outreach drafts and connected accounts from InternPilot. This can't be undone. Download your data first if you want a copy.">
            <DeleteAccount />
          </Section>
        )}
      </div>
    </div>
  );
}
