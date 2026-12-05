# contracts.md

## Tables (SQLite)
- groups(id, name, type: table|home|subscription, created_at)
- members(id, group_id, name, connect_account_id, status)
- bills(id, group_id, host_member_id, total_cents, tip_pct, status: open|closed)
- items(id, bill_id, name, price_cents)
- claims(id, item_id, member_id)            -- one row per claimer
- payments(id, bill_id, member_id, amount_cents, stripe_payment_intent_id, status: pending|authorized|captured|released|failed)
- ledger(id, prev_hash, entry_type, payload_json, hash, created_at)  -- append-only

## Stripe mapping
- Each member's share -> one PaymentIntent, capture_method=manual, metadata: bill_id, member_id
- Host hold -> one PaymentIntent for full total, manual capture
- Close bill -> capture amount_to_capture = unpaid remainder; release the rest

## Webhook events we act on
- payment_intent.amount_capturable_updated -> payments.status = authorized
- payment_intent.succeeded                 -> payments.status = captured
- payment_intent.payment_failed            -> payments.status = failed
- payment_intent.canceled                  -> payments.status = released

## Ledger rule
Every state change appends a ledger row containing the Stripe object id.
Each row's hash = sha256(prev_hash + entry_type + payload_json).

## Split rule
share = sum(price / claimers per claimed item) + tip * (member_subtotal / total_subtotal)
Round with largest-remainder so shares sum to the exact cent.
