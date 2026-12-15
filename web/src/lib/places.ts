import raw from "./cities.csv?raw";
import states from "./states.json";

// GeoNames cities15000 via geonamescache, rounded to 0.001°. No user data leaves the app.
export type Point = [number, number];
const places = new Map<string, Point>();
for (const line of raw.split("\n")) {
  const [city, code, x, y] = line.split(",");
  places.set(city + "," + code, [Number(x), Number(y)]);
}
// Smaller municipalities missing from cities15000, rounded to city centers.
// https://en.wikipedia.org/wiki/Lincolnshire,_Illinois and https://en.wikipedia.org/wiki/Starbase,_Texas
places.set("us:lincolnshire,il", [-87.918, 42.196]);
places.set("us:starbase,tx", [-97.184, 25.991]);
const regions: Record<string, string> = states;
const countries = new Map(
  Object.entries({
    canada: "ca",
    "united kingdom": "gb",
    uk: "gb",
    germany: "de",
    france: "fr",
    india: "in",
    australia: "au",
    japan: "jp",
    ireland: "ie",
    netherlands: "nl",
    singapore: "sg",
    spain: "es",
    mexico: "mx",
  }),
);
export function locate(location?: string | null, remote?: boolean | number | null) {
  if (remote || !location || /\bremote\b|[;|/]/i.test(location)) return null;
  const parts = location
    .toLowerCase()
    .replace(/\s*\(hybrid\)\s*$/, "")
    .split(",")
    .map((s) => s.trim());
  const [city, region, country] = parts;
  if (!city || !region || parts.length > 3) return null;
  const international = countries.get(country ?? region);
  if (international) return places.get(city + "," + international) ?? null;
  if (country && !["usa", "us", "united states", "united states of america"].includes(country)) return null;
  const code = Object.hasOwn(regions, region) ? regions[region] : region;
  return places.get("us:" + city + "," + code) ?? null;
}
