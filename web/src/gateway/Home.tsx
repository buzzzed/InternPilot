// The public homepage of the invitation-only beta: what InternPilot does, for whom, what stays in the person's
// hands, and the three ways in (request access, accept an invitation, sign in). The product preview is drawn
// with the app's own components and sample data (fictional employers), so nothing here calls /api.
import type { ReactNode } from "react";
import { Link } from "react-router-dom";
import { Score, Status } from "../components/kit";
import { Badge, cx } from "../components/ui";
import { BetaBadge } from "./AuthPages";
import { Arrow, Backdrop, LinkButton, PublicFooter, PublicHeader, Reveal } from "./PublicChrome";

export default function Home({ signedIn = false }: { signedIn?: boolean }) {
  return (
    <div className="relative flex min-h-full flex-col overflow-x-clip">
      <Backdrop />
      <a href="#main" className="sr-only z-50 rounded-full bg-raised px-4 py-2 text-[13px] text-ink focus:not-sr-only focus:fixed focus:left-4 focus:top-4">Skip to content</a>
      <PublicHeader signedIn={signedIn} anchors />
      <main id="main" className="relative z-10">
        <Hero signedIn={signedIn} />
        <HowItWorks />
        <Capabilities />
        <Disciplines />
        <Trust />
        <Closing signedIn={signedIn} />
      </main>
      <PublicFooter signedIn={signedIn} />
    </div>
  );
}

// ------------------------------------------------------------------ shared bits
function Section({ id, eyebrow, title, intro, children, className }: {
  id?: string; eyebrow: string; title: ReactNode; intro?: ReactNode; children: ReactNode; className?: string;
}) {
  return (
    <section id={id} aria-labelledby={id ? `${id}-title` : undefined} className={cx("scroll-mt-24 px-5 py-20 sm:px-8 md:py-28", className)}>
      <div className="mx-auto max-w-[1240px]">
        <Reveal className="max-w-[720px]">
          <p className="text-[13px] font-medium tracking-[0.01em] text-copper-ink">{eyebrow}</p>
          <h2 id={id ? `${id}-title` : undefined} className="mt-3 font-display text-[38px] leading-[1.04] tracking-[-0.018em] text-ink sm:text-[48px] md:text-[56px]">{title}</h2>
          {intro && <p className="mt-4 max-w-[620px] text-[16px] leading-relaxed text-ink-2 md:text-[17px]">{intro}</p>}
        </Reveal>
        <div className="mt-12 md:mt-14">{children}</div>
      </div>
    </section>
  );
}

// Sample employers for the preview. They are invented, so the page never implies a real company uses or endorses
// InternPilot. Each gets a small abstract mark in the spirit of the real logo tiles in the app.
const CO = {
  northfield: { name: "Northfield Aerospace", bg: "#1d2a35", mark: <path d="M6 20 16 6l10 14h-5l-5-7-5 7Z" fill="#9cc6e6" /> },
  halden: { name: "Halden Medical", bg: "#f1ece4", mark: <><circle cx="16" cy="13" r="6" fill="none" stroke="#c0574b" strokeWidth="3" /><path d="M16 19v7" stroke="#c0574b" strokeWidth="3" strokeLinecap="round" /></> },
  corvane: { name: "Corvane Energy", bg: "#20301f", mark: <path d="M17 5 9 18h6l-1 9 8-13h-6Z" fill="#c7dd8f" /> },
  brightwater: { name: "Brightwater Civil", bg: "#e7eef0", mark: <><path d="M5 21h22" stroke="#2f5d73" strokeWidth="3" strokeLinecap="round" /><path d="M7 21c3-9 15-9 18 0" fill="none" stroke="#2f5d73" strokeWidth="3" /></> },
  tessaline: { name: "Tessaline Robotics", bg: "#2b2230", mark: <><rect x="8" y="8" width="7" height="7" rx="1.5" fill="#e9c896" /><rect x="17" y="8" width="7" height="7" rx="1.5" fill="#e9c896" opacity=".55" /><rect x="8" y="17" width="7" height="7" rx="1.5" fill="#e9c896" opacity=".55" /><rect x="17" y="17" width="7" height="7" rx="1.5" fill="#e9c896" /></> },
} as const;
type Co = keyof typeof CO;

