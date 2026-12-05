# Omer: money engine, Stripe, webhooks, ledger

## Prompt to give Claude

> Read `contracts.md`, `tasks/00_shared.md` and `tasks/omer.md` in this repo. Implement the files I own (`app/config.py`, `app/ledger.py`, `app/money.py`, `app/webhooks.py`, `scripts/`, `tests/test_ledger.py`) exactly as `tasks/omer.md` specifies, one phase at a time, starting with Phase 0. Do not edit files owned by Emre; if you need a DB helper that doesn't exist yet, use the `app/db.py` API from `tasks/00_shared.md` as if it exists. After each phase, run the phase's check and stop so I can test.

---

## Phase 0 (12:15 - 12:30): config + ledger

### `app/config.py`
```python
from dotenv import load_dotenv; load_dotenv()
STRIPE_SECRET_KEY, STRIPE_WEBHOOK_SECRET, ANTHROPIC_API_KEY, BASE_URL,
RESTAURANT_ACCOUNT, ALI_ACCOUNT, OWNER_ACCOUNT, TEST_CLOCK = os.environ[...]
stripe.api_key = STRIPE_SECRET_KEY
stripe.api_version = "2026-11-18.endive"
CURRENCY = "eur"
```

### `app/ledger.py`
Append-only, hash-chained audit log in the `ledger` table.

```python
GENESIS = "0" * 64
def append(entry_type: str, payload: dict, stripe_id: str | None = None) -> str
    # prev_hash = hash of last row (or GENESIS)
    # payload_json = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    # hash = sha256((prev_hash + entry_type + payload_json + (stripe_id or "")).encode()).hexdigest()
    # insert row, return hash
def verify() -> tuple[bool, int | None]
    # recompute every row in id order; return (False, first_bad_id) on mismatch of hash or prev_hash link
def entries(limit: int = 200) -> list[dict]   # newest first, payload decoded
def tamper(row_id: int) -> None               # DEMO ONLY: edit payload_json directly without fixing hashes
```

Entry types used across the app: `bill_created`, `hold_authorized`, `share_paid`, `bill_closed`, `iou`, `expense_proposed`, `expense_voted`, `expense_agreed`, `expense_disputed`, `house_purchase`, `settlement_created`, `settlement_paid`, `transfer_sent`, `service_created`, `member_subscribed`, `invoice_paid`, `invoice_failed`, `subscription_canceled`, `price_changed`, `clock_advanced`.

**Check:** `tests/test_ledger.py`: append 3 rows, `verify()` is `(True, None)`; `tamper(2)` then `verify()` is `(False, 2)`.

---

## Phase 1 (12:30 - 13:45): Table

### `app/money.py`: Table functions

```python
def start_hold(bill_id: int) -> str
```
- Total = `splits.bill_total(bill_id)` (Emre: subtotal + tip, cents).
- Create Checkout Session, `mode="payment"`, one line item "Table Guarantee (hold), Bill #{id}" for the total,
  `payment_intent_data={"capture_method": "manual", "transfer_data": {"destination": bill.restaurant_account_id}, "metadata": {...}}`,
  `metadata={"kind": "table_hold", "bill_id": .., "member_id": host}` (on session AND payment_intent_data),
  `success_url=f"{BASE_URL}/t/{bill_id}/host?held=1"`, `cancel_url=f"{BASE_URL}/t/{bill_id}/host"`.
- Insert `payments` row (kind=hold, status=pending, checkout_session_id). Return `session.url`.
- Idempotency key: `f"hold-{bill_id}"`.

```python
def create_share_checkout(bill_id: int, member_id: int) -> str
```
- Amount = `splits.split_bill(bill_id)[member_id]`. Raise if 0.
- Checkout Session `mode="payment"`, line item "Your share, Bill #{id}",
  `payment_intent_data={"transfer_data": {"destination": restaurant}, "metadata": {...}}`,
  `metadata={"kind": "table_share", "bill_id", "member_id"}`,
  `success_url=f"{BASE_URL}/t/{bill_id}?m={member_id}&paid=1"`.
- Insert `payments` row (kind=share, status=pending). Return URL.
- Idempotency key: `f"share-{bill_id}-{member_id}-{amount}"` (amount in key so a changed claim makes a new session).

