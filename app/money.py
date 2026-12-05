"""Money engine: every Stripe call the pages make goes through here.

Pages call these; only app/webhooks.py marks things paid / captured / failed.
All amounts are integer euro cents.
"""
import calendar
import time
from datetime import datetime, timezone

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
        # Only a finished payout setup can receive the Transfer; anything else is an IOU.
        if payout_status(to_member) != "ready":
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


# --------------------------------------------------------------------------- Subscriptions

# Test clocks hold a few customers each. When the shared clock is full we make another and
# remember it here, so advance_clock() moves every clock the demo customers live on.
_extra_clocks: list[str] = []


def _service(service_id: int) -> dict:
    svc = db.query_one(
        "SELECT s.*, g.created_at AS group_created_at FROM services s "
        "JOIN groups g ON g.id = s.group_id WHERE s.id = ?",
        (service_id,),
    )
    if svc is None:
        raise ValueError(f"Service {service_id} not found")
    return svc


def create_service(group_id: int, owner_member_id: int, name: str, total_cents: int,
                   seats: int, renews_day: int) -> int:
    """One Product + monthly Price per service; the Price is one seat's share. Returns service id.

    share = total // seats; the owner absorbs the leftover cents and isn't charged.
    """
    if seats < 2 or total_cents <= 0:
        raise ValueError("A shared plan needs a price and at least 2 seats")
    share = total_cents // seats
    service_id = db.execute(
        "INSERT INTO services (group_id, owner_member_id, name, total_cents, seats, renews_day, share_cents) "
        "VALUES (?, ?, ?, ?, ?, ?, ?)",
        (group_id, owner_member_id, name, total_cents, seats, renews_day, share),
    )
    stamp = _stamp(_service(service_id)["group_created_at"])
    metadata = _md(kind="service", group_id=group_id, service_id=service_id, member_id=owner_member_id)
    product = stripe.Product.create(name=f"{name} share", metadata=metadata,
                                    idempotency_key=f"product-{service_id}-{stamp}")
    price = stripe.Price.create(product=product.id, unit_amount=share, currency=CURRENCY,
                                recurring={"interval": "month"}, metadata=metadata,
                                idempotency_key=f"price-{service_id}-{share}-{stamp}")
    db.execute("UPDATE services SET stripe_product_id = ?, stripe_price_id = ? WHERE id = ?",
               (product.id, price.id, service_id))
    ledger.append("service_created",
                  {"service_id": service_id, "group_id": group_id, "name": name, "total_cents": total_cents,
                   "seats": seats, "share_cents": share, "renews_day": renews_day},
                  stripe_id=price.id)
    return service_id


def _ensure_customer(member: dict) -> str:
    """The member's Stripe Customer, created on a test clock so the demo can fast-forward billing."""
    if member["customer_id"]:
        return member["customer_id"]
    clock = _extra_clocks[-1] if _extra_clocks else config.TEST_CLOCK
    params = {"name": member["name"], "email": member["email"],
              "metadata": _md(member_id=member["id"], group_id=member["group_id"])}
    try:
        customer = stripe.Customer.create(test_clock=clock, **params)
    except stripe.InvalidRequestError as exc:
        if getattr(exc, "code", None) != "test_clocks_customer_limit_reached":
            raise
        base = stripe.test_helpers.TestClock.retrieve(clock).frozen_time
        new_clock = stripe.test_helpers.TestClock.create(frozen_time=base, name="Shared Costs demo")
        _extra_clocks.append(new_clock.id)
        customer = stripe.Customer.create(test_clock=new_clock.id, **params)
    db.execute("UPDATE members SET customer_id = ? WHERE id = ?", (customer.id, member["id"]))
    return customer.id


def _billing_anchor(now_ts: int, renews_day: int) -> int:
    """Next moment after now_ts that is 3 days before a renewal on `renews_day` (00:00 UTC)."""
    now = datetime.fromtimestamp(now_ts, timezone.utc)
    year, month = now.year, now.month
    for _ in range(3):
        day = min(renews_day, calendar.monthrange(year, month)[1])
        anchor = int(datetime(year, month, day, tzinfo=timezone.utc).timestamp()) - 3 * 86400
        if anchor > now_ts + 3600:  # Stripe needs the anchor in the future
            return anchor
        year, month = (year + 1, 1) if month == 12 else (year, month + 1)
    raise ValueError("Couldn't compute a billing date")