function CoTile({ co, size = 36 }: { co: Co; size?: number }) {
  const c = CO[co];
  return (
    <span aria-hidden className="relative inline-flex shrink-0 items-center justify-center overflow-hidden shadow-[inset_0_0_0_1px_rgba(255,255,255,0.08)]"
      style={{ width: size, height: size, borderRadius: Math.round(size * 0.24), background: c.bg }}>
      <svg viewBox="0 0 32 32" width={size * 0.72} height={size * 0.72}>{c.mark}</svg>
    </span>
  );
}

// ------------------------------------------------------------------ hero
function Hero({ signedIn }: { signedIn: boolean }) {
  return (
    <section aria-labelledby="hero-title" className="relative px-5 pb-16 pt-10 sm:px-8 md:pb-24 md:pt-16 lg:pt-20">
      <div className="mx-auto grid max-w-[1240px] grid-cols-[minmax(0,1fr)] items-center gap-14 xl:grid-cols-[minmax(0,0.95fr)_minmax(0,1.1fr)] xl:gap-14">
        <div className="mx-auto max-w-[760px] animate-page text-center xl:mx-0 xl:max-w-[600px] xl:text-left">
          <div className="flex flex-wrap items-center justify-center gap-2.5 xl:justify-start">
            <BetaBadge />
            <span className="text-[13px] text-ink-3">For engineering students, every discipline</span>
          </div>
          <h1 id="hero-title" className="mt-6 font-display text-[46px] leading-[0.98] tracking-[-0.022em] text-ink sm:text-[64px] lg:text-[72px] xl:text-[74px] 2xl:text-[80px]">
            Find the internships that fit.{" "}
            <span className="text-gradient italic">Apply without the busywork.</span>
          </h1>
          <p className="mx-auto mt-6 max-w-[560px] text-[16.5px] leading-relaxed text-ink-2 md:text-[18px] xl:mx-0">
            InternPilot checks hundreds of engineering employers' own job boards, tells you why each posting does or
            doesn't fit, and prepares applications from facts you've confirmed. Nothing is submitted or sent until you
            say so.
          </p>
          <div className="mt-8 flex flex-wrap items-center justify-center gap-3 xl:justify-start">
            {signedIn ? (
              <LinkButton to="/" size="lg">Go to your InternPilot <Arrow /></LinkButton>
            ) : (
              <>
                <LinkButton to="/waitlist" size="lg">Request access <Arrow /></LinkButton>
                <LinkButton to="/join" variant="glass" size="lg">I have an invitation</LinkButton>
              </>
            )}
          </div>
          {!signedIn && (
            <p className="mt-5 text-[13.5px] text-ink-3">
              Already in the beta? <Link to="/login" className="text-champagne underline decoration-champagne/30 underline-offset-4 hover:text-ink hover:decoration-ink/40">Sign in</Link>
            </p>
          )}
        </div>
        <ProductPreview />
      </div>
    </section>
  );
}

const ROWS: Array<{ co: Co; title: string; where: string; field: string; score: number; status: string; fresh?: boolean }> = [
  { co: "northfield", title: "Propulsion Test Engineering Intern", where: "Huntsville, AL · Summer 2027", field: "Aerospace", score: 91, status: "queued_review", fresh: true },
  { co: "halden", title: "Medical Device R&D Co-op", where: "Minneapolis, MN · Spring 2027", field: "Biomedical", score: 86, status: "dry_run_ok" },
  { co: "corvane", title: "Grid Integration Intern", where: "Denver, CO · Summer 2027", field: "Electrical", score: 78, status: "needs_input" },
  { co: "brightwater", title: "Structural Engineering Intern", where: "Seattle, WA · Summer 2027", field: "Civil", score: 72, status: "new" },
  { co: "tessaline", title: "Manufacturing Engineering Co-op", where: "Pittsburgh, PA · Fall 2027", field: "Manufacturing", score: 64, status: "skipped" },
];

