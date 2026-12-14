# Flight journey · 064
Use six locally served photographs. Pause when visitors choose a stop or swipe. Respect reduced motion and retain keyboard controls. The Google action leads sign-in. The theme remaps white, so use the explicit button color.

Photos under the [Unsplash License](https://unsplash.com/license) in journey order
- [David Dwipayana](https://unsplash.com/photos/a-sign-with-yellow-text-lQW31hnR3W0)
- [E Vos](https://unsplash.com/photos/blue-klm-airplane-parked-at-an-airport-gate-G6lV9jLAJ1A)
- [Nicolas Nezzo](https://unsplash.com/photos/an-airplane-takes-off-from-an-airport-runway-9AoMSlYFPPE)
- [Parviz Hajizada](https://unsplash.com/photos/airplane-wing-flying-over-clouds-and-land-U6I9EvulYpA)
- [Michael Discenza](https://unsplash.com/photos/aerial-view-of-city-during-sunset-2Ef5P6IFfs8)
- [carmen dominguez](https://unsplash.com/photos/airplane-landing-on-runway-at-dusk-7qEMRr_LDaA)

# Flight walkthrough · 062
Keep the first scenes through the globe intact. Six named stage controls change the airliner view, ribbon and example text. Keep stage labels readable without gold microtype. The private map identifies external email confirmations and uses only supported city and region pairs.

# Inline fixes and motion · 061
- Needs Attention groups by blocker. Keep the reason, next step and controls together. Use a number alone in the navigation badge. The mono stack uses Inconsolata for U+0030 because Plex Mono draws a dot.
- Preserve native scrolling. Ease the art after the globe and leave controls interactive. A plane indicates activity. Reserve confirmation for acknowledged results and keep fictional receipts labeled.

# Flight log and workspace · 060
- Use the shared slate board for Applications and Explore. Keep glass on navigation, red for action or failure, text and glyphs alongside color. Retain raw location in details and filters.
- Outreach opens with companies and recruiter profiles. Keep messages, history and presets accessible. Never infer profile URLs.
- Public aircraft views follow keyboard-accessible flight log entries. Keep example data separate from signed-in records.

# Dashboard and departure sequence · 059
- World and MapHome share the local NASA renderer. Signed-in pins use CompanyLogo and submitted records only. Location groups switch logos as the visitor cycles through roles. The signed-out board lists fictional companies.
- Explore animates visible company, score, date and location tiles on first display and completed discovery. Preserve row virtualization, focus, readable labels and reduced motion.
- Homepage scroll follows a curved flight across employers, then six particle views and a gradual dawn transition. Clear the track transform when motion preferences change.

# Public flight demo · 058
- Use “Find your next internship” on the welcome page. Ten wheel logos, six distinct orbiting pins and ten different showcase logos. Company marks illustrate the search, with fictional employers for all demo applications.
- [Orbit study](https://www.pinterest.com/pin/1090293391090733987/) and [drag study](https://www.pinterest.com/pin/845832373799976947/). World.tsx projects NASA Blue Marble locally on drag or arrow keys. Home recenters when the demo control is focused. FlightDemo.tsx projects the tilted paths and hides far-side traffic. The signed-in map remains separate.
- [Departure board](https://www.pinterest.com/pin/47428602326260926/). Both boards read the same sample steps. Accessible status text stays whole while individual tiles flip.
- [Particle reference](https://www.pinterest.com/pin/418905202857789895/) and [light strokes](https://www.pinterest.com/pin/858709853988929502/). Airliner.tsx assembles a sampled airframe and banks between six steps. No continuous rendering once settled. Respect reduced motion and stop work offscreen.

# Globe interaction and Earth sequence · 057
- [Scroll study](https://www.pinterest.com/pin/852447035707179841/). One sticky Earth rises into the introduction, moves beside the map explanation and fills the background before the sample board. Normal scrolling drives the transitions. The public Earth is a credited [NASA Suomi NPP composite](https://commons.wikimedia.org/wiki/File:North_America_from_low_orbiting_satellite_Suomi_NPP.jpg) with CSS shading. It never requests account data.
- Ten local SVG company marks on brand-colored cards share a timed orbit, paused by explicit pause, reduced motion or leaving the viewport. Pointer crossings must never stall rotation. Keep slot positioning independent of the card hover transform.
- The [OFF+BRAND study](https://www.pinterest.com/pin/244109242302453231/) inspired the second employer sequence. Scroll moves a separate group of marks from depth into the foreground, with a static grid under reduced motion.
- MapHome.tsx projects real submitted-job locations locally. Drag or arrow keys rotate in two axes. Home recenters. Group identical coordinates and offset nearby markers with leader lines. Hover, tap or focus selects a city. All records stay available in the list. The flight connects selections, clips at the horizon and implies no actual itinerary.
- See [current palette and type](../../design-system/internpilot/MASTER.md). Earlier visual decisions below are historical.

# Company photography and application map · 056
[System](../../design-system/internpilot/MASTER.md) and [workspace](../../design-system/internpilot/pages/workspace.md) supersede previous visual studies. The [photo fan](https://www.pinterest.com/pin/583568064248232042/) informed the arc and headline. The [motion study](https://www.pinterest.com/pin/893331276103132840/) informed the scroll-driven card wave and review sheet. See [motion preferences](https://www.w3.org/WAI/WCAG22/Understanding/animation-from-interactions.html) and [animation performance](https://web.dev/articles/animations-guide).
- Ten credited images under web/public/assets/campuses, six shown at narrow widths. Position the slot independently of the animated photo. Keep real companies separate from the fictional board.
- Signed-in / maps submitted jobs including manual resolutions, distinguished from verified receipts. Never fabricate a location. Remote or unresolved jobs stay in the list. Keyboard focus and touch select the same details as hover. Original fixed-origin flight superseded by 057.
- web/src/lib/cities.csv and states.json derive from [GeoNames](https://www.geonames.org/) via geonamescache 3.0.2 under [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/). cities15000 US records and international cities ≥400,000, lowercase city and state/country code, longitude and latitude rounded to three decimals. Duplicate keys excluded. Only explicitly supported region formats resolve. Natural Earth land via world-atlas. No external user-location requests.

# Previous studies · 055 and earlier
See [decision and evidence](DEPARTURES.md), [master](../../design-system/internpilot/MASTER.md) and [workspace overrides](../../design-system/internpilot/pages/workspace.md). Decisions 048, 049 and 054 below are retained for history. Verified-only success, legibility, motion preferences and indexing rules still apply.

# Design standards (flight deck, decision 048)

Persistent rules for the dashboard, the public pages and the extension. Tokens live in `web/src/index.css`;
the homepage adds `web/src/gateway/flight.css`. Change values there, not in components.

## Colour
- Surfaces and ink are OKLCH on one hue (267): canvas 16.5 L, panel 19.6, raised 22.7, hover 25.8 (+3.1 per
  elevation). Ink 96 / 77 / 65 L. Lowest text pairing: ink-3 on hover, 4.87:1.
- Signal orange `#ff6a2b` is the primary action and active state only, never a data colour or a warning.
- Status solids sit at L 66-78 and their text (`-ink`) at L 80-86. Every status shows words plus a glyph
  (`Status` in `web/src/components/kit.tsx`): ring = waiting or moving, hollow diamond = filled but not sent,
  check = confirmed submission, question = Submit clicked without confirmation, cross = failed.
- Gradients that fade to the page use eased stops (8-9 stops on an ease-out curve), never two-stop linear fades,
  so there is no visible band. Example: the preview image scrim in `docs/brand/og-image.html`.

## Hierarchy
- Separate with whitespace, type weight and surface steps before lines. A divider must earn its place: table row
  dividers stay at 4% ink or less; section boxes are a surface tint, not a border.
- Archivo (wide, 600-640) for titles and decisive numbers; Inter for reading. No serif, no italics: emphasis is
  dawn amber, upright.

## Motion (Emil Kowalski's rules, as applied here)
- Animate transform and opacity only. No filter blur on frequently changing elements.
- Easing: `--ease-out-strong` for entering and press feedback, `--ease-in-out-strong` for on-screen moves,
  `--ease-drawer` for sheets. Durations: press 120 ms, menu 160 ms, page 200 ms, sheet 300 ms. Frequent actions
  (navigation, filters, keyboard) feel instant; nothing on a keyboard action animates longer than 200 ms.
- Success motion is earned: the status check draws only when this screen saw a submission become confirmed.
  Never on load, never for "filled" or "unconfirmed".
- `prefers-reduced-motion`: every animation collapses to its end state (global rule in `index.css`).

## Chart Your Course (054)
- [Editable board](https://www.figma.com/design/J7ydvsmFjLiXGZZOHCwqvq). Source shapes live in docs/brand.
  Archivo 590 for the headline, 680 at 108% width for the wordmark, Inter for the application. Preserve the dawn photograph.
- The mark resolves from dots into the flight itself. Aircraft.tsx reserves a side lane, sleeps at rest and
  disables tracking for reduced motion. Home.tsx shares one fictional profile across the opening, form and follow-up.
  Tall desktop scenes pin during four steps. Keep direct controls and static layout for smaller or reduced-motion screens.
- Direction: [Instrument](https://www.instrument.com/) for image-led hierarchy, [Catch Me If You Can](https://www.artofthetitle.com/title/catch-me-if-you-can/)
  for a line carrying motion between scenes. Review at 320–2560px, both motion settings and keyboard-only.
- Codex uses the same Impeccable and Emil skill directories via user symlinks, plus Playwright and Figma MCP.
  Keep OAuth local. If Impeccable cannot attach its browser, use isolated Playwright for captures and frame timing.

## Layout
- The desktop nav needs 1024 px; below that the bottom bar takes over. Between 1024 and 1280 the nav tightens and
  the agent state shows its dot only (the words stay for screen readers).
- No page scrolls sideways at 375, 768, 1440 or 2560 wide. Fix overflow at its cause, never with
  `overflow: hidden` on the page.

## Link previews
- The gateway renders per-route title, description, canonical, Open Graph and Twitter tags on the server
  (`internpilot/gateway/meta.py`). Only `/` and `/waitlist` are indexable; everything else is noindex with an
  `X-Robots-Tag` header. The preview image is `web/public/og.jpg` (1200x630), source `docs/brand/og-image.html`.

People lists saved profiles first, then submitted employers. Label company search links separately from personal profile links. Never start research or draft on page load. Saving a profile in People does not draft.