def subscribe(member_id: int, service_id: int) -> str:
    """Checkout (mode=subscription) for one member's share, paid to the owner. Returns the URL."""
    svc = _service(service_id)
    member = _member(member_id)
    if member_id == svc["owner_member_id"]:
        raise ValueError("The owner pays the plan and isn't charged a share")
    owner = _member(svc["owner_member_id"])
    if not owner["connect_account_id"]:
        raise ValueError(f"{owner['name']} has no Stripe account to receive the shares")
    existing = db.query_one(
        "SELECT * FROM member_subscriptions WHERE service_id = ? AND member_id = ?", (service_id, member_id))
    if existing and existing["stripe_subscription_id"] and existing["status"] != "canceled":
        raise ValueError(f"{member['name']} has already joined {svc['name']}")

    customer_id = _ensure_customer(member)
    clock_id = stripe.Customer.retrieve(customer_id).test_clock
    # A test-clock customer lives in the clock's time, so the anchor is measured from there.
    now_ts = stripe.test_helpers.TestClock.retrieve(clock_id).frozen_time if clock_id else time.time()
    anchor = _billing_anchor(int(now_ts), svc["renews_day"])

    metadata = _md(kind="subscription", group_id=svc["group_id"], service_id=service_id, member_id=member_id)
    session = stripe.checkout.Session.create(
        mode="subscription",
        customer=customer_id,
        line_items=[{"price": svc["stripe_price_id"], "quantity": 1}],
        subscription_data={
            "transfer_data": {"destination": owner["connect_account_id"]},
            "billing_cycle_anchor": anchor,
            "proration_behavior": "create_prorations",
            "metadata": metadata,
        },
        metadata=metadata,
        success_url=f"{BASE_URL}/s/{svc['group_id']}?joined=1",
        cancel_url=f"{BASE_URL}/s/{svc['group_id']}",
        # Same member, same price, same minute: a double click reuses the session.
        idempotency_key=f"sub-{service_id}-{member_id}-{svc['stripe_price_id']}-{int(time.time() // 60)}",
    )
    db.execute(
        "INSERT INTO member_subscriptions (service_id, member_id, share_cents, status) VALUES (?, ?, ?, 'pending') "
        "ON CONFLICT(service_id, member_id) DO UPDATE SET share_cents = excluded.share_cents, "
        "status = 'pending', stripe_subscription_id = NULL",
        (service_id, member_id, svc["share_cents"]),
    )
    return session.url


def cancel(member_id: int, service_id: int) -> None:
    """Leave a plan. Stripe prorates; the webhook marks the row canceled."""
    row = db.query_one(
        "SELECT * FROM member_subscriptions WHERE service_id = ? AND member_id = ?", (service_id, member_id))
    if row is None:
        raise ValueError("Not subscribed")
    if not row["stripe_subscription_id"]:
        # Never got past Checkout, so there's nothing in Stripe to cancel.
        db.execute("UPDATE member_subscriptions SET status = 'canceled' WHERE id = ?", (row["id"],))
        return
    stripe.Subscription.cancel(row["stripe_subscription_id"], prorate=True,
                               idempotency_key=f"cancel-{row['stripe_subscription_id']}")