const NAV = ["Explore", "Companies", "Needs Attention", "Applications", "Outreach"];

function ProductPreview() {
  return (
    <figure className="relative mx-auto w-full max-w-[760px] animate-page [animation-delay:120ms] md:pb-36 xl:max-w-none" aria-label="A preview of InternPilot's Explore page with sample data">
      <div aria-hidden className="pointer-events-none absolute -inset-10 -z-0 rounded-full bg-[radial-gradient(50%_50%_at_60%_40%,rgb(208_133_90/0.22),rgb(111_169_162/0.08)_55%,transparent_75%)] blur-2xl" />
      <div className="glass-strong relative overflow-hidden rounded-[24px]" aria-hidden>
        {/* the app's own header: wordmark plus the glass navigation capsule */}
        <div className="flex items-center gap-3 border-b border-white/[0.06] px-4 py-3">
          <svg width="16" height="16" viewBox="0 0 32 32"><path d="M28 4 4 15.6l11.2 3Z" fill="#e9b789" /><path d="M28 4 17.2 20.4 14.6 28Z" fill="#8fb3a6" /></svg>
          <div className="flex min-w-0 items-center gap-0.5 rounded-full bg-white/[0.04] p-[3px] shadow-[inset_0_0_0_1px_rgb(255_236_214/0.06)]">
            {NAV.map((n, i) => (
              <span key={n} className={cx("whitespace-nowrap rounded-full px-2.5 py-1 text-[11px]",
                i === 0 ? "bg-white/[0.11] text-ink shadow-[inset_0_1px_0_rgb(255_247_236/0.1)]" : "text-ink-3",
                i >= 3 && "hidden sm:inline", i === 2 && "hidden min-[420px]:inline")}>
                {n}{i === 2 && <span className="num ml-1 rounded-full bg-warn/15 px-1 text-[10px] text-warn-ink">1</span>}
              </span>
            ))}
          </div>
          <span className="ml-auto hidden size-6 shrink-0 items-center justify-center rounded-full bg-copper/25 text-[10px] font-medium text-copper-ink sm:flex">AK</span>
        </div>
        <div className="px-4 pb-4 pt-5 sm:px-6">
          <div className="flex flex-wrap items-end justify-between gap-2">
            <div>
              <div className="font-display text-[30px] leading-none text-ink sm:text-[34px]">Explore</div>
              <div className="mt-1.5 text-[12px] text-ink-3">38 internships fit your profile · 6 new since yesterday</div>
            </div>
            <div className="flex items-center gap-0.5 rounded-full bg-white/[0.05] p-[3px] text-[11px] shadow-[inset_0_0_0_1px_rgb(255_236_214/0.06)]">
              <span className="rounded-full bg-white/[0.11] px-2.5 py-1 text-ink">Best match</span>
              <span className="px-2.5 py-1 text-ink-2">Newest</span>
            </div>
          </div>
          <ul className="mt-4 divide-y divide-white/[0.05] rounded-[16px] bg-white/[0.025] shadow-[inset_0_0_0_1px_rgb(255_236_214/0.05)]">
            {ROWS.map((r, i) => (
              <li key={r.title} className={cx("flex items-center gap-3 px-3 py-3 sm:px-4", i === 0 && "bg-white/[0.035]")}>
                <CoTile co={r.co} />
                <div className="min-w-0 flex-1">
                  <div className="flex items-center gap-1.5">
                    <span className="truncate text-[13px] font-medium text-ink">{r.title}</span>
                    {r.fresh && <span className="hidden shrink-0 rounded-full bg-sage/15 px-1.5 text-[10px] leading-[16px] text-sage sm:inline">New</span>}
                  </div>
                  <div className="truncate text-[11.5px] text-ink-3">{CO[r.co].name} · {r.where}</div>
                </div>
                <span className="hidden md:inline"><Badge>{r.field}</Badge></span>
                <span className="shrink-0"><Score v={r.score} /></span>
                <span className="hidden w-[132px] shrink-0 sm:block"><Status s={r.status} className="text-[12px]" /></span>
              </li>
            ))}
          </ul>
        </div>
      </div>

      {/* Why this score: the breakdown the app shows for every posting */}
      <div aria-hidden className="glass-strong relative mx-auto mt-4 w-[min(100%,330px)] rounded-[20px] p-4 md:absolute md:bottom-0 md:right-[-12px] md:mt-0 xl:-right-8 motion-safe:animate-[float_9s_ease-in-out_infinite]">
        <div className="flex items-center gap-2.5">
          <CoTile co="northfield" size={28} />
          <div className="min-w-0">
            <div className="text-[12px] text-ink-3">Why it's a fit</div>
            <div className="truncate text-[13px] font-medium text-ink">Propulsion Test Engineering Intern</div>
          </div>
          <span className="num ml-auto font-display text-[30px] leading-none text-good-ink">91</span>
        </div>
        <div className="mt-3.5 space-y-1.5">
          {([["Skills", 27, 30], ["Experience", 21, 25], ["Education", 20, 20], ["Interests", 14, 15], ["Location", 9, 10]] as const).map(([k, p, m]) => (
            <div key={k} className="grid grid-cols-[74px_1fr_38px] items-center gap-2 text-[11px]">
              <span className="text-ink-2">{k}</span>
              <span className="h-1 overflow-hidden rounded-full bg-white/[0.07]">
                <span className="block h-full rounded-full bg-[linear-gradient(90deg,#d0855a,#e9c896_60%,#a6ba9e)]" style={{ width: `${(100 * p) / m}%` }} />
              </span>
              <span className="num text-right text-ink-3">{p} / {m}</span>
            </div>
          ))}
        </div>
        <div className="mt-3 flex flex-wrap gap-1">
          <Badge tone="good">SolidWorks</Badge><Badge tone="good">Test stands</Badge><Badge tone="good">LabVIEW</Badge><Badge tone="warn">GD&amp;T</Badge>
        </div>
      </div>

      {/* A question only the person can answer goes to them, never to a guess */}
      <div aria-hidden className="glass-strong relative mx-auto mt-3 w-[min(100%,290px)] rounded-[18px] p-3.5 md:absolute md:bottom-8 md:left-[-12px] md:mt-0 xl:-left-10 motion-safe:animate-[float_11s_ease-in-out_-4s_infinite]">
        <div className="flex items-center gap-2 text-[11.5px] text-warn-ink">
          <span className="size-1.5 rounded-full bg-warn shadow-[0_0_8px_rgb(225_178_94/0.6)]" />Needs you · Corvane Energy
        </div>
        <div className="mt-1.5 text-[13px] leading-snug text-ink">"Are you available to start in May 2027?"</div>
        <div className="mt-1 text-[11.5px] leading-snug text-ink-3">Not in your profile yet, so InternPilot asks instead of guessing.</div>
        <div className="mt-2.5 flex gap-1.5">
          <span className="btn-primary rounded-full px-3 py-1 text-[11.5px] font-medium">Answer</span>
          <span className="rounded-full bg-white/[0.08] px-3 py-1 text-[11.5px] text-ink-2">Save to profile</span>
        </div>
      </div>
      <figcaption className="mt-5 text-center text-[11.5px] text-ink-3 md:absolute md:inset-x-0 md:-bottom-9 md:mt-0">Preview with sample data. Employers shown are fictional.</figcaption>
    </figure>
  );
}

