"""POST /webhooks/stripe: the only place that writes payment statuses.

Signature-checked, deduplicated by event id, and every unhandled type (including the
CLI's v1.* thin events) is acknowledged and ignored.
"""
import json
import sqlite3
from datetime import datetime, timezone

import stripe
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from app import db, ledger, money
from app.config import STRIPE_WEBHOOK_SECRET

router = APIRouter()

HANDLED = {
    "checkout.session.completed", "payment_intent.succeeded", "payment_intent.payment_failed",
    "payment_intent.canceled", "invoice.paid", "invoice.payment_failed",
    "customer.subscription.updated", "customer.subscription.deleted",
}


@router.post("/webhooks/stripe")
async def stripe_webhook(request: Request):
    body = await request.body()
    try:
        stripe.Webhook.construct_event(body, request.headers.get("stripe-signature", ""),
                                       STRIPE_WEBHOOK_SECRET)
    except (ValueError, stripe.SignatureVerificationError):
        return JSONResponse({"error": "invalid signature"}, status_code=400)

    # Signature is verified; work on the plain JSON (StripeObject is not a dict in stripe-python 17).
    event = json.loads(body)
    if event.get("type") not in HANDLED:
        return {"ok": True, "ignored": True}

    try:
        db.execute("INSERT INTO webhook_events (stripe_event_id, type) VALUES (?, ?)",
                   (event["id"], event["type"]))
    except sqlite3.IntegrityError:
        return {"ok": True, "duplicate": True}

    try:
        HANDLERS.get(event["type"], _noop)(event["data"]["object"])
    except Exception:
        # Forget the event so Stripe's retry gets processed, then let Stripe see the failure.
        db.execute("DELETE FROM webhook_events WHERE stripe_event_id = ?", (event["id"],))
        raise
    return {"ok": True}


def _meta(obj: dict) -> dict:
    return obj.get("metadata") or {}


def _int(value) -> int | None:
    return int(value) if value not in (None, "") else None


def _noop(obj: dict) -> None:
    pass


# --------------------------------------------------------------------------- checkout.session.completed


def on_checkout_completed(session: dict) -> None:
    md = _meta(session)
    handler = CHECKOUT_KINDS.get(md.get("kind"))
    if handler:
        handler(session, md)


def _table_hold_completed(session: dict, md: dict) -> None:
    bill_id, pi = _int(md.get("bill_id")), session.get("payment_intent")
    db.execute(
        "UPDATE bills SET hold_payment_intent_id = ?, "
        "status = CASE WHEN status = 'open' THEN 'held' ELSE status END WHERE id = ?",
        (pi, bill_id),
    )
    db.execute(
        "UPDATE payments SET status = 'authorized', stripe_payment_intent_id = ? "
        "WHERE checkout_session_id = ? AND status IN ('pending', 'failed')",
        (pi, session["id"]),
    )
    ledger.append("hold_authorized",
                  {"bill_id": bill_id, "member_id": _int(md.get("member_id")),
                   "amount_cents": session.get("amount_total")},
                  stripe_id=pi)


def _table_share_completed(session: dict, md: dict) -> None:
    if session.get("payment_status") != "paid":
        return
    pi = session.get("payment_intent")
    db.execute(
        "UPDATE payments SET status = 'paid', stripe_payment_intent_id = ? "
        "WHERE checkout_session_id = ?",
        (pi, session["id"]),
    )
    ledger.append("share_paid",
                  {"bill_id": _int(md.get("bill_id")), "member_id": _int(md.get("member_id")),
                   "amount_cents": session.get("amount_total")},
                  stripe_id=pi)


def _house_purchase_completed(session: dict, md: dict) -> None:
    if session.get("payment_status") != "paid":
        return
    pi, expense_id = session.get("payment_intent"), _int(md.get("expense_id"))
    db.execute("UPDATE expenses SET stripe_payment_intent_id = ?, source = 'verified' WHERE id = ?",
               (pi, expense_id))
    ledger.append("house_purchase",
                  {"expense_id": expense_id, "group_id": _int(md.get("group_id")),
                   "member_id": _int(md.get("member_id")), "amount_cents": session.get("amount_total")},
                  stripe_id=pi)