def change_price(service_id: int, new_total_cents: int) -> None:
    """New monthly Price for everyone, from the next invoice on (no proration)."""
    svc = _service(service_id)
    if new_total_cents <= 0:
        raise ValueError("Price must be more than EUR 0.00")
    share = new_total_cents // svc["seats"]
    price = stripe.Price.create(
        product=svc["stripe_product_id"], unit_amount=share, currency=CURRENCY,
        recurring={"interval": "month"},
        metadata=_md(kind="service", group_id=svc["group_id"], service_id=service_id),
        idempotency_key=f"price-{service_id}-{share}-{_stamp(svc['group_created_at'])}",
    )
    for row in db.query(
        "SELECT * FROM member_subscriptions WHERE service_id = ? AND status IN ('active', 'past_due') "
        "AND stripe_subscription_id IS NOT NULL", (service_id,)
    ):
        sub = stripe.Subscription.retrieve(row["stripe_subscription_id"])
        item_id = sub["items"]["data"][0]["id"]
        stripe.Subscription.modify(row["stripe_subscription_id"],
                                   items=[{"id": item_id, "price": price.id}],
                                   proration_behavior="none")
        db.execute("UPDATE member_subscriptions SET share_cents = ? WHERE id = ?", (share, row["id"]))
    db.execute("UPDATE services SET total_cents = ?, share_cents = ?, stripe_price_id = ? WHERE id = ?",
               (new_total_cents, share, price.id, service_id))
    ledger.append("price_changed",
                  {"service_id": service_id, "old_total_cents": svc["total_cents"],
                   "new_total_cents": new_total_cents, "share_cents": share},
                  stripe_id=price.id)


def advance_clock(days: int = 31) -> None:
    """DEMO: move the test clock(s) forward so renewals happen now. Waits until Stripe is done."""
    for clock_id in [config.TEST_CLOCK, *_extra_clocks]:
        clock = stripe.test_helpers.TestClock.retrieve(clock_id)
        target = clock.frozen_time + days * 86400
        stripe.test_helpers.TestClock.advance(clock_id, frozen_time=target)
        for _ in range(60):
            clock = stripe.test_helpers.TestClock.retrieve(clock_id)
            if clock.status == "ready":
                break
            time.sleep(1)
        else:
            raise TimeoutError(f"Test clock {clock_id} is still advancing; try again in a minute")
        ledger.append("clock_advanced", {"days": days, "frozen_time": target}, stripe_id=clock_id)


def portal_url(member_id: int) -> str:
    """Stripe's customer portal, where a member updates their card."""
    member = _member(member_id)
    if not member["customer_id"]:
        raise ValueError(f"{member['name']} hasn't joined a plan yet")
    session = stripe.billing_portal.Session.create(customer=member["customer_id"],
                                                   return_url=f"{BASE_URL}/s/{member['group_id']}")
    return session.url


# --------------------------------------------------------------------------- Payouts (Stripe Connect onboarding)

# The demo's connected accounts are Accounts v2 (Express dashboard, Italy, "recipient" so they can
# receive Transfers). New ones are created the same way, through the v2 API on a StripeClient.
_stripe_client: stripe.StripeClient | None = None


def _v2() -> stripe.StripeClient:
    global _stripe_client
    if _stripe_client is None:
        _stripe_client = stripe.StripeClient(config.STRIPE_SECRET_KEY)
    return _stripe_client


def _group_created(group_id: int) -> str:
    row = db.query_one("SELECT created_at FROM groups WHERE id = ?", (group_id,))
    return row["created_at"] if row else ""


def _member_page(member: dict) -> str:
    """Where a member lands after onboarding: their group's page, acting as them."""
    group = db.query_one("SELECT type FROM groups WHERE id = ?", (member["group_id"],))
    prefix = {"home": "h", "subscription": "s", "table": "t"}.get(group["type"] if group else "", "h")
    if prefix == "t":
        return f"{BASE_URL}/"
    return f"{BASE_URL}/{prefix}/{member['group_id']}?m={member['id']}"