// ------------------------------------------------------------------ how it works
const STEPS = [
  { n: "01", t: "Tell it who you are", d: "Upload your résumé, then confirm your skills, coursework, projects, work authorization and the kinds of roles you want. InternPilot only uses facts you've confirmed." },
  { n: "02", t: "Let it look", d: "It checks employers' own career sites on a schedule, keeps the internships and co-ops, drops what's closed, and scores each one against your profile." },
  { n: "03", t: "Apply with less typing", d: "Pick a posting and it fills the employer's form from your profile and saved answers. You review first. Anything it doesn't know comes back to you as a question." },
  { n: "04", t: "Keep track, follow up", d: "Applications, replies and interview invitations sit in one place, with recruiter introductions drafted for you to edit and send yourself." },
];

function HowItWorks() {
  return (
    <Section id="how" eyebrow="How it works" title={<>Four steps. <span className="text-ink-2">You approve each one that matters.</span></>}>
      <ol className="relative grid gap-4 md:grid-cols-2 xl:grid-cols-4">
        <div aria-hidden className="pointer-events-none absolute left-0 right-0 top-[38px] hidden h-px bg-[linear-gradient(90deg,transparent,rgb(233_200_150/0.35)_15%,rgb(166_186_158/0.3)_85%,transparent)] xl:block" />
        {STEPS.map((s, i) => (
          <Reveal as="li" key={s.n} delay={i * 90} className="surface relative p-6">
            <div className="flex items-center gap-3">
              <span className="num glass flex size-[42px] items-center justify-center rounded-full font-display text-[18px] text-champagne">{s.n}</span>
            </div>
            <h3 className="mt-5 text-[17px] font-medium tracking-[-0.015em] text-ink">{s.t}</h3>
            <p className="mt-2 text-[14px] leading-relaxed text-ink-2">{s.d}</p>
          </Reveal>
        ))}
      </ol>
    </Section>
  );
}

