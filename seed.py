"""Reset app.db and create the demo data. Run: python seed.py"""
import os
from pathlib import Path

from dotenv import dotenv_values, load_dotenv

ROOT = Path(__file__).resolve().parent
load_dotenv(ROOT / ".env")
# Connected-account IDs are shared, non-secret sandbox objects; fall back to .env.example if .env lacks them.
_example = dotenv_values(ROOT / ".env.example")


def env(name: str) -> str:
    value = os.getenv(name) or _example.get(name) or ""
    if not value or value.endswith("..."):
        print(f"warning: {name} is not set")
    return value


from app import db  # noqa: E402
from app.receipts import SAMPLE_RECEIPT  # noqa: E402

BASE_URL = (os.getenv("BASE_URL") or "http://localhost:8000").rstrip("/")
RESTAURANT_ACCOUNT = env("RESTAURANT_ACCOUNT")
ALI_ACCOUNT = env("ALI_ACCOUNT")
OWNER_ACCOUNT = env("OWNER_ACCOUNT")


def log(entry_type: str, payload: dict) -> None:
    try:
        from app import ledger
        ledger.append(entry_type, payload)
    except ImportError:
        pass


def group(name: str, type_: str) -> int:
    return db.execute("INSERT INTO groups (name, type) VALUES (?, ?)", (name, type_))


def member(group_id: int, name: str, role: str = "member", account: str | None = None) -> int:
    email = f"{name.lower()}@example.com"
    return db.execute(
        "INSERT INTO members (group_id, name, email, role, connect_account_id) VALUES (?, ?, ?, ?, ?)",
        (group_id, name, email, role, account or None),
    )


def expense(group_id, paid_by, description, cents, category="general", split_rule="equal",
            source="self_reported", status="agreed") -> int:
    eid = db.execute(
        "INSERT INTO expenses (group_id, paid_by_member_id, description, amount_cents, category, split_rule, "
        "source, status) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (group_id, paid_by, description, cents, category, split_rule, source, status),
    )
    log("expense_proposed", {"group_id": group_id, "expense_id": eid, "paid_by": paid_by, "description": description,
                             "amount_cents": cents, "category": category, "split_rule": split_rule, "source": source})
    if status == "agreed":
        log("expense_agreed", {"expense_id": eid, "reason": "seed"})
    return eid


def main() -> None:
    for suffix in ("", "-wal", "-shm"):
        Path(f"{db.DB_PATH}{suffix}").unlink(missing_ok=True)
    db.init_db()

    # Table: Friday dinner
    t = group("Friday dinner", "table")
    host = member(t, "Omer", "owner")
    bill = db.execute(
        "INSERT INTO bills (group_id, host_member_id, restaurant_account_id, tip_pct) VALUES (?, ?, ?, 10)",
        (t, host, RESTAURANT_ACCOUNT),
    )
    for item in SAMPLE_RECEIPT:
        db.execute("INSERT INTO items (bill_id, name, price_cents) VALUES (?, ?, ?)",
                   (bill, item["name"], item["price_cents"]))
    log("bill_created", {"group_id": t, "bill_id": bill, "host_member_id": host, "tip_pct": 10,
                         "items": SAMPLE_RECEIPT, "source": "seed"})

    # Home: Via Roma 12 (Ali and Sara have connected accounts, so both can receive transfers)
    h = group("Via Roma 12", "home")
    omer = member(h, "Omer", "owner")
    ali = member(h, "Ali", account=ALI_ACCOUNT)
    sara = member(h, "Sara", account=OWNER_ACCOUNT)
    for m, m2 in ((omer, 18), (ali, 12), (sara, 15)):  # rent by room size
        db.execute("INSERT INTO split_weights (group_id, category, member_id, weight) VALUES (?, 'rent', ?, ?)",
                   (h, m, m2))
    expense(h, sara, "December rent", 120000, category="rent", split_rule="weights")
    expense(h, ali, "IKEA sofa", 54000)
    expense(h, omer, "Internet (December)", 3000)
    expense(h, ali, "Cleaning supplies", 2340, category="house", source="verified", status="proposed")
    expense(h, omer, "Pizza night", 4200, status="proposed")

    # Subscriptions: Family plans (the service itself is created from the page, since it needs Stripe)
    s = group("Family plans", "subscription")
    member(s, "Marco", "owner", account=OWNER_ACCOUNT)
    for name in ("Ali", "Sara", "Luca"):
        member(s, name)
    log("demo_seeded", {"table_group": t, "bill_id": bill, "home_group": h, "subscription_group": s})

    print("Seeded app.db")
    print(f"  Dashboard      {BASE_URL}/")
    print(f"  Table host     {BASE_URL}/t/{bill}/host")
    print(f"  Table guests   {BASE_URL}/t/{bill}")
    print(f"  Home           {BASE_URL}/h/{h}")
    print(f"  Subscriptions  {BASE_URL}/s/{s}")
    print(f"  Ledger         {BASE_URL}/ledger")


if __name__ == "__main__":
    main()
