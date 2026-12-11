// One component for every company logo in the app. Logos come from /api/logos, which only ever serves images the
// employer itself published (its job board or its own website), re-encoded as PNG. Anything else, including a logo
// that is still being looked up or fails to load, shows the company's initials: never a broken or wrong image.
import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { api } from "../api/client";
import { cx } from "./ui";

export interface CompanyInfo {
  key: string;
  name: string; // the employer's own display name where its board gives one
  logo: string | null;
  tile: "none" | "light" | "dark" | null;
}
export interface LogoIndex {
  companies: Record<string, CompanyInfo>;
  pending: number;
}

export function useLogos() {
  return useQuery({
    queryKey: ["logos"],
    queryFn: () => api<LogoIndex>("/api/logos"),
    staleTime: 60_000,
    retry: false,
    // While logos are still being fetched in the background, ask again; afterwards rarely.
    refetchInterval: (q) => ((q.state.data?.pending ?? 0) > 0 ? 15_000 : 300_000),
  });
}

/** The name to show for a company ("palantir" reads "Palantir Technologies" when its board says so). */
export function useCompanyName(company: string): string {
  const q = useLogos();
  return q.data?.companies[company]?.name ?? company;
}

export function initials(name: string): string {
  const words = name.replace(/[,(].*$/, "").split(/[\s\-_.]+/).filter((w) => /[a-z0-9]/i.test(w));
  if (!words.length) return "?";
  if (words.length === 1) return words[0]!.slice(0, 2).replace(/^./, (c) => c.toUpperCase());
  return (words[0]![0]! + words[1]![0]!).toUpperCase();
}

export function CompanyLogo({ company, size = 40, className }: { company: string; size?: number; className?: string }) {
  const q = useLogos();
  const info = q.data?.companies[company];
  const [loaded, setLoaded] = useState<string | null>(null);
  const [failed, setFailed] = useState<string | null>(null);
  const src = info?.logo && failed !== info.logo ? info.logo : null;
  const name = info?.name ?? company;
  const radius = Math.round(size * 0.24);
  const pad = info?.tile && info.tile !== "none" ? Math.round(size * 0.14) : 0;
  const showImg = src !== null && loaded === src;
  return (
    <span aria-hidden data-testid="company-logo" data-logo={showImg ? "image" : "initials"}
      className={cx("relative inline-flex shrink-0 select-none items-center justify-center overflow-hidden", className)}
      style={{ width: size, height: size, borderRadius: radius }}>
      <span className={cx("absolute inset-0 flex items-center justify-center bg-white/[0.06] font-medium text-ink-2 shadow-[inset_0_0_0_1px_rgba(255,255,255,0.07)] transition-opacity duration-200",
        showImg && "opacity-0")} style={{ borderRadius: radius, fontSize: Math.round(size * 0.36), letterSpacing: "-0.02em" }}>
        {initials(name)}
      </span>
      {src && (
        <span className={cx("absolute inset-0 flex items-center justify-center transition-opacity duration-200",
          info?.tile === "light" ? "bg-[#f4f4f2]" : info?.tile === "dark" ? "bg-[#1d1d1d] shadow-[inset_0_0_0_1px_rgba(255,255,255,0.08)]" : "",
          showImg ? "opacity-100" : "opacity-0")} style={{ borderRadius: radius, padding: pad }}>
          <img src={src} alt="" draggable={false} loading="lazy" decoding="async"
            onLoad={() => setLoaded(src)} onError={() => setFailed(src)}
            className={cx("max-h-full max-w-full", info?.tile === "none" ? "size-full object-cover" : "object-contain")} />
        </span>
      )}
      {/* A hairline ring so a dark logo still reads as a tile on the dark canvas. */}
      <span className="pointer-events-none absolute inset-0 shadow-[inset_0_0_0_1px_rgba(255,255,255,0.08)]" style={{ borderRadius: radius }} />
    </span>
  );
}
