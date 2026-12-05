#!/usr/bin/env bash
# Forward the Stripe events our webhook handles to the local app.
# Uses STRIPE_SECRET_KEY from .env, so it doesn't depend on `stripe login` (whose token expires).
# Run from the repo root:  ./scripts/listen.sh
set -euo pipefail
cd "$(dirname "$0")/.."
STRIPE_API_KEY="$(grep '^STRIPE_SECRET_KEY=' .env | cut -d= -f2-)"
export STRIPE_API_KEY
exec stripe listen \
  --events checkout.session.completed,payment_intent.succeeded,payment_intent.payment_failed,payment_intent.canceled,invoice.paid,invoice.payment_failed,customer.subscription.updated,customer.subscription.deleted \
  --forward-to localhost:8000/webhooks/stripe
