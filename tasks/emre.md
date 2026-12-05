# Emre: app, pages, algorithms, receipts

## Prompt to give Claude

> Read `contracts.md`, `tasks/00_shared.md` and `tasks/emre.md` in this repo. Implement the files I own (`app/schema.sql`, `app/db.py`, `app/main.py`, `app/splits.py`, `app/receipts.py`, `app/qr.py`, `app/expenses.py`, `templates/`, `seed.py`, `tests/test_splits.py`, `tests/test_expenses.py`) exactly as `tasks/emre.md` specifies, one phase at a time, starting with Phase 0. Do not edit files owned by Omer. Where a page calls a `money.*` function that doesn't exist yet, call it anyway (Omer is writing it); for local testing, guard with try/except and show the error on the page. After each phase, run the phase's check and stop so I can test.

---

## Phase 0 (12:15 - 12:30): push these FIRST, Omer depends on them

1. `app/schema.sql`: copy the SQL from `tasks/00_shared.md` exactly.
2. `app/db.py`: the API in `tasks/00_shared.md` (`get_conn`, `init_db`, `query`, `query_one`, `execute`). DB file `app.db` in the repo root.
3. `app/main.py` skeleton:
   - `app = FastAPI()`; on startup `db.init_db()`.
   - `from app.webhooks import router as webhook_router; app.include_router(webhook_router)` inside a try/except ImportError until Omer pushes it.
   - Jinja2Templates(`templates`); `GET /` renders `dashboard.html`.
4. `templates/base.html`: mobile-first; load **Pico.css** (`https://cdn.jsdelivr.net/npm/@picocss/pico@2/css/pico.min.css`) and **HTMX** (`https://cdn.jsdelivr.net/npm/htmx.org@2`) from CDN. Top nav: Table, Home, Subscriptions, Ledger.
5. Commit + push to `main` by 12:30 and tell Omer.

**Check:** `uvicorn app.main:app --reload` opens `/` without errors; `app.db` has all tables.

---

## Phase 1 (12:30 - 13:45): Table

### `app/splits.py`: Table part

```python
def largest_remainder(weights: dict[int, float], total_cents: int) -> dict[int, int]
    # Split total_cents in proportion to weights; floor each, then hand the leftover cents
    # one by one to the largest fractional parts (tie-break: lower id). Sum == total_cents exactly.

def bill_subtotal(bill_id) -> int          # sum of item prices
def bill_total(bill_id) -> int             # subtotal + round(subtotal * tip_pct / 100)

def member_subtotals(bill_id) -> dict[int, float]
    # for each claimed item: price / number_of_claimers added to each claimer (floats)

def split_bill(bill_id) -> dict[int, int]
    # member_id -> cents for CLAIMED items: largest_remainder(member_subtotals, claimed_subtotal)
    # plus tip in proportion to member subtotal: largest_remainder(member_subtotals, claimed_tip)
    # where claimed_tip = round(claimed_subtotal * tip_pct / 100). Sum == claimed_subtotal + claimed_tip.

def unclaimed_items(bill_id) -> list[dict]

def split_leftovers_evenly(bill_id) -> None
    # "Unclaimed Detective": give every unclaimed item to ALL members who have claimed anything (insert claims)
```

Formula (also in `contracts.md`): share = sum(price / claimers) + tip * (member_subtotal / total_subtotal), rounded with largest remainder.

### `app/qr.py`
```python
def qr_data_uri(url: str) -> str   # qrcode -> PNG -> "data:image/png;base64,..."
```

### `app/receipts.py`
```python
def parse_receipt(image_bytes: bytes, media_type: str) -> list[dict]   # [{"name": str, "price_cents": int}, ...]
```
- `anthropic.Anthropic().messages.create(model="claude-sonnet-5-5", max_tokens=1500, messages=[{"role": "user", "content": [{"type": "image", "source": {"type": "base64", "media_type": media_type, "data": b64}}, {"type": "text", "text": PROMPT}]}])`.
- PROMPT: "Read this restaurant receipt. Return ONLY JSON: a list of objects with `name` (string) and `price_cents` (integer, euro cents). One object per unit: if a line says 2x Beer 10.00, return two Beer items of 500. Exclude subtotal, tax, service and total lines."
- Parse the first `[`...`]` block with `json.loads`. On any error return `SAMPLE_RECEIPT` (a hard-coded list of 8 Italian items) so the demo never breaks.

### Pages and routes (`app/main.py` + templates)

| Route | What it does |
|---|---|
| `GET /t/new` | Form: bill name, tip % (0/5/10), items textarea (`Pizza Margherita, 9.50` one per line) OR receipt photo upload. |
| `POST /t/new` | Create group (type table) + host member (name from form) + bill (`restaurant_account_id = RESTAURANT_ACCOUNT`) + items (from textarea, or `receipts.parse_receipt`). Ledger `bill_created`. Redirect `/t/{bill}/host`. |
| `GET /t/{bill}/host` | Host view: QR code for `{BASE_URL}/t/{bill}`, items with claimers, unclaimed items highlighted, progress bar, buttons **Hold the bill** (`POST /t/{bill}/hold`), **Split leftovers** and **Close bill** (`POST /t/{bill}/close`). |
| `POST /t/{bill}/hold` | `url = money.start_hold(bill)`, redirect 303 to `url`. |
| `POST /t/{bill}/close` | `money.capture_remainder(bill)`; show captured amount + IOUs. |
| `GET /t/{bill}` | Guest page. If no `?m=` param: name form, then `POST /t/{bill}/join` creates member, redirects `/t/{bill}?m={id}`. With `?m=`: item list with tap-to-claim buttons, "Your share: EUR X" (from `splits.split_bill`), **Pay my share** button. |
| `POST /t/{bill}/claim/{item}?m=` | Toggle claim (insert/delete). HTMX: return the updated item list partial. |
| `POST /t/{bill}/pay?m=` | `url = money.create_share_checkout(bill, m)`; redirect 303. |
| `GET /t/{bill}/progress` | HTMX partial polled every 2 s (`hx-trigger="every 2s"`): paid / total bar, who has paid (from `payments` status `paid`), hold status. |

