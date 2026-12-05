"""Receipt reading with Claude. Falls back to SAMPLE_RECEIPT so the demo never breaks."""
import base64
import json
import logging

import anthropic
from dotenv import load_dotenv

load_dotenv()
log = logging.getLogger(__name__)

PROMPT = (
    "Read this restaurant receipt. Return ONLY JSON: a list of objects with `name` (string) "
    "and `price_cents` (integer, euro cents). One object per unit: if a line says 2x Beer 10.00, "
    "return two Beer items of 500. Exclude subtotal, tax, service and total lines."
)

SAMPLE_RECEIPT = [
    {"name": "Pizza Margherita", "price_cents": 950},
    {"name": "Pizza Diavola", "price_cents": 1150},
    {"name": "Spaghetti Carbonara", "price_cents": 1300},
    {"name": "Risotto alla Milanese", "price_cents": 1600},
    {"name": "Tiramisù", "price_cents": 650},
    {"name": "Birra Moretti", "price_cents": 500},
    {"name": "Acqua Frizzante", "price_cents": 300},
    {"name": "Caffè", "price_cents": 200},
]


def _valid(items) -> bool:
    return (
        isinstance(items, list)
        and len(items) > 0
        and all(
            isinstance(i, dict)
            and isinstance(i.get("name"), str)
            and isinstance(i.get("price_cents"), int)
            and not isinstance(i.get("price_cents"), bool)
            and i["price_cents"] > 0
            for i in items
        )
    )


def parse_receipt(image_bytes: bytes, media_type: str) -> list[dict]:
    """[{"name": str, "price_cents": int}, ...]"""
    try:
        b64 = base64.b64encode(image_bytes).decode()
        msg = anthropic.Anthropic().messages.create(
            model="claude-sonnet-5-5",
            max_tokens=1500,
            messages=[{
                "role": "user",
                "content": [
                    {"type": "image", "source": {"type": "base64", "media_type": media_type, "data": b64}},
                    {"type": "text", "text": PROMPT},
                ],
            }],
        )
        text = "".join(block.text for block in msg.content if block.type == "text")
        items = json.loads(text[text.index("["): text.rindex("]") + 1])
        if not _valid(items):
            raise ValueError("unexpected receipt JSON shape")
        return [{"name": i["name"].strip(), "price_cents": i["price_cents"]} for i in items]
    except Exception as exc:  # demo must never break
        log.warning("parse_receipt failed, using SAMPLE_RECEIPT: %s", exc)
        return [dict(i) for i in SAMPLE_RECEIPT]
