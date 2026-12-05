"""Table mode smoke test without the UI.

    python scripts/smoke_table.py            # new bill + hold URL + 2 diner share URLs
    python scripts/smoke_table.py status 1   # payments for bill 1 (written by webhooks)
    python scripts/smoke_table.py close 1    # capture_remainder: capture rest, IOU for Luca

Needs `stripe listen --forward-to localhost:8000/webhooks/stripe` and the app running,
so webhooks mark the hold authorized and the shares paid. Pay everything with 4242 4242 4242 4242.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import config, db, ledger, money, splits  # noqa: E402

ITEMS = [  # (name, cents, claimers)
    ("Pizza Margherita", 950, ["Ali"]),
    ("Pasta Carbonara", 1200, ["Sara"]),
    ("Bottle of Chianti", 1800, ["Ali", "Sara", "Luca"]),
]
TIP_PCT = 10


def eur(cents: int) -> str:
    return f"EUR {cents / 100:.2f}"


def create() -> None:
    db.init_db()
    group_id = db.execute("INSERT INTO groups (name, type) VALUES ('Smoke dinner', 'table')")
    ids = {}
    for name in ["Omer", "Ali", "Sara", "Luca"]:
        role = "owner" if name == "Omer" else "member"
        ids[name] = db.execute("INSERT INTO members (group_id, name, role) VALUES (?, ?, ?)",
                               (group_id, name, role))
    bill_id = db.execute(
        "INSERT INTO bills (group_id, host_member_id, restaurant_account_id, tip_pct) "
        "VALUES (?, ?, ?, ?)",
        (group_id, ids["Omer"], config.RESTAURANT_ACCOUNT, TIP_PCT),
    )
    for name, cents, claimers in ITEMS:
        item_id = db.execute("INSERT INTO items (bill_id, name, price_cents) VALUES (?, ?, ?)",
                             (bill_id, name, cents))
        for who in claimers:
            db.execute("INSERT INTO claims (item_id, member_id) VALUES (?, ?)", (item_id, ids[who]))
    ledger.append("bill_created", {"bill_id": bill_id, "group_id": group_id, "source": "smoke"})

    shares = splits.split_bill(bill_id)
    print(f"Bill #{bill_id}: total {eur(splits.bill_total(bill_id))} (tip {TIP_PCT}%)")
    for name in ["Ali", "Sara", "Luca"]:
        print(f"  {name:5} owes {eur(shares.get(ids[name], 0))}")

    print("\n1. Host hold (pay first):\n  ", money.start_hold(bill_id))
    for name in ["Ali", "Sara"]:
        print(f"\n2. {name} pays share:\n  ", money.create_share_checkout(bill_id, ids[name]))
    print("\nLuca doesn't pay. When the hold shows 'authorized' and both shares 'paid':")
    print(f"   python scripts/smoke_table.py status {bill_id}")
    print(f"   python scripts/smoke_table.py close {bill_id}")


def status(bill_id: int) -> None:
    bill = db.query_one("SELECT * FROM bills WHERE id = ?", (bill_id,))
    print(f"Bill #{bill_id}: {bill['status']}, hold PI {bill['hold_payment_intent_id']}")
    for p in db.query(
        "SELECT p.*, m.name FROM payments p LEFT JOIN members m ON m.id = p.member_id "
        "WHERE bill_id = ? ORDER BY p.id", (bill_id,)
    ):
        print(f"  {p['kind']:5} {p['name']:5} {eur(p['amount_cents']):>11}  {p['status']:10} "
              f"{p['stripe_payment_intent_id'] or ''}")


def close(bill_id: int) -> None:
    result = money.capture_remainder(bill_id)
    print(f"Captured {eur(result['captured_cents'])} on the host's hold")
    for iou in result["ious"]:
        print(f"  IOU: member {iou['debtor']} owes host {iou['creditor']} {eur(iou['amount_cents'])}")
    print("Ledger chain intact:", ledger.verify())


if __name__ == "__main__":
    args = sys.argv[1:]
    if not args:
        create()
    elif args[0] in ("status", "close") and len(args) == 2:
        {"status": status, "close": close}[args[0]](int(args[1]))
    else:
        sys.exit(__doc__)