def _settlement_completed(session: dict, md: dict) -> None:
    if session.get("payment_status") != "paid":
        return
    pi, line_id = session.get("payment_intent"), _int(md.get("line_id"))
    line = db.query_one("SELECT * FROM settlement_lines WHERE id = ?", (line_id,))
    if line is None:
        return
    if line["status"] == "pending":
        db.execute("UPDATE settlement_lines SET status = 'paid', stripe_payment_intent_id = ? "
                   "WHERE id = ?", (pi, line_id))
        ledger.append("settlement_paid",
                      {"settlement_id": line["settlement_id"], "line_id": line_id,
                       "from_member": line["from_member_id"], "amount_cents": line["amount_cents"]},
                      stripe_id=pi)
    # If the Transfer fails, the handler raises, the event is forgotten, and Stripe's retry
    # lands here again with the line already 'paid'.
    money.transfer_settlement_line(line_id, pi)


def _subscription_completed(session: dict, md: dict) -> None:
    sub_id = session.get("subscription")
    service_id, member_id = _int(md.get("service_id")), _int(md.get("member_id"))
    db.execute(
        "UPDATE member_subscriptions SET stripe_subscription_id = ?, status = 'active' "
        "WHERE service_id = ? AND member_id = ?",
        (sub_id, service_id, member_id),
    )
    ledger.append("member_subscribed",
                  {"service_id": service_id, "member_id": member_id, "amount_cents": session.get("amount_total")},
                  stripe_id=sub_id)



def _order_completed(session: dict, md: dict) -> None:
    if session.get("payment_status") != "paid":
        return
    pi, person_id = session.get("payment_intent"), _int(md.get("person_id"))
    person = db.query_one("SELECT * FROM order_people WHERE id = ?", (person_id,))
    if person is None or person["status"] in ("paid", "picked_up"):
        return
    # Queue number: the next one in this order, like the ticket the cashier would hand you.
    nxt = db.query_one("SELECT COALESCE(MAX(pickup_code), 0) + 1 AS n FROM order_people WHERE order_id = ?",
                       (person["order_id"],))["n"]
    db.execute("UPDATE order_people SET status = 'paid', stripe_payment_intent_id = ?, pickup_code = ?, "
               "amount_cents = ? WHERE id = ?", (pi, nxt, session.get("amount_total"), person_id))
    ledger.append("order_paid",
                  {"order_id": person["order_id"], "person_id": person_id, "pickup_code": nxt,
                   "amount_cents": session.get("amount_total")},
                  stripe_id=pi)


CHECKOUT_KINDS = {
    "order": _order_completed,
    "table_hold": _table_hold_completed,
    "table_share": _table_share_completed,
    "house_purchase": _house_purchase_completed,
    "settlement": _settlement_completed,
    "subscription": _subscription_completed,
}


# --------------------------------------------------------------------------- payment_intent.*


def on_pi_succeeded(pi: dict) -> None:
    # Fires for the hold after capture_remainder() captures it.
    if _meta(pi).get("kind") == "table_hold":
        db.execute("UPDATE payments SET status = 'captured' "
                   "WHERE stripe_payment_intent_id = ? AND kind = 'hold'", (pi["id"],))


def on_pi_canceled(pi: dict) -> None:
    if _meta(pi).get("kind") == "table_hold":
        db.execute("UPDATE payments SET status = 'released' "
                   "WHERE stripe_payment_intent_id = ? AND kind = 'hold'", (pi["id"],))


def on_pi_failed(pi: dict) -> None:
    md = _meta(pi)
    kind = {"table_hold": "hold", "table_share": "share"}.get(md.get("kind"))
    if not kind:
        return
    # During Checkout we don't know the PaymentIntent id yet, so match the pending row by metadata.
    # If the diner retries on the same page and succeeds, checkout.session.completed sets it to paid.
    db.execute(
        "UPDATE payments SET status = 'failed' WHERE kind = ? AND bill_id = ? AND member_id = ? "
        "AND (stripe_payment_intent_id = ? OR status = 'pending')",
        (kind, _int(md.get("bill_id")), _int(md.get("member_id")), pi["id"]),
    )


