import { SignInMethods } from "./SignInMethods";
// Sign-in, invitation sign-up, password recovery, email confirmation, waitlist and first-time setup.
import { type FormEvent, type ReactNode, useEffect, useState } from "react";
import { Link, useNavigate, useSearchParams } from "react-router-dom";
import { SuccessCheck } from "../components/kit";
import { cx, Takeoff } from "../components/ui";
import { type GwConfig, GwError, gw, useMe, useRefreshMe } from "./api";
import { PublicHeader } from "./PublicChrome";

export function BetaBadge({ className }: { className?: string }) {
  return (
    <span className={cx("inline-flex h-6 items-center gap-2 rounded-[5px] px-2 font-display text-[12px] font-semibold text-champagne shadow-[inset_0_0_0_1px_rgb(255_195_138/0.3)]", className)}>
      <span aria-hidden className="size-[6px] rotate-45 border-[1.5px] border-copper" />Private beta
    </span>
  );
}

/** The frame of every account page: the homepage's header, and a focused form. On wide
 *  screens a short reminder of what InternPilot promises sits beside the form. */
export function AuthShell({ title, sub, children, wide }: { title: string; sub?: ReactNode; children: ReactNode; wide?: boolean }) {
  const me = useMe();
  const signedIn = !!me.data;
  return (
    <div className="relative flex min-h-full flex-col overflow-x-clip">
      <PublicHeader minimal={signedIn} />
      <div className={cx("relative z-10 mx-auto grid w-full flex-1 items-center gap-12 px-4 py-10 sm:px-8 md:py-14",
        wide ? "max-w-[620px]" : "max-w-[1120px] lg:grid-cols-[minmax(0,1fr)_440px] lg:gap-16")}>
        {!wide && (
          <aside aria-label="About InternPilot" className="hidden animate-page lg:block">
            <p className="text-[13px] font-medium text-copper-ink">Invitation-only beta</p>
            <p className="mt-3 font-display text-[46px] font-bold leading-[1] tracking-[-0.035em] text-ink">
              Find the internships that fit. <span className="text-champagne">Apply without the busywork.</span>
            </p>
            <ul className="mt-8 space-y-4 text-[14.5px] leading-relaxed text-ink-2">
              {SHELL_POINTS.map(([t, d]) => (
                <li key={t} className="relative pl-6">
                  <span aria-hidden className="absolute left-0.5 top-[8px] size-[7px] rotate-45 border-[1.5px] border-copper" />
                  <span className="text-ink">{t}.</span> {d}
                </li>
              ))}
            </ul>
            <Link to="/" className="mt-8 inline-flex text-[13.5px] text-champagne hover:text-ink">How InternPilot works →</Link>
          </aside>
        )}
        <main className={cx("glass-strong relative w-full animate-rise justify-self-center rounded-[14px] px-6 py-7 sm:px-8 sm:py-8", wide ? "max-w-[560px]" : "max-w-[440px]")}>
          <div className="relative">
            <BetaBadge />
            <h1 className="mt-4 font-display text-[34px] leading-[1.05] tracking-[-0.015em] text-ink">{title}</h1>
            {sub && <p className="mt-2 text-[14px] leading-relaxed text-ink-2">{sub}</p>}
            <div className="mt-6">{children}</div>
          </div>
        </main>
      </div>
      <footer className="relative z-10 flex flex-wrap justify-center gap-x-5 gap-y-2 px-4 pb-8 text-[12.5px] text-ink-3">
        <Link to="/" className="hover:text-ink-2">Home</Link>
        <Link to="/terms" className="hover:text-ink-2">Beta terms</Link>
        <Link to="/privacy" className="hover:text-ink-2">Privacy</Link>
        {!signedIn && <Link to="/waitlist" className="hover:text-ink-2">Request access</Link>}
      </footer>
    </div>
  );
}

const SHELL_POINTS: Array<[string, string]> = [
  ["Nothing goes out without you", "Applications and messages leave only with your go-ahead."],
  ["No invented answers", "Questions your profile doesn't cover come to you."],
  ["Your workspace is yours alone", "A separate agent and storage for every person."],
];