Use `HTMLResponse` partials for HTMX targets. Money is shown as EUR with 2 decimals.

**Check:** `pytest tests/test_splits.py`:
- 3 items, one shared by 2 people, tip 10%: shares sum exactly to the claimed subtotal + tip.
- 10.00 split 3 ways gives 334/333/333.
- Unclaimed items are listed; `split_leftovers_evenly` makes them claimed.

---

## Phase 2 (13:45 - 14:45): Home

### `app/expenses.py`: state machine
```
proposed --(all other members agree)--> agreed
proposed --(any dispute)-->              disputed --(payer edits or group agrees)--> resolved (counts as agreed)
proposed --(48 h with no dispute)-->     agreed
agreed/resolved --(settle)-->            settled
```
```python
def propose(group_id, paid_by, description, amount_cents, category="general", split_rule="equal",
            source="self_reported", receipt_path=None, receipt_hash=None) -> int   # ledger expense_proposed
def vote(expense_id, member_id, vote) -> str     # returns new status; ledger expense_voted (+ agreed/disputed)
def resolve(expense_id) -> None
def auto_agree(now: datetime | None = None) -> int   # proposed + older than 48h + no dispute -> agreed; returns count
def fast_forward_48h(group_id) -> None           # DEMO: shift created_at back 49 h for proposed expenses, then auto_agree
```
Receipt hash = `sha256(image_bytes).hexdigest()`; save images under `uploads/` (add to `.gitignore`).

### `app/splits.py`: Home part
```python
def split_expense(expense_id) -> dict[int, int]
    # equal: all group members; weights: split_weights for (group, category); subset: members with a split_weights row
    # always largest_remainder, sum == amount_cents

def balances(group_id) -> dict[int, int]
    # over expenses with status agreed/resolved (not settled):
    # payer +amount, each member -their split. Sum of all balances == 0.

def net_balances(group_id) -> list[tuple[int, int, int]]
    # greedy: repeatedly match the largest debtor (most negative) with the largest creditor;
    # amount = min(-debt, credit); at most n-1 tuples (from_member, to_member, cents).
```

### Page `GET /h/{group}`
- Expense feed: description, amount, payer, badge **Verified** (source verified, green) or **Self-reported** (grey), status, Agree / Dispute buttons per member (member chosen by a `?m=` selector at the top).
- **Add expense** form: description, amount, category, receipt photo (optional; if given, `receipts.parse_receipt` fills the amount and items).
- **Buy for the house** form: description + amount, `POST /h/{group}/buy` then `money.create_house_purchase_checkout(...)`, redirect.
- Balances table (`splits.balances`) and **Settle up** button: `POST /h/{group}/settle` then `money.settle(group)`, then show one "Pay EUR X to NAME" link per `settlement_lines.checkout_url`; line status polled every 2 s (pending, paid, transferred).
- **Fast-forward 48 h** demo button: `expenses.fast_forward_48h`.

**Check:** `pytest tests/test_splits.py tests/test_expenses.py`:
- Balances sum to 0; `net_balances` gives at most n-1 lines and settles every balance to 0.
- Classic case: A paid 90 for A, B, C; B paid 30 for A, B, C. Balances: A +50, B -10, C -40, so exactly 2 lines: C pays A 40, B pays A 10. Also assert generally by recomputing balances after applying the lines (all 0).
- State machine: all agree gives agreed; one dispute gives disputed; 48 h gives agreed.

---

## Phase 3 (14:45 - 15:30): Subscriptions + ledger page

### Page `GET /s/{group}`
- Services list: name, total, seats, share, renews day.
- **Add service** form: `money.create_service(...)`.
- Members table per service: name, status badge (pending / active / past_due / canceled), last paid. Polled every 2 s.
- **Join** button per member: `money.subscribe(m, service)`, redirect. Hint text: "Use 4000 0000 0000 0341 to simulate a failing card."
- **Leave** button: `money.cancel`. **Update card** link: `money.portal_url`.
- **Change price** form: `money.change_price`.
- **Fast-forward 1 month** button: `money.advance_clock(31)`.

### Page `GET /ledger`
- Timeline of `ledger.entries()`: time, type, payload summary, Stripe ID linked to `https://dashboard.stripe.com/test/search?query={id}`.
- **Verify** button: `ledger.verify()`, green "Chain intact" or red "Tampered at row N".
- **Tamper (demo)** button: `ledger.tamper(<a middle row>)`.

### Dashboard `GET /`
Three cards (Table, Home, Subscriptions) linking to the demo groups.

### `seed.py`
`python seed.py` resets `app.db` and creates the demo:
- Table group "Friday dinner" with host Omer, restaurant `RESTAURANT_ACCOUNT`, 8 items.
- Home group "Via Roma 12": Omer (no account), Ali (`ALI_ACCOUNT`), Sara (`OWNER_ACCOUNT`, so 2 creditors can receive). 3 agreed expenses + 1 proposed verified + 1 self-reported. Rent weights by room m2.
- Subscription group "Family plans": owner Marco (`OWNER_ACCOUNT`), members Ali, Sara, Luca. Service created at runtime from the page (it needs Stripe).
- Print the URLs of each page.

**Check:** `python seed.py`, then every page loads and the full demo script in the plan works.
