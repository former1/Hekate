"""POST /webhooks/stripe: the only place that writes payment statuses.

Signature-checked, deduplicated by event id, and every unhandled type (including the
CLI's v1.* thin events) is acknowledged and ignored.
"""
import json
import sqlite3

import stripe
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from app import db, ledger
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


CHECKOUT_KINDS = {
    "table_hold": _table_hold_completed,
    "table_share": _table_share_completed,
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


HANDLERS = {
    "checkout.session.completed": on_checkout_completed,
    "payment_intent.succeeded": on_pi_succeeded,
    "payment_intent.canceled": on_pi_canceled,
    "payment_intent.payment_failed": on_pi_failed,
}