export function Field({ label, hint, children }: { label: string; hint?: ReactNode; children: ReactNode }) {
  return (
    <label className="block">
      <span className="mb-1.5 block text-[12.5px] font-medium text-ink-2">{label}</span>
      {children}
      {hint && <span className="mt-1.5 block text-[12px] leading-snug text-ink-3">{hint}</span>}
    </label>
  );
}

export function TextInput(props: React.InputHTMLAttributes<HTMLInputElement>) {
  return (
    <input {...props}
      className={cx("h-11 w-full rounded-[12px] border border-white/[0.07] bg-white/[0.05] px-3.5 text-[14.5px] text-ink transition-colors placeholder:text-ink-3 hover:bg-white/[0.07] focus:border-champagne/60 focus:bg-white/[0.07] focus:outline-none disabled:opacity-60", props.className)} />
  );
}

export function Submit({ busy, children, variant = "primary" }: { busy: boolean; children: ReactNode; variant?: "primary" | "danger" }) {
  return (
    <button type="submit" disabled={busy}
      className={cx("flex h-11 w-full items-center justify-center rounded-[8px] text-[14.5px] font-medium transition-[transform,opacity] active:scale-[0.985] disabled:opacity-60",
        variant === "primary" ? "btn-primary" : "border border-bad/50 bg-bad/10 text-bad-ink hover:bg-bad/20")}>
      {busy ? <span className="flex items-center gap-2" role="status"><Takeoff /> One moment…</span> : children}
    </button>
  );
}

export function Notice({ tone = "bad", children }: { tone?: "bad" | "good" | "info"; children: ReactNode }) {
  const t = { bad: "border-bad/40 bg-bad/10 text-bad-ink", good: "border-good/40 bg-good/10 text-good-ink", info: "border-info/40 bg-info/10 text-info-ink" }[tone];
  return <div role={tone === "bad" ? "alert" : "status"} className={cx("rounded-[12px] border px-3.5 py-2.5 text-[13px] leading-snug", t)}>{children}</div>;
}

function useSubmit<T>(fn: (form: HTMLFormElement) => Promise<T>, onDone: (r: T) => void) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<GwError | null>(null);
  const submit = async (e: FormEvent<HTMLFormElement>) => {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      onDone(await fn(e.currentTarget));
    } catch (err) {
      setError(err instanceof GwError ? err : new GwError(0, "Can't reach InternPilot. Check your connection."));
    } finally {
      setBusy(false);
    }
  };
  return { busy, error, submit, setError };
}

function safeNext(raw: string | null): string {
  return raw && raw.startsWith("/") && !raw.startsWith("//") && !raw.startsWith("/login") ? raw : "/";
}

// ------------------------------------------------------------------ sign in
function GoogleConfirm({ step }: { step: string }) {
  const owner = step === "device" || step === "connect";
  const linking = step !== "verify" && step !== "device";
  const s = useSubmit(form => gw("/gw/signin/google/confirm", {step, ...Object.fromEntries(new FormData(form))}),
    () => window.location.replace("/"));
  return <AuthShell title={linking ? "Link Google to InternPilot" : "Verify your sign-in"}
    sub={owner ? "Confirm your InternPilot password to use Google on this device. Never enter your Google password here."
      : linking ? "Enter your InternPilot password once to connect this Google account. Never enter your Google password here."
      : "Your Google account is verified. Complete your usual security check."}>
    <form onSubmit={s.submit} className="space-y-4">
      {s.error ? <Notice>{s.error.message}</Notice> : <>
        {(linking || owner) && <Field label="InternPilot password">
          <TextInput type="password" autoComplete="current-password" required autoFocus name="password" />
        </Field>}
        {owner && <label className="flex items-center gap-2 text-sm">
          <input type="checkbox" name="remember" /> Use Google alone on this browser for 30 days
        </label>}
        {!owner && step !== "link" && <Field label="Authenticator or recovery code">
          <TextInput autoComplete="one-time-code" required autoFocus={!linking} name="code" />
        </Field>}
        <Submit busy={s.busy}>{linking ? "Link and sign in" : "Sign in"}</Submit>
      </>}
      <a className="block text-center text-sm underline" href="/login">Back to sign in</a>
    </form>
  </AuthShell>;
}

