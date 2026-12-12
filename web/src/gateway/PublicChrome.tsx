// The frame every public page shares (homepage, sign-in, invitation, request access, recovery, legal): ambient light,
// a quiet header with the two ways in, and a footer. Signed-in visitors see "Go to app" in place of the ways in.
import { type ReactNode, useEffect, useRef, useState } from "react";
import { Link } from "react-router-dom";
import { Mark } from "../components/Logo";
import { cx } from "../components/ui";

export function Backdrop() {
  return (
    <>
      <div aria-hidden className="ambient" />
      <div aria-hidden className="grain" />
    </>
  );
}

/** A link styled as the primary (champagne into copper) or secondary (glass) button. */
export function LinkButton({ to, children, variant = "primary", size = "md", className }: {
  to: string; children: ReactNode; variant?: "primary" | "glass" | "ghost"; size?: "sm" | "md" | "lg"; className?: string;
}) {
  return (
    <Link to={to} className={cx(
      "inline-flex select-none items-center justify-center gap-2 whitespace-nowrap rounded-full font-medium transition-[background-color,box-shadow,color,transform] duration-200 active:scale-[0.975]",
      size === "sm" ? "h-9 px-4 text-[13.5px]" : size === "lg" ? "h-12 px-6 text-[15px]" : "h-11 px-5 text-[14.5px]",
      variant === "primary" && "btn-primary",
      variant === "glass" && "glass text-ink hover:bg-white/[0.1]",
      variant === "ghost" && "text-ink-2 hover:bg-white/[0.07] hover:text-ink",
      className)}>
      {children}
    </Link>
  );
}

export function Brand({ size = 22 }: { size?: number }) {
  return (
    <Link to="/" className="flex items-center gap-2.5 rounded-[8px]" aria-label="InternPilot home">
      <Mark size={size} />
      <span className="font-display leading-none tracking-[-0.01em] text-ink" style={{ fontSize: size + 2 }}>InternPilot</span>
    </Link>
  );
}

const ANCHORS = [["#how", "How it works"], ["#features", "What it does"], ["#disciplines", "Disciplines"], ["#trust", "Your control"]] as const;

/** `minimal`: the brand only, for the screens a signed-in person sees before the app opens (confirm email, approval). */
export function PublicHeader({ signedIn = false, anchors = false, minimal = false }: { signedIn?: boolean; anchors?: boolean; minimal?: boolean }) {
  const [scrolled, setScrolled] = useState(false);
  useEffect(() => {
    const on = () => setScrolled(window.scrollY > 8);
    on();
    window.addEventListener("scroll", on, { passive: true });
    return () => window.removeEventListener("scroll", on);
  }, []);
  return (
    <header className="sticky top-0 z-30 px-3 pt-3 sm:px-5">
      <div className={cx("mx-auto flex h-14 max-w-[1240px] items-center justify-between gap-3 rounded-full pl-4 pr-2 transition-[background-color,box-shadow,backdrop-filter] duration-300 sm:pl-5",
        scrolled ? "glass" : "border border-transparent")}>
        <Brand />
        {anchors && (
          <nav aria-label="On this page" className="hidden items-center gap-1 lg:flex">
            {ANCHORS.map(([href, label]) => (
              <a key={href} href={href} className="rounded-full px-3 py-1.5 text-[13.5px] text-ink-2 transition-colors hover:text-ink">{label}</a>
            ))}
          </nav>
        )}
        <div className="flex items-center gap-1 sm:gap-1.5">
          {minimal ? null : signedIn ? (
            <LinkButton to="/" size="sm">Go to app <Arrow /></LinkButton>
          ) : (
            <>
              <LinkButton to="/login" variant="ghost" size="sm" className="px-3 sm:px-4">Sign in</LinkButton>
              <LinkButton to="/waitlist" size="sm" className="px-3.5 sm:px-4"><span className="sm:hidden">Request</span><span className="hidden sm:inline">Request access</span></LinkButton>
            </>
          )}
        </div>
      </div>
    </header>
  );
}

export function PublicFooter({ signedIn = false }: { signedIn?: boolean }) {
  return (
    <footer className="relative z-10 mt-auto border-t border-line px-5 pb-10 pt-10 sm:px-8">
      <div className="mx-auto flex max-w-[1240px] flex-col gap-8 md:flex-row md:items-start md:justify-between">
        <div className="max-w-sm">
          <Brand size={20} />
          <p className="mt-3 text-[13px] leading-relaxed text-ink-3">
            An internship agent for engineering students, in a small invitation-only beta. It finds, scores and prepares; you decide.
          </p>
        </div>
        <nav aria-label="Footer" className="grid grid-cols-2 gap-x-12 gap-y-2.5 text-[13.5px] sm:grid-cols-3">
          {signedIn ? <Link to="/" className="text-ink-2 hover:text-ink">Go to app</Link> : (
            <>
              <Link to="/login" className="text-ink-2 hover:text-ink">Sign in</Link>
              <Link to="/join" className="text-ink-2 hover:text-ink">Accept an invitation</Link>
              <Link to="/waitlist" className="text-ink-2 hover:text-ink">Request access</Link>
              <Link to="/forgot" className="text-ink-2 hover:text-ink">Reset password</Link>
            </>
          )}
          <Link to="/terms" className="text-ink-2 hover:text-ink">Beta terms</Link>
          <Link to="/privacy" className="text-ink-2 hover:text-ink">Privacy</Link>
        </nav>
      </div>
    </footer>
  );
}

export function Arrow({ className }: { className?: string }) {
  return (
    <svg width="14" height="14" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round" aria-hidden className={className}>
      <path d="M3 8h9.5M8.5 4l4 4-4 4" />
    </svg>
  );
}

/** Fades and lifts its children in the first time they scroll into view. Without IntersectionObserver (or with
 *  reduced motion, which the global stylesheet already shortens to an instant) the content is simply shown. */
export function Reveal({ children, className, delay = 0, as: Tag = "div" }: {
  children: ReactNode; className?: string; delay?: number; as?: "div" | "section" | "li" | "article";
}) {
  const ref = useRef<HTMLElement | null>(null);
  const [shown, setShown] = useState(false);
  useEffect(() => {
    const el = ref.current;
    if (!el || typeof IntersectionObserver === "undefined") { setShown(true); return; }
    const io = new IntersectionObserver((entries) => {
      if (entries.some((e) => e.isIntersecting)) { setShown(true); io.disconnect(); }
    }, { rootMargin: "0px 0px -8% 0px", threshold: 0.08 });
    io.observe(el);
    return () => io.disconnect();
  }, []);
  return (
    <Tag ref={ref as never} style={{ transitionDelay: shown ? `${delay}ms` : "0ms" }}
      className={cx("transition-[opacity,transform] duration-700 ease-[cubic-bezier(0.22,1,0.36,1)]",
        shown ? "translate-y-0 opacity-100" : "translate-y-4 opacity-0", className)}>
      {children}
    </Tag>
  );
}
