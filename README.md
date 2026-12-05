# Shared Costs

**Splitting and settling shared costs, easier and safer.**

Built for Stripe's *Hack the Transaction* hackathon. One web app, three modes, sharing the same users, money engine and audit ledger:

| Mode | Situation | What it does |
|---|---|---|
| Table | 12 friends at a restaurant | Scan a QR code, tap what you had, pay your share on your phone. The host's card holds the full bill, so the restaurant is always paid in full. |
| Home | Flatmates sharing purchases and rent | Receipt Vault (photo to items with Claude), Verified vs self-reported expenses, 48-hour agree/dispute window, settle up in at most n-1 transfers. |
| Subscriptions | One person paying a family plan | Each member is charged their share automatically, 3 days before the service renews. Fair proration on join/leave, automatic retries on failed cards. |

Every state change is written to an append-only, hash-chained ledger with the matching Stripe object ID.

See [`contracts.md`](contracts.md) for the data model, Stripe mapping and function signatures both of us code against.

## Stack

Python 3 + FastAPI, Jinja2 + HTMX, SQLite, stripe-python (sandbox, EUR), Anthropic API for receipt reading, Stripe CLI for webhooks, cloudflared for phone access.

## Setup

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
cp .env.example .env   # add your Stripe sandbox key and Anthropic key
```

## Run (three terminals)

```bash
.venv/bin/uvicorn app.main:app --reload --port 8000
stripe listen --forward-to localhost:8000/webhooks/stripe   # copy whsec_... into .env
cloudflared tunnel --url http://localhost:8000              # copy the URL into BASE_URL
```

## Test

```bash
.venv/bin/pytest
```