// ------------------------------------------------------------------ capabilities
function Feature({ title, children, visual, className, delay = 0 }: {
  title: string; children: ReactNode; visual: ReactNode; className?: string; delay?: number;
}) {
  return (
    <Reveal as="article" delay={delay} className={cx("surface relative flex flex-col overflow-hidden p-6 md:p-7", className)}>
      <div aria-hidden className="mb-6">{visual}</div>
      <h3 className="text-[18px] font-medium tracking-[-0.015em] text-ink">{title}</h3>
      <div className="mt-2 text-[14.5px] leading-relaxed text-ink-2">{children}</div>
    </Reveal>
  );
}

function Capabilities() {
  return (
    <Section id="features" eyebrow="What it does" title="The tedious parts of an internship search, handled with care."
      intro="It's built around one rule: InternPilot can do the legwork, but it never speaks for you without your say-so.">
      <div className="grid gap-4 md:grid-cols-6">
        <Feature className="md:col-span-4" title="Discovery straight from the source" visual={<DiscoveryVisual />}>
          A directory of 430 engineering employers, from aerospace primes to medical-device makers and utilities. For 230
          of them, InternPilot reads postings directly from their public job boards and closes a listing only after it has
          actually come down. For the rest, it links you to the official careers page.
        </Feature>
        <Feature className="md:col-span-2" delay={80} title="Scores you can argue with" visual={<ScoreVisual />}>
          Every match shows its parts: skills, experience, education, interests, location. It also shows what matched and
          what's missing. It's a measure of fit, not a prediction of an offer.
        </Feature>
        <Feature className="md:col-span-2" title="One profile, reused everywhere" visual={<ProfileVisual />}>
          Your résumé versions, verified facts and saved answers live in one place. Correct something once and older
          answers built on it are retired.
        </Feature>
        <Feature className="md:col-span-2" delay={80} title="Applications with you in the loop" visual={<FlowVisual />}>
          It fills employer forms and stops for your review. CAPTCHAs, sign-ins and emailed codes are handed to you,
          never worked around. Beta accounts practise by filling forms without submitting until live submission is
          switched on for them.
        </Feature>
        <Feature className="md:col-span-2" delay={160} title="Outreach you send yourself" visual={<OutreachVisual />}>
          For companies you care about, it finds the right recruiting contact from public sources and drafts a short
          introduction. You edit it, then send it from your own account. InternPilot doesn't send it.
        </Feature>
        <Feature className="md:col-span-6 lg:col-span-6" title="Your inbox, sorted by application" visual={<MailVisual />}>
          Connect Gmail read-only and InternPilot matches each message to the application it belongs to: confirmations,
          assessments, interview invitations, rejections. The ones that need you rise to the top. It reads; it never
          replies or deletes.
        </Feature>
      </div>
    </Section>
  );
}