```python
def capture_remainder(bill_id: int) -> dict
```
- `total = splits.bill_total(bill_id)`; `paid = sum(amount_cents of payments kind=share status=paid)`.
- `remainder = total - paid`.
- If `remainder > 0`: `stripe.PaymentIntent.capture(hold_pi, amount_to_capture=remainder)`. The rest of the hold is released automatically (only one capture is allowed).
- If `remainder == 0`: `stripe.PaymentIntent.cancel(hold_pi)`.
- For each member with claims whose share isn't paid: `ledger.append("iou", {"bill_id", "debtor": member_id, "creditor": host_id, "amount_cents"})`.
- Set `bills.status='closed'`; ledger `bill_closed`. Return `{"captured_cents": remainder, "ious": [...]}`.

### `app/webhooks.py`
FastAPI `APIRouter`, `POST /webhooks/stripe` (Emre includes the router in `main.py`).

```python
HANDLED = {"checkout.session.completed", "payment_intent.succeeded", "payment_intent.payment_failed",
           "payment_intent.canceled", "invoice.paid", "invoice.payment_failed",
           "customer.subscription.updated", "customer.subscription.deleted"}
```
1. `event = stripe.Webhook.construct_event(raw_body, request.headers["stripe-signature"], STRIPE_WEBHOOK_SECRET)`; on error return 400.
2. If `event.type not in HANDLED`: return 200 (this drops the `v1.*` events).
3. If `event.id` already in `webhook_events`: return 200. Else insert it.
4. Dispatch to a handler; always return `{"ok": True}` quickly.

Table handlers (`checkout.session.completed`, read `session.metadata.kind`):
- `table_hold`: `bills.hold_payment_intent_id = session.payment_intent`, `bills.status='held'`, hold payment `status='authorized'`; ledger `hold_authorized` with stripe_id = PI.
- `table_share`: if `session.payment_status == "paid"`: payment `status='paid'`, store PI; ledger `share_paid`.
- `payment_intent.succeeded` with `metadata.kind == table_hold` (fires after capture): hold payment `status='captured'`.
- `payment_intent.canceled` table_hold: `status='released'`.
- `payment_intent.payment_failed`: payment `status='failed'`.

