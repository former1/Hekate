<p align="center"><img src="docs/logo.svg" width="72" height="72" alt="Hekate logo"></p>

<h1 align="center">Hekate</h1>

<p align="center"><strong>Split the bill, not the stress.</strong><br>
Everyone pays exactly their share, from their own phone, with real card payments instead of “I’ll pay you back later”.</p>

<p align="center">Built for Stripe’s <em>Hack the Transaction</em> hackathon, Milano · Stripe test mode, no real money moves</p>

<table>
  <tr>
    <td align="center"><img src="docs/screenshots/start.jpg" width="200" alt="Start screen"><br><sub>Start</sub></td>
    <td align="center"><img src="docs/screenshots/table-guest.jpg" width="200" alt="Guest claims items on the bill"><br><sub>Table · guest taps what they had</sub></td>
    <td align="center"><img src="docs/screenshots/table-host-dark.jpg" width="200" alt="Host view in dark mode"><br><sub>Table · host view (dark mode)</sub></td>
    <td align="center"><img src="docs/screenshots/order-organiser.jpg" width="200" alt="Lunch poll results"><br><sub>Order · live lunch poll</sub></td>
  </tr>
  <tr>
    <td align="center"><img src="docs/screenshots/order-ticket.jpg" width="200" alt="Pickup number ticket"><br><sub>Order · paid, pickup number</sub></td>
    <td align="center"><img src="docs/screenshots/home.jpg" width="200" alt="Flat balances"><br><sub>Home · flatmates</sub></td>
    <td align="center"><img src="docs/screenshots/subscriptions.jpg" width="200" alt="Family plan seats"><br><sub>Subscriptions · family plan</sub></td>
    <td align="center"><img src="docs/screenshots/ledger.jpg" width="200" alt="Tamper-proof ledger"><br><sub>Ledger · tamper-proof</sub></td>
  </tr>
</table>

## What it does

One mobile web app, four ways to share money, one money engine and one audit ledger.

| Mode | The awkward situation | What Hekate does |
|---|---|---|
| **Table** | 8 friends, one restaurant bill | The host scans the receipt (Claude reads it) and shares a QR code. Everyone taps what they had (shared dishes split automatically) and pays their share straight to the restaurant. The host’s card **holds** the full bill, so the restaurant is always paid; at the end only the unpaid rest is charged and the others owe the host an IOU. |
| **Order** | A lunch poll in the group chat, then a queue at the cashier | The organiser posts the menu as a poll. Everyone opens it, types their name, picks dishes and pays from their phone. Each payment gets a **pickup number**; the organiser sees live poll results, a list to send the kitchen, and a pickup checklist. |
| **Home** | Flatmates sharing shopping, rent and bills | Add an expense (receipt photo optional), flatmates agree or dispute it (it counts after 48 h without dispute). Buying through the app makes it **Verified by Stripe**. *Settle up* computes the fewest transfers and sends real money straight to each flatmate’s connected account. |
| **Subscriptions** | One person pays Netflix / Spotify for everyone | Each member subscribes to their seat and is charged automatically 3 days before the service renews. Price changes, leaving, failed cards (“Payment failed → Fix card”) and the Stripe billing portal are all handled. |

Every state change is written to an append-only, **hash-chained ledger** with the matching Stripe object id. “Check the chain” proves nothing was edited; the demo tools can tamper with an entry to show it being caught.

## How the money moves (Stripe)

| Flow | Stripe features |
|---|---|
| Table hold | Checkout Session with `capture_method: manual` + destination charge to the restaurant; partial capture at close, release of the rest |
| Table share, lunch order | Checkout Session, destination charge (`transfer_data.destination`) straight to the restaurant’s connected account |
| Buy for the house | Checkout Session; the webhook marks the expense *verified* |
| Settle up | Separate charges and transfers: each debtor pays by Checkout, then a Transfer (`source_transaction`, `transfer_group`) to the creditor’s account, or an IOU if they have no payouts yet |
| Payouts | Connect **Accounts v2** (Express dashboard, recipient configuration) + Account Links onboarding |
| Subscriptions | Billing subscriptions with `billing_cycle_anchor`, test clocks for the demo, customer portal |
| Everything | Signed webhooks (the only writer of payment status), deduplicated by event id; idempotency keys on every create |

## Stack

Python 3 · FastAPI · Jinja2 + HTMX (live updates every 2 s) · SQLite · stripe-python (sandbox, EUR) · Anthropic API (receipt and menu photos) · Pico.css with our own design system ([`DESIGN.md`](DESIGN.md)) · Stripe CLI for webhooks · cloudflared for phone access.

## Run it

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
cp .env.example .env        # add your Stripe sandbox key, Anthropic key and BASE_URL
.venv/bin/python seed.py    # resets app.db with demo data
```

Then in three terminals:

```bash
.venv/bin/uvicorn app.main:app --reload --port 8000
./scripts/listen.sh                            # forwards Stripe webhooks; copy the whsec_... into .env once
cloudflared tunnel --url http://localhost:8000 # for phones; put the URL in BASE_URL and restart the server
```

Open `http://localhost:8000` (or the tunnel URL on a phone). Pay with the test card `4242 4242 4242 4242`, any future date, any CVC.

## Demo script (2 minutes)

1. **Table:** open *Friday dinner* as host, hold the bill on your card, open the guest link on a phone, tap dishes, pay; watch the host view update live; close the bill.
2. **Order:** create a lunch poll with the menu, pay one order from a phone, show the pickup number and the live poll bars.
3. **Home:** add an expense, switch to a flatmate (chips at the top) to agree, buy something for the house (Verified by Stripe), *Settle up* and pay: Pending → Paid → Transferred.
4. **Ledger:** *Check the chain* → “Chain intact ✓”, then *Demo tools → Tamper* and check again.

## Tests

```bash
.venv/bin/pytest
```

## Project layout

```
app/
  main.py        pages and routes (FastAPI)
  money.py       every Stripe call: holds, shares, settle-up, transfers, subscriptions, payouts, orders
  webhooks.py    POST /webhooks/stripe, the only place payment statuses change
  ledger.py      hash-chained audit log
  splits.py      who owes what on a bill
  expenses.py    Home expenses, votes, balances, settle plan
  receipts.py    receipt / menu photo → items (Anthropic)
  schema.sql     SQLite schema
templates/       Jinja pages and HTMX partials (design system in base.html)
scripts/         listen.sh (webhooks), smoke_table.py
tests/           pytest
docs/            logo and screenshots
```

See [`contracts.md`](contracts.md) for the data model, Stripe mapping and function signatures.
