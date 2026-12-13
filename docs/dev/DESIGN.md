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

## Considered and left out
- A dot-matrix, radar-style reveal of the mark over the homepage dawn scene (2026-12-13): the hero already has a
  signature (glider on a dashed flight path over the ridge), and a second one competed with it and the headline.
  Revisit only if the glider goes.

## Layout
- The desktop nav needs 1024 px; below that the bottom bar takes over. Between 1024 and 1280 the nav tightens and
  the agent state shows its dot only (the words stay for screen readers).
- No page scrolls sideways at 375, 768, 1440 or 2560 wide. Fix overflow at its cause, never with
  `overflow: hidden` on the page.

## Link previews
- The gateway renders per-route title, description, canonical, Open Graph and Twitter tags on the server
  (`internpilot/gateway/meta.py`). Only `/` and `/waitlist` are indexable; everything else is noindex with an
  `X-Robots-Tag` header. The preview image is `web/public/og.jpg` (1200x630), source `docs/brand/og-image.html`.
