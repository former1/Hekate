# Shared Costs: design system

## Thesis

**"The receipt, made fair."** Splitting costs starts with a piece of paper on a restaurant table, a supermarket slip on the
kitchen counter, a renewal email. We design from that object: warm paper, dark ink, a monospaced total, and one
warm accent the colour of a pen mark on a bill. It should feel like a well-kept notebook between friends, not a bank
dashboard and not a crypto app.

Why it fits everyday users (friends at dinner, flatmates, families on one plan):

- **Familiar, not financial.** Paper and ink read as "our shared tab", which lowers the tension of talking about money.
- **Amounts are the hero.** Every screen leads with one number in a large serif, with labels in small mono caps, so
  "what do I owe" is answered at a glance on a phone.
- **Trust through plainness.** No glow, no gradients. Status is shown in words plus colour (never colour alone),
  and the ledger looks like what it is: a written record.
- **One signature motif:** the torn receipt edge (zig-zag) on the few surfaces that represent a bill or a balance.
  It is used sparingly so it stays meaningful.

## Typography

| Role | Family | Weight | Size (fluid) | Line height | Notes |
|---|---|---|---|---|---|
| Display | Fraunces | 600, soft | `clamp(2.6rem, 7vw, 4.6rem)` | 1.02 | landing headline only, tracking -0.02em |
| H1 | Fraunces | 600 | `clamp(1.9rem, 5vw, 2.5rem)` | 1.1 | page titles |
| H2 | Fraunces | 600 | `1.5rem` | 1.2 | section titles |
| H3 | Schibsted Grotesk | 650 | `1.125rem` | 1.3 | card titles |
| Body | Schibsted Grotesk | 400 / 500 | `1rem` (16px) | 1.6 | all running text |
| Small | Schibsted Grotesk | 400 | `.875rem` | 1.5 | meta, help text |
| Label | IBM Plex Mono | 500 | `.72rem`, uppercase, +0.08em | 1.4 | stat labels, eyebrows |
| Figure | Fraunces | 600, tabular | `clamp(1.4rem, 6vw, 2.1rem)` | 1.1 | money amounts in stats |
| Ledger | IBM Plex Mono | 400 | `.82rem` | 1.5 | hashes, entry types, IDs |

Scale ratio is roughly 1.25 (major third) from 16px.

## Colour tokens

| Token | Light | Dark | Use |
|---|---|---|---|
| `--paper` | `#F5F0E6` | `#14120E` | page canvas |
| `--surface` | `#FFFCF6` | `#1D1A15` | cards, rows, inputs |
| `--surface-2` | `#EDE6D8` | `#262219` | wells, segmented control, quiet fills |
| `--ink` | `#1E1B16` | `#F1EBDD` | primary text, inverse bands |
| `--ink-2` | `#5C554A` | `#B8AF9F` | secondary text |
| `--line` | `#E1D8C8` | `#332E25` | borders, dividers |
| `--accent` | `#C2410C` | `#FB8A5B` | primary action, selection, progress (persimmon) |
| `--accent-ink` | `#FFFFFF` | `#1E1B16` | text on accent |
| `--accent-tint` | `#FBE9DF` | `rgba(251,138,91,.14)` | selected rows, info pills |
| `--ok` / `--ok-tint` | `#2F6F4E` / `#E3F0E8` | `#6BC795` / `rgba(107,199,149,.14)` | paid, agreed, intact |
| `--warn` / `--warn-tint` | `#8A5A12` / `#F6EBD3` | `#E5B567` / `rgba(229,181,103,.14)` | pending, waiting |
| `--bad` / `--bad-tint` | `#9F1239` / `#F8E1E7` | `#F4859F` / `rgba(244,133,159,.14)` | failed, disputed, tampered |

**Dark is the default theme** (`data-theme="dark"` on `<html>` in `base.html`). A page can switch to light by
overriding the `theme` block with `light`.

Contrast: ink on paper ≈ 15:1; ink-2 on paper ≈ 6.6:1; white on accent ≈ 5.2:1 (AA for body text).
Semantic states always pair colour with a word or symbol (✓, ✗, "pending").

## Spacing, radii, elevation

- **Spacing** (4px base): `4, 8, 12, 16, 24, 32, 48, 64, 96`. Sections on the landing page use 64–96; cards use 16–24 inside.
- **Radii:** `--r-sm 6px` (pills' inner, inputs), `--r-md 10px` (buttons, rows), `--r-lg 16px` (cards), `999px` (pills, avatars).
- **Elevation:**
  - `e0`: 1px `--line` border, no shadow (default for everything).
  - `e1`: `0 1px 0 var(--line), 0 6px 16px rgba(30,27,22,.06)` (cards that float over paper).
  - `e2`: `0 14px 36px rgba(30,27,22,.14)` (sticky pay bar, the landing receipt).
- **Receipt edge:** zig-zag mask (14px teeth) on `.receipt` / `.hero` and the guest's item list.
- **Bills are white paper on every theme.** `.hero`, `.receipt`, the guest item list and item tables re-declare the light
  tokens, so a bill reads as dark ink on a white slip even on the dark app.

## App shell

Every page except the landing page is a phone app: one 480px column, a compact top bar and a fixed bottom tab bar
(Table, Home, Subscriptions, Ledger) with line icons. On wider screens the column stays centred on a darker backdrop.
The sticky pay bar sits just above the tab bar.

## Components

Buttons (primary = accent fill; outline = surface + line; ghost = text), status pills (word + dot), avatars (flat
fills from five muted earth tones, initial in Schibsted 700), list rows, segmented tabs, tap-to-claim rows, the sticky
pay bar, stat blocks (mono label over serif figure), and the receipt surface.

## Motion

150–220ms `cubic-bezier(.2,.7,.2,1)` on colour, border and a 1px lift for hover. A claimed row's check pops once.
Nothing loops. All transitions and the pop are removed under `prefers-reduced-motion: reduce`.

## Accessibility

Semantic landmarks (`header`, `nav`, `main`, `footer`), one `h1` per page, visible 3px accent focus rings on every
interactive element, `aria-pressed` on claim rows, `aria-current` in navigation, 44px minimum touch targets on
phones, and no horizontal page scroll at 360px.

## Copy rules

Short, concrete and in the user's own words: "Tap what you had", "You owe Sara EUR 12.40", "Card held, not charged".
No "seamless", "unlock", "revolutionise" or exclamation-mark hype. Say plainly that payments run in Stripe test mode.
