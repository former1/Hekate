"""Money engine: every Stripe call the pages make goes through here.

Pages call these; only app/webhooks.py marks things paid / captured / failed.
All amounts are integer euro cents.
"""
import stripe

from app import config, db, ledger, splits
from app.config import BASE_URL, CURRENCY


def _md(**values) -> dict[str, str]:
    """Stripe metadata: string values, drop Nones."""
    return {k: str(v) for k, v in values.items() if v is not None}


def _bill(bill_id: int) -> dict:
    bill = db.query_one("SELECT * FROM bills WHERE id = ?", (bill_id,))
    if bill is None:
        raise ValueError(f"Bill {bill_id} not found")
    return bill


def _line_item(name: str, amount_cents: int) -> dict:
    return {
        "price_data": {
            "currency": CURRENCY,
            "product_data": {"name": name},
            "unit_amount": amount_cents,
        },
        "quantity": 1,
    }


def _record_payment(bill_id, member_id, kind, amount_cents, session_id) -> None:
    """Insert a pending payments row once per Checkout Session (idempotent replays reuse the session)."""
    if db.query_one("SELECT id FROM payments WHERE checkout_session_id = ?", (session_id,)):
        return
    db.execute(
        "INSERT INTO payments (bill_id, member_id, kind, amount_cents, checkout_session_id, status) "
        "VALUES (?, ?, ?, ?, ?, 'pending')",
        (bill_id, member_id, kind, amount_cents, session_id),
    )


# --------------------------------------------------------------------------- Table


def start_hold(bill_id: int) -> str:
    """Host's card guarantees the full bill: manual-capture Checkout to the restaurant. Returns the URL."""
    bill = _bill(bill_id)
    if bill["status"] != "open":
        raise ValueError(f"Bill {bill_id} is already {bill['status']}")
    total = splits.bill_total(bill_id)
    if total <= 0:
        raise ValueError("Bill total is 0: add items first")

    metadata = _md(kind="table_hold", group_id=bill["group_id"], bill_id=bill_id,
                   member_id=bill["host_member_id"])
    session = stripe.checkout.Session.create(
        mode="payment",
        line_items=[_line_item(f"Table Guarantee (hold), Bill #{bill_id}", total)],
        payment_intent_data={
            "capture_method": "manual",
            "transfer_data": {"destination": bill["restaurant_account_id"]},
            "metadata": metadata,
        },
        metadata=metadata,
        success_url=f"{BASE_URL}/t/{bill_id}/host?held=1",
        cancel_url=f"{BASE_URL}/t/{bill_id}/host",
        idempotency_key=f"hold-{bill_id}",
    )
    _record_payment(bill_id, bill["host_member_id"], "hold", total, session.id)
    return session.url


def create_share_checkout(bill_id: int, member_id: int) -> str:
    """One diner pays their share straight to the restaurant. Returns the Checkout URL."""
    bill = _bill(bill_id)
    if bill["status"] == "closed":
        raise ValueError(f"Bill {bill_id} is closed")
    amount = splits.split_bill(bill_id).get(member_id, 0)
    if amount <= 0:
        raise ValueError("Your share is EUR 0.00: claim an item first")

    metadata = _md(kind="table_share", group_id=bill["group_id"], bill_id=bill_id,
                   member_id=member_id)
    session = stripe.checkout.Session.create(
        mode="payment",
        line_items=[_line_item(f"Your share, Bill #{bill_id}", amount)],
        payment_intent_data={
            "transfer_data": {"destination": bill["restaurant_account_id"]},
            "metadata": metadata,
        },
        metadata=metadata,
        success_url=f"{BASE_URL}/t/{bill_id}?m={member_id}&paid=1",
        cancel_url=f"{BASE_URL}/t/{bill_id}?m={member_id}",
        idempotency_key=f"share-{bill_id}-{member_id}-{amount}",
    )
    _record_payment(bill_id, member_id, "share", amount, session.id)
    return session.url


def capture_remainder(bill_id: int) -> dict:
    """Close the bill: capture (total - paid by diners) on the host's hold, log IOUs for unpaid diners.

    Returns {"captured_cents": int, "ious": [{"debtor", "creditor", "amount_cents"}, ...]}.
    """
    bill = _bill(bill_id)
    if bill["status"] == "closed":
        raise ValueError(f"Bill {bill_id} is already closed")
    hold_pi = bill["hold_payment_intent_id"]
    if not hold_pi:
        raise ValueError("No authorized hold yet: the host must hold the bill first")

    total = splits.bill_total(bill_id)
    paid_rows = db.query(
        "SELECT member_id, SUM(amount_cents) AS cents FROM payments "
        "WHERE bill_id = ? AND kind = 'share' AND status = 'paid' GROUP BY member_id",
        (bill_id,),
    )
    paid_by = {r["member_id"]: r["cents"] for r in paid_rows}
    paid = sum(paid_by.values())
    remainder = max(total - paid, 0)

    if remainder > 0:
        # One capture only; Stripe releases the rest of the authorization automatically.
        stripe.PaymentIntent.capture(hold_pi, amount_to_capture=remainder,
                                     idempotency_key=f"capture-{bill_id}")
    else:
        stripe.PaymentIntent.cancel(hold_pi, idempotency_key=f"release-{bill_id}")

    # The host covered everyone who didn't pay (in full or after their claims grew).
    host = bill["host_member_id"]
    ious = []
    for member_id, share in splits.split_bill(bill_id).items():
        owed = share - paid_by.get(member_id, 0)
        if member_id == host or owed <= 0:
            continue
        iou = {"bill_id": bill_id, "debtor": member_id, "creditor": host, "amount_cents": owed}
        ledger.append("iou", iou)
        ious.append(iou)

    db.execute("UPDATE bills SET status = 'closed' WHERE id = ?", (bill_id,))
    ledger.append(
        "bill_closed",
        {"bill_id": bill_id, "total_cents": total, "paid_by_diners_cents": paid,
         "captured_cents": remainder, "iou_count": len(ious)},
        stripe_id=hold_pi,
    )
    return {"captured_cents": remainder, "ious": ious}
