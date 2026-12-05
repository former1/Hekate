# Shared foundation (read this first, both of you)

This file plus `contracts.md` is the contract between Omer and Emre.
If you need to change anything here, tell the other person first.

## File ownership (never edit the other person's files)

| Owner | Files |
|---|---|
| Emre | `app/db.py`, `app/schema.sql`, `app/main.py`, `app/splits.py`, `app/receipts.py`, `app/qr.py`, `app/expenses.py`, `templates/*`, `seed.py`, `tests/test_splits.py`, `tests/test_expenses.py` |
| Omer | `app/config.py`, `app/money.py`, `app/webhooks.py`, `app/ledger.py`, `scripts/*`, `tests/test_ledger.py` |

## Timeline (today)

| Time | Both build | Merge to `main` |
|---|---|---|
| 12:15 - 12:30 | Emre pushes `app/schema.sql` + `app/db.py` FIRST (Omer needs them). Omer writes `config.py` + `ledger.py` meanwhile. | 12:30 |
| 12:30 - 13:45 | **Table** end to end | 13:45 |
| 13:45 - 14:45 | **Home** (manual Checkout settle-up only; auto-settle is cut) | 14:45 |
| 14:45 - 15:30 | **Subscriptions** | 15:30 |
| 15:30 | Feature freeze: seed data, rehearse, backup video | |

Work on branches `omer` and `emre`; merge into `main` at each merge time.

## Environment (`.env`, already set up on both laptops)

```
STRIPE_SECRET_KEY, STRIPE_WEBHOOK_SECRET, ANTHROPIC_API_KEY, BASE_URL,
RESTAURANT_ACCOUNT, ALI_ACCOUNT, OWNER_ACCOUNT, TEST_CLOCK
```

## Database: `app/schema.sql` (exact SQL; Emre creates this file)

Plain `sqlite3`, file `app.db`. All money in integer cents. Timestamps are ISO strings.

