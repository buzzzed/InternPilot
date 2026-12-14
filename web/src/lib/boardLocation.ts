import states from "./states.json";

const regions = new Map(Object.entries(states));
const countries = new Set(["us","usa","united states of america","uk","uae","can","canada","england"]);
const names = new Intl.DisplayNames(["en"], { type: "region", fallback: "none" });
for (const a of "ABCDEFGHIJKLMNOPQRSTUVWXYZ") {
  for (const b of "ABCDEFGHIJKLMNOPQRSTUVWXYZ") {
    const name = names.of(a+b);
    if (name) countries.add(name.toLowerCase());
  }
}

// Display only. Keep region codes such as CA, IN and DE even when they
// double as country codes. Preserve separate sites and workplace qualifiers.
export function boardLocation(raw?: string | null, remote?: boolean | number | null) {
  const sites = (raw ?? "").split(/\s*[;|/]\s*/).map(site => {
    const qualifier = site.match(/\s*\((?:hybrid|on[- ]?site|remote)\)\s*$/i)?.[0].trim();
    const parts = site.replace(/\s*\((?:hybrid|on[- ]?site|remote)\)\s*$/i, "")
      .split(/,|\s+[-–—]\s+/).map(s => s.trim()).filter(Boolean);
    const isCountry = (s: string) => countries.has(s.toLowerCase().replaceAll(".", ""));
    if (parts.length > 1 && isCountry(parts[0]!)) parts.shift();
    const last = parts.at(-1);
    if (last && isCountry(last) && !regions.has(last.toLowerCase())) parts.pop();
    if (parts.length > 1) {
      const state = regions.get(parts.at(-1)!.toLowerCase());
      if (state) parts[parts.length-1] = state.toUpperCase();
    }
    return [parts.join(", "), qualifier].filter(Boolean).join(" ");
  });
  return sites.filter(Boolean).join(" / ") || (remote ? "Remote" : "—");
}
