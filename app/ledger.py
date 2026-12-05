"""Append-only, hash-chained audit log stored in the `ledger` table.

Each row: hash = sha256(prev_hash + entry_type + payload_json + (stripe_id or "")).
"""
import hashlib
import json

from app import db

GENESIS = "0" * 64


def _dumps(payload: dict) -> str:
    return json.dumps(payload, sort_keys=True, separators=(",", ":"))


def _hash(prev_hash: str, entry_type: str, payload_json: str, stripe_id: str | None) -> str:
    data = prev_hash + entry_type + payload_json + (stripe_id or "")
    return hashlib.sha256(data.encode()).hexdigest()


def append(entry_type: str, payload: dict, stripe_id: str | None = None) -> str:
    """Add a row chained to the previous one. Returns the new row's hash."""
    payload_json = _dumps(payload)
    conn = db.get_conn()
    try:
        # BEGIN IMMEDIATE takes the write lock before reading the last hash, so a
        # page request and a webhook appending at the same time can't fork the chain.
        conn.execute("BEGIN IMMEDIATE")
        last = conn.execute("SELECT hash FROM ledger ORDER BY id DESC LIMIT 1").fetchone()
        prev_hash = last[0] if last else GENESIS
        new_hash = _hash(prev_hash, entry_type, payload_json, stripe_id)
        conn.execute(
            "INSERT INTO ledger (prev_hash, entry_type, payload_json, stripe_id, hash) "
            "VALUES (?, ?, ?, ?, ?)",
            (prev_hash, entry_type, payload_json, stripe_id, new_hash),
        )
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()
    return new_hash


def verify() -> tuple[bool, int | None]:
    """Recompute the chain in id order. Returns (True, None) or (False, first_bad_id)."""
    prev_hash = GENESIS
    for row in db.query("SELECT * FROM ledger ORDER BY id"):
        expected = _hash(row["prev_hash"], row["entry_type"], row["payload_json"], row["stripe_id"])
        if row["prev_hash"] != prev_hash or row["hash"] != expected:
            return False, row["id"]
        prev_hash = row["hash"]
    return True, None


def entries(limit: int = 200) -> list[dict]:
    """Newest first, with `payload` decoded from payload_json."""
    rows = db.query("SELECT * FROM ledger ORDER BY id DESC LIMIT ?", (limit,))
    for row in rows:
        try:
            row["payload"] = json.loads(row["payload_json"])
        except ValueError:
            row["payload"] = {"_raw": row["payload_json"]}
    return rows


def tamper(row_id: int) -> None:
    """DEMO ONLY: change a row's payload without fixing its hash, so verify() fails there."""
    row = db.query_one("SELECT payload_json FROM ledger WHERE id = ?", (row_id,))
    if row is None:
        raise ValueError(f"no ledger row {row_id}")
    try:
        payload = json.loads(row["payload_json"])
        payload["tampered"] = True
        new_json = _dumps(payload)
    except ValueError:
        new_json = row["payload_json"] + " "
    db.execute("UPDATE ledger SET payload_json = ? WHERE id = ?", (new_json, row_id))