# --------------------------------------------------------------------------- invoices + subscriptions


def _sub_row(sub_id: str | None, md: dict) -> dict | None:
    """Find our member_subscriptions row by Stripe id, or by metadata when invoice.paid beats
    checkout.session.completed (then the id isn't stored yet, so store it now)."""
    row = None
    if sub_id:
        row = db.query_one("SELECT * FROM member_subscriptions WHERE stripe_subscription_id = ?", (sub_id,))
    if row is None and md.get("service_id") and md.get("member_id"):
        row = db.query_one("SELECT * FROM member_subscriptions WHERE service_id = ? AND member_id = ?",
                           (_int(md["service_id"]), _int(md["member_id"])))
        if row and sub_id and not row["stripe_subscription_id"]:
            db.execute("UPDATE member_subscriptions SET stripe_subscription_id = ? WHERE id = ?", (sub_id, row["id"]))
    return row


def _invoice_sub(invoice: dict) -> tuple[str | None, dict]:
    details = ((invoice.get("parent") or {}).get("subscription_details") or {})
    return details.get("subscription"), details.get("metadata") or {}


def _ts(epoch) -> str:
    """Stripe epoch -> our timestamp format. Under a test clock this is the clock's (demo) time."""
    return datetime.fromtimestamp(int(epoch), timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def on_invoice_paid(invoice: dict) -> None:
    sub_id, md = _invoice_sub(invoice)
    row = _sub_row(sub_id, md)
    if row is None:
        return
    paid_at = (invoice.get("status_transitions") or {}).get("paid_at") or invoice.get("created")
    db.execute("UPDATE member_subscriptions SET status = 'active', last_paid_at = ? WHERE id = ?",
               (_ts(paid_at) if paid_at else None, row["id"]))
    ledger.append("invoice_paid", {"service_id": row["service_id"], "member_id": row["member_id"],
                                   "amount_cents": invoice.get("amount_paid")},
                  stripe_id=invoice.get("id"))


def on_invoice_failed(invoice: dict) -> None:
    sub_id, md = _invoice_sub(invoice)
    row = _sub_row(sub_id, md)
    if row is None:
        return
    # Smart Retries try the card again on their own; invoice.paid flips it back to active.
    db.execute("UPDATE member_subscriptions SET status = 'past_due' WHERE id = ?", (row["id"],))
    ledger.append("invoice_failed", {"service_id": row["service_id"], "member_id": row["member_id"],
                                     "amount_cents": invoice.get("amount_due")},
                  stripe_id=invoice.get("id"))


SUB_STATUS = {"active": "active", "trialing": "active", "past_due": "past_due", "unpaid": "past_due",
              "canceled": "canceled", "incomplete_expired": "canceled", "incomplete": "pending",
              "paused": "past_due"}


def on_subscription_updated(sub: dict) -> None:
    row = _sub_row(sub.get("id"), _meta(sub))
    status = SUB_STATUS.get(sub.get("status"))
    if row and status:
        db.execute("UPDATE member_subscriptions SET status = ? WHERE id = ?", (status, row["id"]))


def on_subscription_deleted(sub: dict) -> None:
    row = _sub_row(sub.get("id"), _meta(sub))
    if row is None:
        return
    db.execute("UPDATE member_subscriptions SET status = 'canceled' WHERE id = ?", (row["id"],))
    ledger.append("subscription_canceled", {"service_id": row["service_id"], "member_id": row["member_id"]},
                  stripe_id=sub.get("id"))


HANDLERS = {
    "checkout.session.completed": on_checkout_completed,
    "payment_intent.succeeded": on_pi_succeeded,
    "payment_intent.canceled": on_pi_canceled,
    "payment_intent.payment_failed": on_pi_failed,
    "invoice.paid": on_invoice_paid,
    "invoice.payment_failed": on_invoice_failed,
    "customer.subscription.updated": on_subscription_updated,
    "customer.subscription.deleted": on_subscription_deleted,
}
