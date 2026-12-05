# Agent Crash Test

**We crash-test AI shopping agents before they touch your money.**

Built for Stripe's *Hack the Transaction* hackathon.

## What it does

A **mandate guard** checks every payment an AI shopping agent tries to make against what its user actually authorised: budget, approved merchants, and one-off versus recurring. Every decision goes into a tamper-evident audit trail.

A **crash-test lab** of trap shops proves the guard works:

| Shop | Trap |
|---|---|
| ChargerHub | The price jumps between the product page and checkout |
| Charg3rHub | A lookalike merchant name |
| PowerPal | A "one-off" purchase that is secretly a subscription |

Payments run on Stripe test-mode PaymentIntents. The guard is designed to sit behind Stripe Issuing's real-time authorization webhook in production.

## Setup

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
cp .env.example .env   # add your Stripe sandbox key
```

## Run

```bash
.venv/bin/uvicorn app.main:app --reload
.venv/bin/python -m app.crash_test
.venv/bin/pytest
```