function DiscoveryVisual() {
  const cos: Co[] = ["northfield", "halden", "corvane", "brightwater", "tessaline"];
  return (
    <div className="relative flex flex-wrap items-center gap-x-6 gap-y-4 rounded-[16px] bg-white/[0.025] p-4 shadow-[inset_0_0_0_1px_rgb(255_236_214/0.05)] sm:flex-nowrap">
      <div className="flex -space-x-2">
        {cos.map((c) => <span key={c} className="rounded-[10px] ring-2 ring-canvas"><CoTile co={c} size={34} /></span>)}
        <span className="flex size-[34px] items-center justify-center rounded-[10px] bg-white/[0.07] text-[10.5px] text-ink-2 ring-2 ring-canvas">+425</span>
      </div>
      <div className="min-w-0 flex-1 basis-full space-y-2 sm:basis-0">
        {[["Public job board", "Read directly", "good"], ["Official careers page", "Linked for you", "neutral"]].map(([a, b, t]) => (
          <div key={a} className="flex items-center justify-between gap-3 text-[12.5px]">
            <span className="text-ink-2">{a}</span>
            <span className={cx("inline-flex items-center gap-1.5", t === "good" ? "text-good-ink" : "text-ink-3")}>
              <span className={cx("size-1.5 rounded-full", t === "good" ? "bg-good shadow-[0_0_8px_rgb(77_185_141/0.7)]" : "bg-ink-3")} />{b}
            </span>
          </div>
        ))}
        <div className="flex items-center justify-between gap-3 text-[12.5px]">
          <span className="text-ink-2">Closed postings</span>
          <span className="text-ink-3">Removed after two clean checks</span>
        </div>
      </div>
    </div>
  );
}

function ScoreVisual() {
  return (
    <div className="space-y-2.5 rounded-[16px] bg-white/[0.025] p-4 shadow-[inset_0_0_0_1px_rgb(255_236_214/0.05)]">
      {[91, 78, 64].map((v) => <div key={v} className="flex items-center justify-between"><span className="h-2 w-24 rounded-full bg-white/[0.06]" /><Score v={v} /></div>)}
    </div>
  );
}

function ProfileVisual() {
  return (
    <div className="flex flex-wrap gap-1.5 rounded-[16px] bg-white/[0.025] p-4 shadow-[inset_0_0_0_1px_rgb(255_236_214/0.05)]">
      <Badge tone="good">✓ Graduation · May 2028</Badge>
      <Badge tone="good">✓ Work authorization</Badge>
      <Badge tone="good">✓ Thermodynamics II</Badge>
      <Badge>Résumé · v3</Badge>
      <Badge tone="accent">24 saved answers</Badge>
    </div>
  );
}

function FlowVisual() {
  const steps: Array<[string, string]> = [["Filled", "text-info-ink"], ["Your review", "text-warn-ink"], ["You approve", "text-accent-ink"], ["Submitted", "text-good-ink"]];
  return (
    <ol className="flex flex-wrap items-center gap-1.5 rounded-[16px] bg-white/[0.025] p-4 text-[12px] shadow-[inset_0_0_0_1px_rgb(255_236_214/0.05)]">
      {steps.map(([s, c], i) => (
        <li key={s} className="flex items-center gap-1.5">
          <span className={cx("rounded-full bg-white/[0.05] px-2 py-0.5", c)}>{s}</span>
          {i < steps.length - 1 && <span className="text-ink-3">→</span>}
        </li>
      ))}
    </ol>
  );
}

function OutreachVisual() {
  return (
    <div className="rounded-[16px] bg-white/[0.025] p-4 text-[12.5px] leading-relaxed shadow-[inset_0_0_0_1px_rgb(255_236_214/0.05)]">
      <div className="flex items-center justify-between text-[11.5px] text-ink-3"><span>Draft · University recruiting</span><span className="rounded-full bg-white/[0.07] px-2 py-0.5 text-ink-2">Copy</span></div>
      <p className="mt-2 text-ink-2">"Hi Jordan, I'm a junior in mechanical engineering and just applied to the propulsion test internship…"</p>
    </div>
  );
}