```sql
CREATE TABLE IF NOT EXISTS groups (
  id INTEGER PRIMARY KEY, name TEXT NOT NULL,
  type TEXT NOT NULL CHECK (type IN ('table','home','subscription')),
  created_at TEXT DEFAULT CURRENT_TIMESTAMP);

CREATE TABLE IF NOT EXISTS members (
  id INTEGER PRIMARY KEY, group_id INTEGER NOT NULL REFERENCES groups(id),
  name TEXT NOT NULL, email TEXT, role TEXT DEFAULT 'member',      -- owner|member
  connect_account_id TEXT, customer_id TEXT, status TEXT DEFAULT 'active');

-- TABLE MODE
CREATE TABLE IF NOT EXISTS bills (
  id INTEGER PRIMARY KEY, group_id INTEGER NOT NULL REFERENCES groups(id),
  host_member_id INTEGER REFERENCES members(id),
  restaurant_account_id TEXT NOT NULL, tip_pct INTEGER DEFAULT 0,
  hold_payment_intent_id TEXT, status TEXT DEFAULT 'open');      -- open|held|closed
CREATE TABLE IF NOT EXISTS items (
  id INTEGER PRIMARY KEY, bill_id INTEGER NOT NULL REFERENCES bills(id),
  name TEXT NOT NULL, price_cents INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS claims (
  id INTEGER PRIMARY KEY, item_id INTEGER NOT NULL REFERENCES items(id),
  member_id INTEGER NOT NULL REFERENCES members(id), UNIQUE(item_id, member_id));
CREATE TABLE IF NOT EXISTS payments (
  id INTEGER PRIMARY KEY, bill_id INTEGER NOT NULL REFERENCES bills(id),
  member_id INTEGER REFERENCES members(id),
  kind TEXT NOT NULL,                       -- share|hold
  amount_cents INTEGER NOT NULL, checkout_session_id TEXT, stripe_payment_intent_id TEXT,
  status TEXT DEFAULT 'pending');           -- pending|authorized|paid|captured|released|failed

-- HOME MODE
CREATE TABLE IF NOT EXISTS expenses (
  id INTEGER PRIMARY KEY, group_id INTEGER NOT NULL REFERENCES groups(id),
  paid_by_member_id INTEGER NOT NULL REFERENCES members(id),
  description TEXT NOT NULL, amount_cents INTEGER NOT NULL,
  category TEXT DEFAULT 'general', split_rule TEXT DEFAULT 'equal',   -- equal|weights|subset
  source TEXT DEFAULT 'self_reported',      -- verified|self_reported
  stripe_payment_intent_id TEXT, receipt_path TEXT, receipt_hash TEXT,
  status TEXT DEFAULT 'proposed',           -- proposed|agreed|disputed|resolved|settled
  created_at TEXT DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS expense_votes (
  id INTEGER PRIMARY KEY, expense_id INTEGER NOT NULL REFERENCES expenses(id),
  member_id INTEGER NOT NULL REFERENCES members(id),
  vote TEXT NOT NULL, created_at TEXT DEFAULT CURRENT_TIMESTAMP,     -- agree|dispute
  UNIQUE(expense_id, member_id));
CREATE TABLE IF NOT EXISTS split_weights (
  group_id INTEGER NOT NULL, category TEXT NOT NULL, member_id INTEGER NOT NULL,
  weight INTEGER NOT NULL, PRIMARY KEY (group_id, category, member_id));
CREATE TABLE IF NOT EXISTS settlements (
  id INTEGER PRIMARY KEY, group_id INTEGER NOT NULL REFERENCES groups(id),
  status TEXT DEFAULT 'collecting',          -- collecting|done
  created_at TEXT DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS settlement_lines (
  id INTEGER PRIMARY KEY, settlement_id INTEGER NOT NULL REFERENCES settlements(id),
  from_member_id INTEGER NOT NULL, to_member_id INTEGER NOT NULL, amount_cents INTEGER NOT NULL,
  checkout_url TEXT, stripe_payment_intent_id TEXT, stripe_transfer_id TEXT,
  status TEXT DEFAULT 'pending');            -- pending|paid|transferred|iou

-- SUBSCRIPTIONS MODE
CREATE TABLE IF NOT EXISTS services (
  id INTEGER PRIMARY KEY, group_id INTEGER NOT NULL REFERENCES groups(id),
  owner_member_id INTEGER NOT NULL REFERENCES members(id),
  name TEXT NOT NULL, total_cents INTEGER NOT NULL, seats INTEGER NOT NULL,
  renews_day INTEGER NOT NULL, share_cents INTEGER NOT NULL,
  stripe_product_id TEXT, stripe_price_id TEXT);
CREATE TABLE IF NOT EXISTS member_subscriptions (
  id INTEGER PRIMARY KEY, service_id INTEGER NOT NULL REFERENCES services(id),
  member_id INTEGER NOT NULL REFERENCES members(id), share_cents INTEGER NOT NULL,
  stripe_subscription_id TEXT, status TEXT DEFAULT 'pending',   -- pending|active|past_due|canceled
  last_paid_at TEXT, UNIQUE(service_id, member_id));

-- SHARED
CREATE TABLE IF NOT EXISTS ledger (
  id INTEGER PRIMARY KEY, prev_hash TEXT NOT NULL, entry_type TEXT NOT NULL,
  payload_json TEXT NOT NULL, stripe_id TEXT, hash TEXT NOT NULL,
  created_at TEXT DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS webhook_events (
  stripe_event_id TEXT PRIMARY KEY, type TEXT NOT NULL,
  received_at TEXT DEFAULT CURRENT_TIMESTAMP);
```

## `app/db.py` API (Emre writes; Omer only calls these)

```python
def get_conn() -> sqlite3.Connection   # row_factory = sqlite3.Row, foreign keys ON, path app.db
def init_db() -> None                  # runs schema.sql
def query(sql, params=()) -> list[dict]
def query_one(sql, params=()) -> dict | None
def execute(sql, params=()) -> int     # commits, returns lastrowid
```

## Who calls whom

```
pages (Emre, main.py)  --calls-->  money.py (Omer)  --calls-->  Stripe
money.py (Omer)        --calls-->  splits.py (Emre)   split_bill / net_balances
webhooks.py (Omer)     --writes--> DB status columns  --read by--> pages (HTMX poll every 2 s)
everyone               --calls-->  ledger.append(...)
```

**Rule:** only `webhooks.py` marks things paid / captured / failed / transferred. Pages never trust the Checkout redirect.

## Stripe rules learned during setup (must follow)

1. `stripe.api_version = "2026-11-18.endive"`.
2. Never pass `payment_method_types`. Checkout: leave it out. PaymentIntents: `automatic_payment_methods={"enabled": True}`.
3. Connected accounts are **Accounts v2** and already exist (`RESTAURANT_ACCOUNT`, `ALI_ACCOUNT`, `OWNER_ACCOUNT`). Do not create accounts in code today; destination charges and Transfers to them work (tested).
4. The CLI also sends `v1.*` thin events. Webhook handler ignores every type it doesn't handle.
5. Invoice events: the subscription ID is at `invoice["parent"]["subscription_details"]["subscription"]`.
6. Always put `metadata` on Checkout Sessions **and** on `payment_intent_data.metadata` / `subscription_data.metadata`, so the webhook knows what a payment is for. Required key: `kind`.
