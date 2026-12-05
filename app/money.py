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


def _stamp(created_at) -> str:
    """Compact created_at for idempotency keys.

    Our ids restart at 1 whenever app.db is reset (seed.py), but Stripe remembers a key for
    24 h, so a bare `hold-1` would return yesterday's session. The row's creation time keeps
    each key unique per database.
    """
    return "".join(ch for ch in str(created_at or "") if ch.isdigit())


def _bill(bill_id: int) -> dict:
    bill = db.query_one(
        "SELECT b.*, g.created_at AS group_created_at FROM bills b "
        "JOIN groups g ON g.id = b.group_id WHERE b.id = ?",
        (bill_id,),
    )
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
        idempotency_key=f"hold-{bill_id}-{_stamp(bill['group_created_at'])}",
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
        idempotency_key=f"share-{bill_id}-{member_id}-{amount}-{_stamp(bill['group_created_at'])}",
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
                                     idempotency_key=f"capture-{hold_pi}")
    else:
        stripe.PaymentIntent.cancel(hold_pi, idempotency_key=f"release-{hold_pi}")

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


# --------------------------------------------------------------------------- Home


def _member(member_id: int) -> dict:
    member = db.query_one("SELECT * FROM members WHERE id = ?", (member_id,))
    if member is None:
        raise ValueError(f"Member {member_id} not found")
    return member


def create_house_purchase_checkout(group_id: int, member_id: int, description: str,
                                   amount_cents: int) -> str:
    """"Buy for the house": a normal payment to the platform that becomes a Verified expense.

    The expense starts as proposed; the webhook stores the PaymentIntent once it's paid.
    Returns the Checkout URL.
    """
    if amount_cents <= 0:
        raise ValueError("Amount must be more than EUR 0.00")
    _member(member_id)
    expense_id = db.execute(
        "INSERT INTO expenses (group_id, paid_by_member_id, description, amount_cents, source, status) "
        "VALUES (?, ?, ?, ?, 'verified', 'proposed')",
        (group_id, member_id, description, amount_cents),
    )
    created_at = db.query_one("SELECT created_at FROM expenses WHERE id = ?", (expense_id,))["created_at"]
    metadata = _md(kind="house_purchase", group_id=group_id, expense_id=expense_id,
                   member_id=member_id)
    session = stripe.checkout.Session.create(
        mode="payment",
        line_items=[_line_item(description, amount_cents)],
        payment_intent_data={"metadata": metadata},
        metadata=metadata,
        success_url=f"{BASE_URL}/h/{group_id}?bought=1",
        cancel_url=f"{BASE_URL}/h/{group_id}",
        idempotency_key=f"house-{expense_id}-{_stamp(created_at)}",
    )
    return session.url


def settle(group_id: int) -> int:
    """Net the group's agreed expenses into at most n-1 payments; one Checkout per payment.

    A creditor without a connected account can't receive a Transfer, so that line is an IOU.
    Returns the settlement id.
    """
    expense_ids = [r["id"] for r in db.query(
        "SELECT id FROM expenses WHERE group_id = ? AND status IN ('agreed', 'resolved')",
        (group_id,),
    )]
    lines = [line for line in splits.net_balances(group_id) if line[2] > 0]
    if not lines:
        raise ValueError("Nothing to settle: everyone is even")

    settlement_id = db.execute("INSERT INTO settlements (group_id) VALUES (?)", (group_id,))
    transfer_group = f"settlement-{settlement_id}"
    stamp = _stamp(db.query_one("SELECT created_at FROM settlements WHERE id = ?",
                                (settlement_id,))["created_at"])
    summary = []
    for from_member, to_member, cents in lines:
        line_id = db.execute(
            "INSERT INTO settlement_lines (settlement_id, from_member_id, to_member_id, amount_cents) "
            "VALUES (?, ?, ?, ?)",
            (settlement_id, from_member, to_member, cents),
        )
        creditor = _member(to_member)
        summary.append({"line_id": line_id, "from": from_member, "to": to_member, "amount_cents": cents})
        if not creditor["connect_account_id"]:
            db.execute("UPDATE settlement_lines SET status = 'iou' WHERE id = ?", (line_id,))
            ledger.append("iou", {"settlement_id": settlement_id, "line_id": line_id,
                                  "debtor": from_member, "creditor": to_member, "amount_cents": cents})
            continue

        metadata = _md(kind="settlement", group_id=group_id, settlement_id=settlement_id,
                       line_id=line_id, member_id=from_member)
        session = stripe.checkout.Session.create(
            mode="payment",
            line_items=[_line_item(f"Settle up: pay {creditor['name']}", cents)],
            payment_intent_data={"transfer_group": transfer_group, "metadata": metadata},
            metadata=metadata,
            success_url=f"{BASE_URL}/h/{group_id}?settled=1",
            cancel_url=f"{BASE_URL}/h/{group_id}",
            idempotency_key=f"settle-{line_id}-{stamp}",
        )
        db.execute("UPDATE settlement_lines SET checkout_url = ? WHERE id = ?", (session.url, line_id))

    if expense_ids:
        marks = ",".join("?" * len(expense_ids))
        db.execute(f"UPDATE expenses SET status = 'settled' WHERE id IN ({marks})", tuple(expense_ids))
    ledger.append("settlement_created", {"settlement_id": settlement_id, "group_id": group_id,
                                         "lines": summary, "expense_ids": expense_ids})
    finish_settlement_if_done(settlement_id)
    return settlement_id


def finish_settlement_if_done(settlement_id: int) -> None:
    """Mark the settlement done once every line is transferred or an IOU."""
    open_lines = db.query_one(
        "SELECT COUNT(*) AS n FROM settlement_lines "
        "WHERE settlement_id = ? AND status NOT IN ('transferred', 'iou')",
        (settlement_id,),
    )
    if open_lines["n"] == 0:
        db.execute("UPDATE settlements SET status = 'done' WHERE id = ?", (settlement_id,))


def transfer_settlement_line(line_id: int, payment_intent_id: str) -> str:
    """Pay the creditor out of the debtor's collected payment. Returns the Transfer id.

    source_transaction ties the Transfer to that charge, so it works while funds are still pending.
    """
    line = db.query_one("SELECT * FROM settlement_lines WHERE id = ?", (line_id,))
    if line["stripe_transfer_id"]:
        return line["stripe_transfer_id"]
    creditor = _member(line["to_member_id"])
    pi = stripe.PaymentIntent.retrieve(payment_intent_id)
    transfer = stripe.Transfer.create(
        amount=line["amount_cents"],
        currency=CURRENCY,
        destination=creditor["connect_account_id"],
        transfer_group=f"settlement-{line['settlement_id']}",
        source_transaction=pi.latest_charge,
        metadata=_md(kind="settlement", settlement_id=line["settlement_id"], line_id=line_id,
                     member_id=line["to_member_id"]),
        idempotency_key=f"transfer-{line_id}-{payment_intent_id}",
    )
    db.execute("UPDATE settlement_lines SET status = 'transferred', stripe_transfer_id = ? WHERE id = ?",
               (transfer.id, line_id))
    ledger.append("transfer_sent", {"settlement_id": line["settlement_id"], "line_id": line_id,
                                    "to_member": line["to_member_id"],
                                    "amount_cents": line["amount_cents"]},
                  stripe_id=transfer.id)
    finish_settlement_if_done(line["settlement_id"])
    return transfer.id