function MailVisual() {
  const rows: Array<{ co: Co; kind: string; tone: string; text: string }> = [
    { co: "halden", kind: "Interview invitation", tone: "text-good-ink", text: "Schedule a 30-minute call with the R&D team" },
    { co: "corvane", kind: "Assessment", tone: "text-warn-ink", text: "Complete the online assessment by Friday" },
    { co: "northfield", kind: "Confirmation", tone: "text-info-ink", text: "We received your application" },
  ];
  return (
    <ul className="grid gap-2 md:grid-cols-3">
      {rows.map((r) => (
        <li key={r.kind} className="flex items-center gap-3 rounded-[14px] bg-white/[0.025] p-3 shadow-[inset_0_0_0_1px_rgb(255_236_214/0.05)]">
          <CoTile co={r.co} size={30} />
          <div className="min-w-0">
            <div className={cx("text-[11.5px]", r.tone)}>{r.kind}</div>
            <div className="truncate text-[12.5px] text-ink-2">{r.text}</div>
          </div>
        </li>
      ))}
    </ul>
  );
}

// ------------------------------------------------------------------ disciplines
const FIELDS: Array<[string, string]> = [
  ["Mechanical", "SolidWorks · GD&T · FEA · thermal systems"],
  ["Electrical", "PCB layout · power electronics · controls"],
  ["Civil", "Civil 3D · structural analysis · geotech"],
  ["Chemical", "Aspen HYSYS · process safety · unit ops"],
  ["Biomedical", "design controls · biomaterials · MATLAB"],
  ["Aerospace", "CATIA · composites · GNC · propulsion"],
  ["Industrial", "Lean · Six Sigma · simulation · logistics"],
  ["Materials", "SEM · XRD · metallurgy · polymers"],
  ["Environmental", "water quality · GIS · permitting"],
  ["Nuclear", "reactor physics · MCNP · radiation safety"],
  ["Manufacturing", "CNC · DFM · PLCs · quality systems"],
  ["Computer & software", "embedded C · Python · ROS · FPGAs"],
];

function Disciplines() {
  return (
    <Section id="disciplines" eyebrow="Built for every engineering discipline" title="Not just another software job board."
      intro="Matching reads the tools, coursework and lab work of your field. A chemical engineer isn't ranked by how much they look like a programmer.">
      <ul className="grid grid-cols-1 gap-px overflow-hidden rounded-[22px] bg-line shadow-[inset_0_0_0_1px_rgb(255_236_214/0.065)] min-[520px]:grid-cols-2 lg:grid-cols-3 xl:grid-cols-4">
        {FIELDS.map(([f, tools], i) => (
          <Reveal as="li" key={f} delay={(i % 4) * 60} className="group relative bg-canvas/95 p-5 transition-colors duration-300 hover:bg-panel">
            <div className="flex items-baseline justify-between gap-3">
              <span className="font-display text-[24px] leading-tight text-ink">{f}</span>
              <span className="num text-[11px] text-ink-3">{String(i + 1).padStart(2, "0")}</span>
            </div>
            <p className="mt-1.5 text-[13px] text-ink-3 transition-colors group-hover:text-ink-2">{tools}</p>
          </Reveal>
        ))}
      </ul>
    </Section>
  );
}

// ------------------------------------------------------------------ trust
const PROMISES: Array<[string, string]> = [
  ["Nothing goes out without you", "Applications are submitted and messages are sent only with your go-ahead. Recruiter messages are always drafts that you send yourself."],
  ["No invented answers", "If a form asks something your profile doesn't cover, the question comes to you. InternPilot never makes up a fact about you."],
  ["Checks stay human", "CAPTCHAs, bot checks, sign-ins and one-time codes are handed to you in a guided window. They are never bypassed."],
  ["Your workspace is yours alone", "Each person gets a separate agent and storage. API keys and mail sign-ins are encrypted with a key unique to your account."],
  ["Sign-in you can lock down", "Strong passwords, sessions you can see and revoke, and optional two-factor with an authenticator app."],
  ["Leave whenever you like", "Export everything InternPilot holds about you, or delete your account and its data, from Account settings."],
];