export function Login() {
  const [params] = useSearchParams();
  const refresh = useRefreshMe();
  const nav = useNavigate();
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [code, setCode] = useState("");
  const [google, setGoogle] = useState(false);
  const [showEmail, setShowEmail] = useState(false);
  const [needCode, setNeedCode] = useState(false);
  const s = useSubmit(() => gw("/gw/login", { email, password, code }), async () => {
    await refresh();
    nav(safeNext(params.get("next")), { replace: true });
  });
  useEffect(() => { if (s.error?.code === "mfa_required") setNeedCode(true); }, [s.error]);
  const step = params.get("google");
  if (step && ["link", "link-mfa", "verify", "connect", "device"].includes(step)) return <GoogleConfirm step={step} />;
  return (
    <AuthShell title="Welcome back" sub="Sign in to your InternPilot beta account.">
      {params.get("identity") === "failed" && <Notice>Sign-in didn’t finish. Choose the Google account that matches your active beta email, or sign in another way.</Notice>}
      <p className="mb-4 text-[13px] leading-relaxed text-ink-2">
        We use cookies to sign you in and protect your account.{" "}
        <Link to="/privacy" className="text-champagne underline underline-offset-2">Privacy and cookies</Link>
      </p>
      <SignInMethods onGoogle={setGoogle} />
      {google && <button className="mb-3 w-full text-sm underline" aria-expanded={showEmail || !!email}
        onClick={() => setShowEmail(true)}>Use email and password instead</button>}
      <form hidden={google && !showEmail && !email} onSubmit={s.submit} className="space-y-4" noValidate>
        {s.error && s.error.code !== "mfa_required" && <Notice>{s.error.message}</Notice>}
        <Field label="Email"><TextInput type="email" autoComplete="username" required value={email} onChange={(e) => setEmail(e.target.value)} /></Field>
        <Field label="Password"><TextInput type="password" autoComplete="current-password" required value={password} onChange={(e) => setPassword(e.target.value)} /></Field>
        {needCode && (
          <Field label="Authenticator code" hint="The 6-digit code from your authenticator app, or one of your recovery codes.">
            <TextInput autoCapitalize="characters" autoComplete="one-time-code" value={code} onChange={(e) => setCode(e.target.value)} autoFocus />
          </Field>
        )}
        <Submit busy={s.busy}>Sign in</Submit>
      </form>
      <div className="mt-5 flex flex-wrap items-center justify-between gap-2 text-[13px]">
        <Link to="/forgot" className="text-ink-2 hover:text-ink">Forgot password?</Link>
        <Link to="/join" className="text-champagne hover:text-ink">Have an invitation? Create account</Link>
      </div>
    </AuthShell>
  );
}

