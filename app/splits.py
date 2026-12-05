"""Split algorithms (Emre). Omer's money engine calls split_bill / split_expense / net_balances.

All amounts are integer cents. Every split goes through largest_remainder so shares sum exactly.
"""
import math
from collections import defaultdict

from app import db


def largest_remainder(weights: dict[int, float], total_cents: int) -> dict[int, int]:
    """Split total_cents in proportion to weights. Floor each share, then hand the leftover
    cents one by one to the largest fractional parts (tie-break: lower id)."""
    weight_sum = sum(weights.values())
    if not weights or weight_sum <= 0:
        return {}
    exact = {k: total_cents * w / weight_sum for k, w in weights.items()}
    shares = {k: math.floor(v) for k, v in exact.items()}
    leftover = total_cents - sum(shares.values())
    order = sorted(exact, key=lambda k: (-(exact[k] - shares[k]), k))
    for k in order[:leftover]:
        shares[k] += 1
    return shares


# ---------------------------------------------------------------- Table

def _bill(bill_id) -> dict:
    bill = db.query_one("SELECT * FROM bills WHERE id = ?", (bill_id,))
    if bill is None:
        raise ValueError(f"bill {bill_id} not found")
    return bill


def _tip(subtotal_cents: int, tip_pct: int) -> int:
    return round(subtotal_cents * (tip_pct or 0) / 100)


def bill_subtotal(bill_id) -> int:
    row = db.query_one("SELECT COALESCE(SUM(price_cents), 0) AS s FROM items WHERE bill_id = ?", (bill_id,))
    return row["s"]


def bill_total(bill_id) -> int:
    subtotal = bill_subtotal(bill_id)
    return subtotal + _tip(subtotal, _bill(bill_id)["tip_pct"])


def _claims_by_item(bill_id) -> dict[int, list[int]]:
    rows = db.query(
        "SELECT c.item_id, c.member_id FROM claims c JOIN items i ON i.id = c.item_id "
        "WHERE i.bill_id = ? ORDER BY c.member_id",
        (bill_id,),
    )
    claims = defaultdict(list)
    for r in rows:
        claims[r["item_id"]].append(r["member_id"])
    return claims


def member_subtotals(bill_id) -> dict[int, float]:
    """For each claimed item, price / number_of_claimers is added to each claimer."""
    prices = {i["id"]: i["price_cents"] for i in db.query("SELECT id, price_cents FROM items WHERE bill_id = ?", (bill_id,))}
    totals: dict[int, float] = defaultdict(float)
    for item_id, members in _claims_by_item(bill_id).items():
        for m in members:
            totals[m] += prices[item_id] / len(members)
    return dict(totals)


def split_bill(bill_id) -> dict[int, int]:
    """member_id -> cents for claimed items plus a proportional tip.
    Sum == claimed_subtotal + round(claimed_subtotal * tip_pct / 100)."""
    bill = _bill(bill_id)
    subs = member_subtotals(bill_id)
    claimed_items = _claims_by_item(bill_id).keys()
    if not claimed_items:
        return {}
    placeholders = ",".join("?" * len(claimed_items))
    claimed_subtotal = db.query_one(
        f"SELECT SUM(price_cents) AS s FROM items WHERE id IN ({placeholders})", tuple(claimed_items)
    )["s"]
    claimed_tip = _tip(claimed_subtotal, bill["tip_pct"])
    items_part = largest_remainder(subs, claimed_subtotal)
    tip_part = largest_remainder(subs, claimed_tip)
    return {m: items_part[m] + tip_part.get(m, 0) for m in items_part}


def unclaimed_items(bill_id) -> list[dict]:
    return db.query(
        "SELECT * FROM items WHERE bill_id = ? AND id NOT IN (SELECT item_id FROM claims) ORDER BY id",
        (bill_id,),
    )


def split_leftovers_evenly(bill_id) -> None:
    """Unclaimed Detective: give every unclaimed item to all members who have claimed anything.
    If nobody has claimed anything yet, give them to every member of the bill's group."""
    claimers = sorted({m for ms in _claims_by_item(bill_id).values() for m in ms})
    if not claimers:
        group_id = _bill(bill_id)["group_id"]
        claimers = [m["id"] for m in db.query("SELECT id FROM members WHERE group_id = ? ORDER BY id", (group_id,))]
    for item in unclaimed_items(bill_id):
        for m in claimers:
            db.execute("INSERT OR IGNORE INTO claims (item_id, member_id) VALUES (?, ?)", (item["id"], m))