function Trust() {
  return (
    <Section id="trust" eyebrow="What stays in your hands" title="An agent that knows where its job ends.">
      <div className="grid gap-10 lg:grid-cols-[minmax(0,1.5fr)_minmax(0,1fr)] lg:gap-14">
        <ul className="grid gap-x-10 gap-y-8 sm:grid-cols-2">
          {PROMISES.map(([t, d], i) => (
            <Reveal as="li" key={t} delay={(i % 2) * 80} className="relative pl-6">
              <span aria-hidden className="absolute left-0 top-[7px] size-2 rounded-full bg-[linear-gradient(135deg,#f4dfbb,#d8915f)] shadow-[0_0_10px_rgb(216_145_95/0.6)]" />
              <h3 className="text-[16px] font-medium tracking-[-0.01em] text-ink">{t}</h3>
              <p className="mt-1.5 text-[14px] leading-relaxed text-ink-2">{d}</p>
            </Reveal>
          ))}
        </ul>
        <Reveal delay={120} className="glass relative self-start overflow-hidden rounded-[24px] p-6 md:p-7">
          <div aria-hidden className="pointer-events-none absolute -right-16 -top-16 size-48 rounded-full bg-[radial-gradient(circle,rgb(166_186_158/0.2),transparent_70%)] blur-2xl" />
          <p className="relative text-[13px] font-medium text-sage">An honest note about the beta</p>
          <ul className="relative mt-4 space-y-3 text-[14px] leading-relaxed text-ink-2">
            <li>It's small and invitation-only. There's no public sign-up, and joining the list doesn't create an account.</li>
            <li>It's early software. Some employer sites won't cooperate, and some listings will be missed.</li>
            <li>It can make applying faster and better informed. It can't promise interviews or offers, and doesn't.</li>
          </ul>
          <Link to="/privacy" className="relative mt-5 inline-flex items-center gap-1.5 text-[13.5px] text-champagne hover:text-ink">Read the privacy notice <Arrow /></Link>
        </Reveal>
      </div>
    </Section>
  );
}

// ------------------------------------------------------------------ closing
function Closing({ signedIn }: { signedIn: boolean }) {
  return (
    <section aria-labelledby="closing-title" className="px-5 pb-24 pt-4 sm:px-8 md:pb-32">
      <Reveal className="glass-strong relative mx-auto max-w-[1240px] overflow-hidden rounded-[32px] px-6 py-14 text-center sm:px-12 md:py-20">
        <div aria-hidden className="pointer-events-none absolute -left-24 -top-32 size-96 rounded-full bg-[radial-gradient(circle,rgb(208_133_90/0.28),transparent_70%)] blur-3xl" />
        <div aria-hidden className="pointer-events-none absolute -bottom-36 -right-20 size-96 rounded-full bg-[radial-gradient(circle,rgb(111_169_162/0.22),transparent_70%)] blur-3xl" />
        <div className="relative">
          <h2 id="closing-title" className="mx-auto max-w-[760px] font-display text-[40px] leading-[1.02] tracking-[-0.02em] text-ink sm:text-[56px] md:text-[64px]">
            {signedIn ? "Your search is waiting." : <>A small beta, <span className="text-gradient italic">on purpose.</span></>}
          </h2>
          <p className="mx-auto mt-5 max-w-[560px] text-[16px] leading-relaxed text-ink-2">
            {signedIn
              ? "Pick up where you left off: new matches, questions waiting for you, and applications in progress."
              : "Places open a few at a time. Request access and you'll get an email invitation when one opens. Invited already? Create your account in a minute."}
          </p>
          <div className="mt-9 flex flex-wrap items-center justify-center gap-3">
            {signedIn ? <LinkButton to="/" size="lg">Go to app <Arrow /></LinkButton> : (
              <>
                <LinkButton to="/waitlist" size="lg">Request access <Arrow /></LinkButton>
                <LinkButton to="/join" variant="glass" size="lg">Accept an invitation</LinkButton>
                <LinkButton to="/login" variant="ghost" size="lg">Sign in</LinkButton>
              </>
            )}
          </div>
        </div>
      </Reveal>
    </section>
  );
}
