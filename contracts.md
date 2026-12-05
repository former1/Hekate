# contracts.md

The shared contract between Omer (money engine, Stripe, ledger) and Emre (pages, algorithms, receipts).
Change it only together.

## Stripe rules (read first)

- `stripe.api_version = "2026-11-18.endive"` (the version the CLI and sandbox use).
- Currency `eur`. All amounts are integer **cents** everywhere (DB, functions, Stripe).
- **Never pass `payment_method_types`**: the sandbox rejects it. Payment methods come from Dashboard settings.
  - PaymentIntents: `automatic_payment_methods={"enabled": True}` (server-side test payments add `"allow_redirects": "never"`).
  - Checkout Sessions: leave payment methods out entirely.
- Every Stripe object carries `metadata`: `group_id`, plus `bill_id` / `expense_id` / `settlement_id` / `service_id`, `member_id`.
- Every create call uses an idempotency key built from our own IDs, e.g. `f"hold-{bill_id}"`.

## Tables (SQLite)

The exact SQL is in `tasks/00_shared.md` (source of truth). Per-person specs: `tasks/omer.md`, `tasks/emre.md`.

### Shared
- groups(id, name, type: table|home|subscription, created_at)
- members(id, group_id, name, email, role: owner|member, connect_account_id, customer_id, status)
- ledger(id, prev_hash, entry_type, payload_json, stripe_id, hash, created_at) -- append-only
- webhook_events(stripe_event_id PRIMARY KEY, type, received_at) -- skip duplicates

### Table
- bills(id, group_id, host_member_id, restaurant_account_id, subtotal_cents, tip_cents, status: open|closed)
- items(id, bill_id, name, price_cents)
- claims(id, item_id, member_id) -- one row per claimer
- payments(id, bill_id, member_id, kind: share|hold, amount_cents, checkout_session_id, stripe_payment_intent_id, status: pending|authorized|paid|captured|released|failed)

### Home
- expenses(id, group_id, paid_by_member_id, description, amount_cents, category, split_rule: equal|weights|subset, source: verified|self_reported, stripe_payment_intent_id, receipt_path, receipt_hash, status: proposed|agreed|disputed|resolved|settled, created_at)
- expense_votes(id, expense_id, member_id, vote: agree|dispute, created_at)
- split_weights(group_id, category, member_id, weight)
- settlements(id, group_id, status: collecting|transferring|done|failed, created_at)
- settlement_lines(id, settlement_id, from_member_id, to_member_id, amount_cents, stripe_payment_intent_id, stripe_transfer_id, status)

### Subscriptions
- services(id, group_id, owner_member_id, name, total_cents, seats, renews_day, stripe_product_id, stripe_price_id)
- member_subscriptions(id, service_id, member_id, share_cents, stripe_subscription_id, status: active|past_due|canceled, last_paid_at)

## Money engine (Omer, `app/money.py`). Emre's pages call these

```python
create_checkout(member_id, amount_cents, *, destination=None, transfer_group=None, metadata) -> str  # Checkout URL
hold(bill_id) -> str                       # host's manual-capture PaymentIntent for the full total
capture_remainder(bill_id) -> int          # captures total - paid by diners, returns cents captured
settle(group_id) -> int                    # creates a settlement, returns settlement_id
charge_saved_card(member_id, amount_cents, *, transfer_group, metadata) -> str  # off_session PaymentIntent id
transfer(to_member_id, amount_cents, *, transfer_group) -> str                  # Transfer id
subscribe(member_id, service_id) -> str    # Checkout URL (mode=subscription)
change_price(service_id, new_total_cents) -> None
portal_url(member_id) -> str
```

## Algorithms (Emre, `app/splits.py`). Omer's code calls these

```python
split_bill(bill_id) -> dict[int, int]                   # member_id -> cents, sums exactly to subtotal + tip
split_expense(expense_id) -> dict[int, int]             # member_id -> cents owed for one expense
net_balances(group_id) -> list[tuple[int, int, int]]    # (from_member, to_member, cents), at most n-1 lines
```

## Ledger (Omer, `app/ledger.py`). Both of us call it

```python
append(entry_type: str, payload: dict, stripe_id: str | None = None) -> str  # returns hash
verify() -> tuple[bool, int | None]                                          # (ok, first bad row id)
```
Each row's hash = sha256(prev_hash + entry_type + payload_json). Every state change appends a row.

## Stripe mapping

### Table
- Host hold: one PaymentIntent for subtotal + tip, `capture_method="manual"`, `transfer_data.destination` = restaurant.
- Each diner: Checkout Session (mode=payment) for their share, `payment_intent_data.transfer_data.destination` = restaurant.
- Close bill: capture `amount_to_capture` = total - paid by diners on the host's hold (one capture only); the rest is released. Unpaid diners -> ledger "X owes host Y".

### Home
- Verified expense: "Buy for the house" Checkout, PaymentIntent ID stored on the expense.
- Settle up: collect from each debtor (Checkout or `charge_saved_card`) with `transfer_group = f"settlement-{id}"`, then on `payment_intent.succeeded` create a Transfer to each creditor's connected account with the same `transfer_group`.
- Test card for anything followed by a Transfer: `pm_card_bypassPending` / `4000 0000 0000 0077`.

### Subscriptions
- One Product + monthly Price per service (Price = share per seat, largest remainder).
- Each member: Checkout `mode=subscription`, `subscription_data.transfer_data.destination` = owner, `billing_cycle_anchor` = 3 days before `renews_day`.
- Join/leave: create/cancel with proration. Price change: new Price, update items with `proration_behavior="none"`.
- Home expenses and settlements can be added as pending invoice items to a member's next invoice.

## Webhook events we act on (`/webhooks/stripe`)

Ignore every other type, including the `v1.*` thin events the CLI also sends.

| Event | Effect |
|---|---|
| checkout.session.completed | payments.status = paid (Table) / member_subscriptions created (Subscriptions) / expense marked verified (Home) |
| payment_intent.amount_capturable_updated | host hold: payments.status = authorized |
| payment_intent.succeeded | payments.status = captured, or settlement line collected -> create Transfer |
| payment_intent.payment_failed | payments.status = failed |
| payment_intent.canceled | payments.status = released |
| invoice.paid | member_subscriptions.last_paid_at, status = active |
| invoice.payment_failed | member_subscriptions.status = past_due, flag for the owner |
| customer.subscription.updated / deleted | sync status |

Webhooks are the **only** place that writes payment statuses. Pages only read them (HTMX polls every 2 s).

## Split rules

- Table share = sum(price / claimers per claimed item) + tip * (member_subtotal / total_subtotal).
- Home: per category, `equal`, `weights` (e.g. rent by room m2) or `subset` (only members who use it).
- Round with largest-remainder so shares sum to the exact cent.
- Netting: repeatedly match the largest debtor with the largest creditor (at most n-1 transfers).

## Test cards

| Card | Use |
|---|---|
| 4242 4242 4242 4242 | Normal payment |
| 4000 0000 0000 0077 (`pm_card_bypassPending`) | Funds available immediately (needed before Transfers) |
| 4000 0000 0000 0341 | Card fails on renewal |
| 4100 0000 0000 0019 | Blocked by Radar |
