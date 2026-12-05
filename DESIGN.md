# Hekate design system

All of it lives in one stylesheet in [`templates/base.html`](templates/base.html), layered on Pico.css. No build step.

## Thesis

Calm, quiet and trustworthy: a money app should feel like a good bank, not a game. Neutral surfaces, one violet
accent, clear words instead of symbols. The only playful touch is the **paper receipt**, kept for the things that
really are receipts (a bill's items, a pickup ticket).

## Logo

Two stacked violet waves (`LOGO_SVG` in `app/main.py`, also [`docs/logo.svg`](docs/logo.svg)). It is the brand mark
in the top bar, the favicon (`/favicon.svg`) and the home-screen icon (`/apple-touch-icon.png`, 180×180).

## Typography

| Use | Font |
|---|---|
| Everything | **Geist** (400–700), falling back to the system UI font |
| Amounts, codes, ledger hashes, pickup numbers | **Geist Mono**, with tabular numbers |

One `h1` per page, tight letter-spacing on headings, `.eyebrow` for the small label above a title and `.sub` for the
line under it. Form fields are 16px so iPhone Safari never zooms in.

## Colour tokens

Light is the default; dark follows `prefers-color-scheme` (two `theme-color` metas keep the iPhone status bar in step).

| Token | Light | Dark |
|---|---|---|
| `--paper` (page) | `#F6F6F4` | `#0B0B0D` |
| `--surface` (cards) | `#FFFFFF` | `#141417` |
| `--ink` / `--ink-2` / `--ink-3` | `#111113` / `#66666E` / `#9A9AA2` | `#F4F4F2` / `#A3A3AB` / `#6E6E76` |
| `--line` | `#E6E6E2` | `#26262B` |
| `--accent` | `#5B4CF0` | `#8F84FF` |
| `--ok` | `#12805C` | `#4ADE9B` |
| `--warn` | `#A15C07` | `#F5B94A` |
| `--bad` | `#D42B3C` | `#FF7A86` |

Each status colour has a `-tint` background. Colour never carries meaning alone: every status also has a word.

## Spacing, radii, elevation

Radii `--r-sm` 8px, `--r-md` 12px, `--r-lg` 18px (cards), `--r-xl` 24px. Base spacing 1.15rem. Cards are separated by
a hairline border and a very soft shadow, not by heavy elevation.

## App shell

- **Top bar:** frosted (`backdrop-filter`), logo + “Hekate”, breadcrumbs under it.
- **Tab bar:** five tabs (Table, Order, Home, Subscriptions, Ledger) with line icons, frosted, fixed to the bottom on
  phones with safe-area padding for the iPhone home indicator. On a desktop with a mouse
  (`(hover:hover) and (pointer:fine)`) the page is framed like a phone and the tab bar floats.
- Content column is phone-first, about 34rem wide at most; no horizontal scroll down to 360px.

## Components

- **Cards** (`.card`, `.card-title`) for each block of a page.
- **Mode list** (`.modes`, `.mode`) on the start page: one grouped panel, icon + title + hint + chevron.
- **Row lists** (`.rowlist`, `.rowlink`) for past bills, orders, flats and plans; text truncates rather than overflowing.
- **Status pills** (`.tag ok|warn|bad|info|plain`): a dot and a word. Raw states go through the `label` filter
  (`past_due` → “Payment failed”, `held` → “Card held”).
- **Receipt** (`.receipt`, `#guest-items .rows`): paper colour, mono amounts, torn edge (`--teeth`). Only for bills and tickets.
- **Notices** (`.notice`, `.notice.bad`) and **empty states** (`.empty`).
- **Icons:** `{{ icon('receipt') }}` renders an inline SVG line icon from `ICONS` in `app/main.py`
  (receipt, bag, home, repeat, ledger, link, pin, forward, play, check, users). **No emoji** anywhere in the UI.
- **Money:** always through the `eur` filter (`€1,234.50`).

## Motion

Cards `rise` in on load (staggered), confirmations `pop`, live “waiting” dots `pulse`. Durations 160–400ms with
`--ease`. Everything is switched off under `prefers-reduced-motion`.

## Accessibility

Semantic landmarks, one `h1` per page, visible accent focus rings, `aria-current` in the tab bar, `aria-pressed` on
claim rows, large touch targets, icons marked `aria-hidden` next to a text label, and contrast checked in both
themes.

## Copy rules

Short, concrete and in the user's own words: “Tap what you had”, “You owe Sara €12.40”, “Card held, not charged”.
Sentence case. No “seamless”, “unlock” or exclamation-mark hype. Say plainly that payments run in Stripe test mode.