**Check (with Emre's pages, or `scripts/smoke_table.py`):** create bill with 3 items, `start_hold` and pay with 4242, two members pay shares, one doesn't, `capture_remainder`. Dashboard shows: 2 share payments to the restaurant + 1 partially captured hold. Ledger has an `iou`.

`scripts/smoke_table.py`: creates a bill + items + members directly in the DB and prints the Checkout URLs, so you can test without the UI.

---

## Phase 2 (13:45 - 14:45): Home

```python
def create_house_purchase_checkout(group_id: int, member_id: int, description: str, amount_cents: int) -> str
```
"Buy for the house" demo shop: a normal payment to the platform (no destination).
- Insert `expenses` row: `source='verified'`, `status='proposed'`, `paid_by_member_id=member_id`.
- Checkout `mode="payment"`, `metadata={"kind": "house_purchase", "expense_id", "group_id", "member_id"}`, success_url `/h/{group_id}?bought=1`.
- Webhook `checkout.session.completed` kind=house_purchase: set `expenses.stripe_payment_intent_id`; ledger `house_purchase`.

```python
def settle(group_id: int) -> int
```
- `lines = splits.net_balances(group_id)` (Emre: list of `(from_member, to_member, cents)`, only agreed, unsettled expenses).
- Insert `settlements` row + one `settlement_lines` row per line.
- For each line: if the creditor (`to_member`) has no `connect_account_id`, set line `status='iou'` and ledger `iou`. Otherwise create Checkout for the debtor:
  `mode="payment"`, line item "Settle up: pay {creditor name}", `payment_intent_data={"transfer_group": f"settlement-{sid}", "metadata": {...}}`,
  `metadata={"kind": "settlement", "settlement_id", "line_id"}`, success_url `/h/{group_id}?settled=1`. Store `checkout_url` on the line.
- Mark included expenses `status='settled'`. Ledger `settlement_created`. Return settlement id.
- The Home page shows one "Pay EUR X to NAME" button per line (Emre).

Webhook `checkout.session.completed` kind=settlement:
- Line `status='paid'`, store PI. Ledger `settlement_paid`.
- `pi = stripe.PaymentIntent.retrieve(session.payment_intent)`; then
  `stripe.Transfer.create(amount=line.amount_cents, currency="eur", destination=creditor.connect_account_id, transfer_group=f"settlement-{sid}", source_transaction=pi.latest_charge, idempotency_key=f"transfer-{line_id}")`.
  `source_transaction` ties the Transfer to this payment, so it works even while funds are pending.
- Line `status='transferred'`, store transfer id. Ledger `transfer_sent`. When all lines are transferred or iou: settlement `status='done'`.

**Check:** 3 agreed expenses between 3 members, Settle: at most 2 lines. Pay one with 4242. Dashboard: payment + Transfer with the same transfer group, to Ali's account.

---

## Phase 3 (14:45 - 15:30): Subscriptions

```python
def create_service(group_id, owner_member_id, name, total_cents, seats, renews_day) -> int
```
- `share_cents = total_cents // seats` (owner absorbs the remainder; owner isn't charged).
- `stripe.Product.create(name=f"{name} share")`, `stripe.Price.create(product, unit_amount=share_cents, currency="eur", recurring={"interval": "month"})`.
- Insert `services`; ledger `service_created`.

```python
def subscribe(member_id: int, service_id: int) -> str
```
- If member has no `customer_id`: `stripe.Customer.create(name, email, test_clock=TEST_CLOCK)`; save it.
  Note: a test clock has a small customer limit. If Stripe returns `test_clocks_customer_limit_reached`, create a new test clock and use that (store it in a module-level variable).
- Anchor: take the clock's `frozen_time`; anchor = next date whose day-of-month is `renews_day - 3` after `frozen_time` (Unix timestamp).
- Checkout `mode="subscription"`, `customer=customer_id`, `line_items=[{"price": service.stripe_price_id, "quantity": 1}]`,
  `subscription_data={"transfer_data": {"destination": owner.connect_account_id}, "billing_cycle_anchor": anchor, "proration_behavior": "create_prorations", "metadata": {...}}`,
  `metadata={"kind": "subscription", "service_id", "member_id"}`, success_url `/s/{group_id}?joined=1`.
- Insert `member_subscriptions` (status pending). Return URL.

Webhooks:
- `checkout.session.completed` kind=subscription: save `stripe_subscription_id = session.subscription`, status `active`; ledger `member_subscribed`.
- `invoice.paid`: find subscription via `invoice.parent.subscription_details.subscription`; `last_paid_at=now`, status `active`; ledger `invoice_paid`.
- `invoice.payment_failed`: status `past_due`; ledger `invoice_failed`. (Smart Retries retry automatically.)
- `customer.subscription.updated`: sync status (`active` / `past_due` / `canceled`).
- `customer.subscription.deleted`: status `canceled`; ledger `subscription_canceled`.

```python
def cancel(member_id, service_id) -> None      # stripe.Subscription.cancel(sub_id, prorate=True)
def change_price(service_id, new_total_cents) -> None
    # new Price; for each active member sub: Subscription.modify(sub_id, items=[{"id": item_id, "price": new_price}], proration_behavior="none")
    # update services; ledger price_changed
def advance_clock(days: int = 31) -> None
    # clock = stripe.test_helpers.TestClock.retrieve(TEST_CLOCK)
    # stripe.test_helpers.TestClock.advance(TEST_CLOCK, frozen_time=clock.frozen_time + days*86400)
    # poll retrieve every 1 s until status == "ready" (max 60 s); ledger clock_advanced
def portal_url(member_id) -> str                # stripe.billing_portal.Session.create(customer, return_url=f"{BASE_URL}/s/...")
```

**Check:** owner creates "Spotify Family EUR 17.99, 6 seats, renews 5th". Two members join (one with `4242...`, one with `4000 0000 0000 0341`). `advance_clock(31)`: one `invoice.paid`, one `invoice.payment_failed`, statuses update on the page.

---

## Stretch (only if everything above works)
- Pending invoice items: add a member's Home debt to their next subscription invoice (`stripe.InvoiceItem.create(customer, amount, currency, description)`).
- Auto-settle with saved cards (SetupIntent + `off_session` PaymentIntent).
