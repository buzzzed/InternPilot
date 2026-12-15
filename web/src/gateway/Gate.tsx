// Decides what to show: the app on a personal install; on the beta server, the public homepage and account pages
// until someone is signed in (and has confirmed their email), then their own InternPilot at the same "/".
import { createContext, lazy, Suspense, useContext, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { Navigate, Route, Routes, useLocation } from "react-router-dom";
import { Mark } from "../components/Logo";
import { Button, Input } from "../components/ui";
import { LiveProvider } from "../lib/LiveProvider";
import { detectGateway, type GwConfig, type GwMe, gw, signOut, useMe, useRefreshMe } from "./api";
import { AuthShell, Forgot, Join, Login, Notice, Reset, Setup, VerifyEmail, Waitlist } from "./AuthPages";

import { Privacy, Terms } from "./Legal";

// The app is its own chunk, so a visitor reading the homepage doesn't download the dashboard.
// Avoid a second Suspense fallback after account resolution. Fetch the public
// chunk only for a visitor who actually opens the page.
function PublicPage({signedIn=false}:{signedIn?:boolean}){
  const page=useQuery({queryKey:["public-home"],queryFn:()=>import("./Home"),staleTime:Infinity,retry:false});
  if(page.isError)return <main className="p-8"><p>Couldn’t load this page.</p><a className="underline" href="/login">Sign in</a> · <button onClick={()=>window.location.reload()}>Reload</button></main>;
  const Home=page.data?.default;
  return Home?<Home signedIn={signedIn}/>:<Splash/>;
}
const App = lazy(() => import("../App").then((m) => ({ default: m.App })));
const MfaSetup = lazy(() => import("./Account").then((m) => ({ default: m.MfaSetup })));

const GatewayContext = createContext<GwMe | null>(null);
/** The signed-in beta account, or null on a personal install. */
export const useGateway = () => useContext(GatewayContext);

declare global { interface Window { __ipGateway?: boolean } }

function Splash() {
  return <div className="flex h-full items-center justify-center"><Mark size={28} className="animate-pulse opacity-70" /></div>;
}

export function Root() {
  const { data: config, isError, refetch } = useQuery({
    queryKey: ["gw", "config"], queryFn: detectGateway, retry: false, networkMode: "always", staleTime: Infinity,
  });
  if (isError) return (
    <main className="flex min-h-full flex-col items-center justify-center gap-4 px-6 text-center">
      <Mark size={28} />
      <h1 className="font-display text-3xl">Can't reach InternPilot</h1>
      <p role="alert">Check your connection and try again.</p>
      <Button onClick={() => void refetch()}>Try again</Button>
    </main>
  );
  if (config === undefined) return <Splash />;
  if (config === null) return <LiveProvider><Suspense fallback={<Splash />}><App /></Suspense></LiveProvider>;
  window.__ipGateway = true;
  return <GatewayRoot config={config} />;
}

function GatewayRoot({ config }: { config: GwConfig }) {
  const me = useMe();
  const loc = useLocation();
  const shared = (
    <>
      <Route path="/terms" element={<Terms />} />
      <Route path="/privacy" element={<Privacy />} />
      <Route path="/verify-email" element={<VerifyEmail />} />
      <Route path="/reset" element={<Reset />} />
    </>
  );
  if (me.isLoading) return <Splash />;
  if (me.error) {
    return <AuthShell title="Can't reach InternPilot" sub="The server didn't answer. Check your connection and reload."><Button onClick={() => window.location.reload()}>Reload</Button></AuthShell>;
  }
  if (!me.data) {
    // Any other address is a page of the app: sign in first, then land where the link pointed.
    const next = `?next=${encodeURIComponent(loc.pathname + loc.search)}`;
    return (
      <Routes>
        {shared}
        <Route path="/" element={<PublicPage />} />
        <Route path="/welcome" element={<Navigate to="/" replace />} />
        <Route path="/login" element={<Login />} />
        <Route path="/join" element={<Join config={config} />} />
        <Route path="/invite" element={<Navigate to={`/join${loc.search}`} replace />} />
        <Route path="/forgot" element={<Forgot config={config} />} />
        <Route path="/waitlist" element={<Waitlist config={config} />} />
        <Route path="/request-access" element={<Waitlist config={config} />} />
        {config.setup_needed && <Route path="/setup" element={<Setup />} />}
        <Route path="*" element={<Navigate to={`/login${next}`} replace />} />
      </Routes>
    );
  }
  const u = me.data.user;
  if (PUBLIC_ONLY.includes(loc.pathname)) return <Navigate to="/" replace />;
  let gate: React.ReactNode = null;
  const area = loc.pathname.toLowerCase().replace(/\/+$/, "");
  if (u.role === "admin" && !u.mfa) gate = <AdminMfa email={u.email} />;
  else if (u.role === "admin" && !u.mfa_session && (area === "/admin" || area === "/account")) {
    gate = <AdminUnlock area={area} />;
  }
  else if (u.role !== "admin" && u.status === "pending") gate = <Pending />;
  else if (u.role !== "admin" && !u.email_verified) gate = <ConfirmEmail email={u.email} emailConfigured={config.email_configured} />;
  return (
    <Routes>
      {shared}
      {/* The homepage stays readable when signed in, with "Go to app" in place of the ways in. */}
      <Route path="/welcome" element={<PublicPage signedIn />} />
      <Route path="*" element={gate ?? (
        <GatewayContext.Provider value={me.data}>
          <LiveProvider><Suspense fallback={<Splash />}><App /></Suspense></LiveProvider>
        </GatewayContext.Provider>
      )} />
    </Routes>
  );
}

const PUBLIC_ONLY = ["/login", "/join", "/invite", "/setup", "/forgot", "/waitlist", "/request-access"];

function SignOutLink() {
  return <button type="button" onClick={() => void signOut()} className="text-[13px] text-ink-2 hover:text-ink">Sign out</button>;
}

function AdminUnlock({ area }: { area: "/account" | "/admin" }) {
  const section = area === "/account" ? "account settings" : "beta admin";
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  return <AuthShell title={`Unlock ${section}`} sub="Your dashboard is already open. Confirm your InternPilot password to access account and administrator controls.">
    <form className="space-y-4" onSubmit={async event => {
      event.preventDefault();
      const form = event.currentTarget;
      const password = new FormData(form).get("password");
      form.reset();
      setBusy(true);
      try {
        await gw("/gw/signin/google/admin", { password });
        window.location.replace(area);
      } catch (e) {
        setError(e instanceof Error ? e.message : "Could not unlock settings.");
        setBusy(false);
      }
    }}>
      {error && <Notice>{error}</Notice>}
      <Input type="password" autoComplete="current-password" required aria-label="InternPilot password"
        placeholder="InternPilot password" name="password" />
      <Button type="submit" disabled={busy}>Unlock {section}</Button>
      <a className="block text-sm underline" href="/">Back to dashboard</a>
    </form>
  </AuthShell>;
}

function AdminMfa({ email }: { email: string }) {
  const refresh = useRefreshMe();
  return (
    <AuthShell wide title="Add an authenticator app" sub="The administrator account opens the beta's controls, so it always needs a code from your phone at sign-in.">
      <Suspense fallback={null}><MfaSetup email={email} onDone={() => void refresh()} /></Suspense>
      <div className="mt-6"><SignOutLink /></div>
    </AuthShell>
  );
}

function Pending() {
  return (
    <AuthShell title="Almost there" sub="Your account is waiting for the beta administrator's approval. You'll be able to start once it's approved.">
      <SignOutLink />
    </AuthShell>
  );
}

export function ConfirmEmail({ email, emailConfigured }: { email: string; emailConfigured: boolean }) {
  const refresh = useRefreshMe();
  const [note, setNote] = useState<{ text: string; tone: "good" | "info" | "bad" } | null>(null);
  const [busy, setBusy] = useState(false);
  const resend = async () => {
    setBusy(true);
    try {
      const r = await gw<{ sent: boolean }>("/gw/verify/resend", {});
      setNote(r.sent ? { text: "Sent. Check your inbox (and spam).", tone: "good" }
        : { text: "Email isn't set up on this beta yet. Ask the administrator to confirm your address.", tone: "info" });
    } catch (e) {
      setNote({ text: e instanceof Error ? e.message : "Couldn't send it. Try again in a minute.", tone: "bad" });
    } finally { setBusy(false); }
  };
  // Without email on the server there is no link to send: the administrator confirms the address, and this page
  // only needs a way to see that it happened without signing out and in again.
  const check = async () => {
    setBusy(true);
    await refresh();
    setBusy(false);
    setNote({ text: "Not confirmed yet. Ask the beta administrator to confirm your address, then check again.", tone: "info" });
  };
  return (
    <AuthShell title="Confirm your email" sub={emailConfigured
      ? <>We sent a link to <span className="text-ink">{email}</span>. Open it to start using InternPilot.</>
      : <>Your address, <span className="text-ink">{email}</span>, needs confirming before you start.</>}>
      <div className="space-y-4">
        {note && <Notice tone={note.tone}>{note.text}</Notice>}
        {!emailConfigured && !note && <Notice tone="info">Email isn't set up on this beta yet, so the administrator will confirm your address for you.</Notice>}
        <div className="flex items-center justify-between gap-3">
          {emailConfigured
            ? <Button disabled={busy} onClick={() => void resend()}>Send the link again</Button>
            : <Button disabled={busy} onClick={() => void check()}>Check again</Button>}
          <SignOutLink />
        </div>
      </div>
    </AuthShell>
  );
}