def payout_onboarding_url(member_id: int) -> str:
    """Stripe-hosted form where a member connects a bank account so they can receive money.

    Creates their connected account on first use. Returns the onboarding URL (valid a few minutes;
    opening /payouts/{id} again makes a fresh one).
    """
    member = _member(member_id)
    account_id = member["connect_account_id"]
    if not account_id:
        account = _v2().v2.core.accounts.create(
            params={
                "contact_email": member["email"] or f"member{member_id}@example.com",
                "display_name": member["name"],
                "dashboard": "express",
                "identity": {"country": "it"},
                "defaults": {
                    "currency": CURRENCY,
                    "responsibilities": {"fees_collector": "application", "losses_collector": "application"},
                },
                "configuration": {"recipient": {"capabilities": {
                    "stripe_balance": {"stripe_transfers": {"requested": True}}}}},
                "metadata": _md(member_id=member_id, group_id=member["group_id"]),
            },
            options={"idempotency_key": f"account-{member_id}-{_stamp(_group_created(member['group_id']))}"},
        )
        account_id = account.id
        db.execute("UPDATE members SET connect_account_id = ? WHERE id = ?", (account_id, member_id))
        ledger.append("payouts_started", {"member_id": member_id}, stripe_id=account_id)

    link = _v2().v2.core.account_links.create(params={
        "account": account_id,
        "use_case": {"type": "account_onboarding", "account_onboarding": {
            "collection_options": {"fields": "currently_due"},
            "refresh_url": f"{BASE_URL}/payouts/{member_id}",
            "return_url": f"{BASE_URL}/payouts/{member_id}/done",
        }},
    })
    return link.url


def payout_status(member_id: int) -> str:
    """'none' (no account), 'pending' (onboarding not finished) or 'ready' (can receive Transfers)."""
    member = _member(member_id)
    if not member["connect_account_id"]:
        return "none"
    try:
        account = _v2().v2.core.accounts.retrieve(member["connect_account_id"],
                                                  params={"include": ["configuration.recipient"]})
        caps = account.to_dict()["configuration"]["recipient"]["capabilities"]
        status = caps["stripe_balance"]["stripe_transfers"]["status"]
    except (stripe.StripeError, KeyError, TypeError):
        return "pending"
    return "ready" if status == "active" else "pending"


def payout_return_url(member_id: int) -> str:
    """After the Stripe form: log it once ready, and send the member back to their group page."""
    member = _member(member_id)
    if payout_status(member_id) == "ready":
        ledger.append("payouts_ready", {"member_id": member_id}, stripe_id=member["connect_account_id"])
    return _member_page(member)


# --------------------------------------------------------------------------- Group order


def create_order_checkout(person_id: int) -> str:
    """One person pays for their own dishes straight to the restaurant. Returns the Checkout URL.

    The picks are already saved (order_picks); the amount is recomputed here from the menu,
    never taken from the page.
    """
    person = db.query_one(
        "SELECT p.*, o.status AS order_status, o.restaurant_account_id, o.title, o.created_at AS order_created_at "
        "FROM order_people p JOIN orders o ON o.id = p.order_id WHERE p.id = ?", (person_id,))
    if person is None:
        raise ValueError(f"Person {person_id} not found")
    if person["order_status"] != "open":
        raise ValueError("This order is closed: ask the organiser")
    if person["status"] in ("paid", "picked_up"):
        raise ValueError("You have already paid")
    picks = db.query(
        "SELECT m.id, m.name, m.price_cents, k.qty FROM order_picks k JOIN order_menu m ON m.id = k.menu_item_id "
        "WHERE k.person_id = ? ORDER BY m.id", (person_id,))
    amount = sum(p["price_cents"] * p["qty"] for p in picks)
    if amount <= 0:
        raise ValueError("Pick at least one dish first")

    order_id = person["order_id"]
    metadata = _md(kind="order", order_id=order_id, person_id=person_id)
    line_items = [{**_line_item(p["name"], p["price_cents"]), "quantity": p["qty"]} for p in picks]
    picks_sig = "_".join(f"{p['id']}x{p['qty']}" for p in picks)
    session = stripe.checkout.Session.create(
        mode="payment",
        line_items=line_items,
        payment_intent_data={
            "transfer_data": {"destination": person["restaurant_account_id"]},
            "metadata": metadata,
            "description": f"{person['title']}: {person['name']}",
        },
        metadata=metadata,
        success_url=f"{BASE_URL}/o/{order_id}?p={person_id}&paid=1",
        cancel_url=f"{BASE_URL}/o/{order_id}?p={person_id}",
        idempotency_key=f"order-{order_id}-{person_id}-{picks_sig}-{_stamp(person['order_created_at'])}",
    )
    db.execute("UPDATE order_people SET amount_cents = ?, checkout_session_id = ?, status = 'paying' "
               "WHERE id = ? AND status IN ('choosing', 'paying')", (amount, session.id, person_id))
    return session.url