// ------------------------------------------------------------------ create an account with an invitation
export function Join({ config }: { config: GwConfig }) {
  const [params] = useSearchParams();
  const refresh = useRefreshMe();
  const nav = useNavigate();
  const [invite, setInvite] = useState(params.get("invite") ?? "");
  const [checked, setChecked] = useState<{ email: string | null } | null>(null);
  const [checkErr, setCheckErr] = useState<string | null>(null);
  const [checking, setChecking] = useState(false);
  const [name, setName] = useState("");
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [confirm, setConfirm] = useState("");
  const [terms, setTerms] = useState(false);

  const check = async (value: string) => {
    setChecking(true);
    setCheckErr(null);
    try {
      const r = await gw<{ valid: boolean; email: string | null }>("/gw/invite/check", { invite: value });
      setChecked({ email: r.email });
      if (r.email) setEmail(r.email);
    } catch (e) {
      setCheckErr(e instanceof GwError ? e.message : "Can't check the invitation right now.");
    } finally {
      setChecking(false);
    }
  };
  useEffect(() => {
    const fromLink = params.get("invite");
    if (config.registration_enabled && fromLink) void check(fromLink);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const s = useSubmit(async () => {
    if (password !== confirm) throw new GwError(400, "The two passwords don't match.");
    return gw("/gw/register", { invite, email, password, name, accept_terms: terms });
  }, async () => {
    await refresh();
    nav("/", { replace: true });
  });

  if (!config.registration_enabled) {
    return (
      <AuthShell title="New accounts are paused" sub="Please try again later. If your invitation expires, ask the person who invited you for a new one.">
        <div className="flex flex-wrap gap-4 text-[13.5px] text-champagne">
          <Link to="/login">Sign in to an existing account</Link>
          {config.waitlist_enabled && !params.get("invite") && <Link to="/waitlist">Request access</Link>}
        </div>
      </AuthShell>
    );
  }
  if (!checked) {
    return (
      <AuthShell title="Join the beta" sub="InternPilot is invitation-only for now. Enter the code from your invitation, or open the link from your email.">
        <form onSubmit={(e) => { e.preventDefault(); void check(invite); }} className="space-y-4">
          {checkErr && <Notice>{checkErr}</Notice>}
          <Field label="Invitation code"><TextInput value={invite} onChange={(e) => setInvite(e.target.value)} placeholder="XXXX-XXXX-XXXX" autoCapitalize="characters" autoFocus /></Field>
          <Submit busy={checking}>Continue</Submit>
        </form>
        <p className="mt-5 text-[13px] text-ink-3">No invitation? <Link to="/waitlist" className="text-champagne hover:text-ink">Request access</Link> · <Link to="/login" className="text-ink-2 hover:text-ink">Sign in</Link></p>
      </AuthShell>
    );
  }
  return (
    <AuthShell title="Create your account" sub="Your invitation is valid. Your profile, resume and applications stay private to your account.">
      <form onSubmit={s.submit} className="space-y-4" noValidate>
        {s.error && <Notice>{s.error.message}</Notice>}
        <Field label="Your name"><TextInput autoComplete="name" value={name} onChange={(e) => setName(e.target.value)} autoFocus /></Field>
        <Field label="Email" hint={checked.email ? "This invitation is for this address." : undefined}>
          <TextInput type="email" autoComplete="email" value={email} disabled={!!checked.email} onChange={(e) => setEmail(e.target.value)} />
        </Field>
        <Field label="Password" hint="At least 12 characters. A short sentence works well.">
          <TextInput type="password" autoComplete="new-password" value={password} onChange={(e) => setPassword(e.target.value)} />
        </Field>
        <Field label="Confirm password"><TextInput type="password" autoComplete="new-password" value={confirm} onChange={(e) => setConfirm(e.target.value)} /></Field>
        <label className="flex items-start gap-2.5 text-[13px] leading-snug text-ink-2">
          <input type="checkbox" className="mt-0.5" checked={terms} onChange={(e) => setTerms(e.target.checked)} />
          <span>I've read the <Link to="/terms" target="_blank" className="text-champagne hover:text-ink">beta terms</Link> and the <Link to="/privacy" target="_blank" className="text-champagne hover:text-ink">privacy notice</Link>, and I understand this is an early beta without guarantees.</span>
        </label>
        <Submit busy={s.busy}>Create account</Submit>
      </form>
    </AuthShell>
  );
}

// ------------------------------------------------------------------ recovery
export function Forgot({ config }: { config: GwConfig }) {
  const [email, setEmail] = useState("");
  const [done, setDone] = useState<string | null>(null);
  const s = useSubmit(() => gw<{ message: string }>("/gw/forgot", { email }), (r) => setDone(r.message));
  return (
    <AuthShell title="Reset your password" sub="Enter your account's email. If it has an account, we'll send a link to choose a new password.">
      {done ? (
        <div className="space-y-4">
          <Notice tone="good">{done}</Notice>
          {!config.email_configured && <p className="text-[13px] leading-relaxed text-ink-3">Email isn't set up for this beta yet. If nothing arrives, ask the beta administrator for a reset link.</p>}
          <Link to="/login" className="text-[13.5px] text-champagne hover:text-ink">Back to sign in</Link>
        </div>
      ) : (
        <form onSubmit={s.submit} className="space-y-4">
          {s.error && <Notice>{s.error.message}</Notice>}
          <Field label="Email"><TextInput type="email" autoComplete="email" value={email} onChange={(e) => setEmail(e.target.value)} autoFocus /></Field>
          <Submit busy={s.busy}>Send reset link</Submit>
          <Link to="/login" className="block text-center text-[13px] text-ink-2 hover:text-ink">Back to sign in</Link>
        </form>
      )}
    </AuthShell>
  );
}

export function Reset() {
  const [params] = useSearchParams();
  const token = params.get("token") ?? "";
  const [password, setPassword] = useState("");
  const [confirm, setConfirm] = useState("");
  const [done, setDone] = useState(false);
  const s = useSubmit(async () => {
    if (password !== confirm) throw new GwError(400, "The two passwords don't match.");
    return gw("/gw/reset", { token, password });
  }, () => setDone(true));
  return (
    <AuthShell title="Choose a new password" sub={done ? undefined : "Every device signed in to your account will be signed out."}>
      {done ? (
        <div className="space-y-4 text-center">
          <div className="flex justify-center"><SuccessCheck size={40} /></div>
          <p className="text-[14px] text-ink-2">Your password is changed.</p>
          <Link to="/login" className="inline-block text-[13.5px] text-champagne hover:text-ink">Sign in</Link>
        </div>
      ) : !token ? (
        <Notice>This reset link is incomplete. Open the link from your email again, or ask for a new one.</Notice>
      ) : (
        <form onSubmit={s.submit} className="space-y-4">
          {s.error && <Notice>{s.error.message}</Notice>}
          <Field label="New password" hint="At least 12 characters."><TextInput type="password" autoComplete="new-password" value={password} onChange={(e) => setPassword(e.target.value)} autoFocus /></Field>
          <Field label="Confirm new password"><TextInput type="password" autoComplete="new-password" value={confirm} onChange={(e) => setConfirm(e.target.value)} /></Field>
          <Submit busy={s.busy}>Change password</Submit>
        </form>
      )}
    </AuthShell>
  );
}

export function VerifyEmail() {
  const [params] = useSearchParams();
  const refresh = useRefreshMe();
  const [state, setState] = useState<"working" | "done" | string>("working");
  useEffect(() => {
    const token = params.get("token");
    if (!token) { setState("This confirmation link is incomplete."); return; }
    gw("/gw/verify", { token }).then(async () => { await refresh(); setState("done"); })
      .catch((e) => setState(e instanceof GwError ? e.message : "Something went wrong."));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);
  return (
    <AuthShell title={state === "done" ? "Email confirmed" : "Confirming your email"}>
      {state === "working" ? <p className="text-[14px] text-ink-2">One moment…</p>
        : state === "done" ? (
          <div className="space-y-4">
            <div className="flex"><SuccessCheck size={36} /></div>
            <Link to="/" className="text-[13.5px] text-champagne hover:text-ink">Continue to InternPilot</Link>
          </div>
        ) : <Notice>{state}</Notice>}
    </AuthShell>
  );
}

// ------------------------------------------------------------------ waitlist (grants nothing)
const FALLBACK_FIELDS = ["Aerospace", "Biomedical", "Chemical", "Civil", "Computer / Software", "Electrical", "Environmental",
  "Industrial", "Manufacturing", "Materials", "Mechanical", "Nuclear", "Other engineering"];

export function Waitlist({ config }: { config: GwConfig }) {
  const [form, setForm] = useState({ email: "", name: "", school: "", field: "", note: "", website: "" });
  const [done, setDone] = useState<string | null>(null);
  const s = useSubmit(() => gw<{ message: string }>("/gw/waitlist", form), (r) => setDone(r.message));
  const set = (k: keyof typeof form) => (e: React.ChangeEvent<HTMLInputElement | HTMLTextAreaElement | HTMLSelectElement>) => setForm({ ...form, [k]: e.target.value });
  const fields = config.waitlist_fields?.length ? config.waitlist_fields : FALLBACK_FIELDS;
  return (
    <AuthShell title="Request access" sub={config.waitlist_enabled
      ? "The beta is invitation-only. If your request is approved, you’ll receive an invitation by email."
      : "We’re not taking new requests right now."}>
      {!config.waitlist_enabled ? (
        <div className="space-y-4">
          {config.registration_enabled && <Link to="/join" className="block text-[13.5px] text-champagne hover:text-ink">Accept an invitation</Link>}
          <Link to="/login" className="block text-[13.5px] text-champagne hover:text-ink">Sign in to an existing account</Link>
        </div>
      ) : done ? (
          <div className="space-y-4">
            <div className="flex items-center gap-3"><SuccessCheck size={32} /><Notice tone="good">{done}</Notice></div>
            <p className="text-[13px] leading-relaxed text-ink-3">Requesting access doesn’t create an account or guarantee a place in the beta.</p>
            <Link to="/" className="text-[13.5px] text-champagne hover:text-ink">Back to the homepage</Link>
          </div>
        ) : (
          <form onSubmit={s.submit} className="space-y-4">
            {s.error && <Notice>{s.error.message}</Notice>}
            <Field label="Email"><TextInput type="email" name="email" autoComplete="email" required value={form.email} onChange={set("email")} autoFocus /></Field>
            <Field label="Name"><TextInput name="name" autoComplete="name" value={form.name} onChange={set("name")} /></Field>
            <div className="grid gap-4 sm:grid-cols-2">
              <Field label="School (optional)"><TextInput name="school" autoComplete="organization" value={form.school} onChange={set("school")} /></Field>
              <Field label="Field (optional)">
                <select name="field" value={form.field} onChange={set("field")}
                  className="h-11 w-full rounded-[12px] border border-white/[0.07] bg-white/[0.05] px-3.5 text-[14.5px] text-ink transition-colors hover:bg-white/[0.07] focus:border-champagne/60 focus:outline-none">
                  <option value="">Choose one</option>
                  {fields.map((f) => <option key={f} value={f}>{f}</option>)}
                </select>
              </Field>
            </div>
            <Field label="What are you looking for? (optional)" hint="For example: a summer 2027 internship in test or manufacturing.">
              <textarea name="note" value={form.note} onChange={set("note")} rows={3} maxLength={600}
                className="w-full rounded-[12px] border border-white/[0.07] bg-white/[0.05] px-3.5 py-2.5 text-[14px] text-ink placeholder:text-ink-3 focus:border-champagne/60 focus:outline-none" />
            </Field>
            {/* Left empty by people (it's hidden from sight and from screen readers); form-filling bots fill it. */}
            <div aria-hidden className="absolute -left-[9999px] h-px w-px overflow-hidden">
              <label>Website<input type="text" name="website" tabIndex={-1} autoComplete="off" value={form.website} onChange={set("website")} /></label>
            </div>
            <Submit busy={s.busy}>Request access</Submit>
            <p className="text-center text-[13px] text-ink-3">
              {config.registration_enabled && <>Invited already? <Link to="/join" className="text-champagne hover:text-ink">Create your account</Link> · </>}<Link to="/login" className="text-ink-2 hover:text-ink">Sign in</Link>
            </p>
          </form>
        )}
    </AuthShell>
  );
}

// ------------------------------------------------------------------ first administrator
export function Setup() {
  const [params] = useSearchParams();
  const refresh = useRefreshMe();
  const nav = useNavigate();
  const [f, setF] = useState({ name: "", email: "", password: "", confirm: "" });
  const s = useSubmit(async () => {
    if (f.password !== f.confirm) throw new GwError(400, "The two passwords don't match.");
    return gw("/gw/setup", { token: params.get("token") ?? "", email: f.email, password: f.password, name: f.name });
  }, async () => { await refresh(); nav("/", { replace: true }); });
  const set = (k: keyof typeof f) => (e: React.ChangeEvent<HTMLInputElement>) => setF({ ...f, [k]: e.target.value });
  return (
    <AuthShell title="Set up InternPilot" sub="Create the administrator account. Your existing profile, internships and applications become this account's. Next you'll add an authenticator app.">
      <form onSubmit={s.submit} className="space-y-4">
        {s.error && <Notice>{s.error.message}</Notice>}
        <Field label="Your name"><TextInput autoComplete="name" value={f.name} onChange={set("name")} autoFocus /></Field>
        <Field label="Email"><TextInput type="email" autoComplete="username" value={f.email} onChange={set("email")} /></Field>
        <Field label="Password" hint="At least 12 characters."><TextInput type="password" autoComplete="new-password" value={f.password} onChange={set("password")} /></Field>
        <Field label="Confirm password"><TextInput type="password" autoComplete="new-password" value={f.confirm} onChange={set("confirm")} /></Field>
        <Submit busy={s.busy}>Create administrator</Submit>
      </form>
    </AuthShell>
  );
}
