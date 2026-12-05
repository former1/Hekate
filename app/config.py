"""Environment + Stripe setup. Import this before touching Stripe."""
import os

import stripe
from dotenv import load_dotenv

load_dotenv()

STRIPE_SECRET_KEY = os.environ["STRIPE_SECRET_KEY"]
STRIPE_WEBHOOK_SECRET = os.environ["STRIPE_WEBHOOK_SECRET"]
ANTHROPIC_API_KEY = os.environ["ANTHROPIC_API_KEY"]
BASE_URL = os.environ["BASE_URL"].rstrip("/")
RESTAURANT_ACCOUNT = os.environ["RESTAURANT_ACCOUNT"]
ALI_ACCOUNT = os.environ["ALI_ACCOUNT"]
OWNER_ACCOUNT = os.environ["OWNER_ACCOUNT"]
TEST_CLOCK = os.environ["TEST_CLOCK"]

stripe.api_key = STRIPE_SECRET_KEY
stripe.api_version = "2026-11-18.endive"

CURRENCY = "eur"
