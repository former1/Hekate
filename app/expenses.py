"""Home expenses: propose / vote / resolve state machine (Emre).

proposed --(all other members agree)--> agreed
proposed --(any dispute)-->              disputed --(payer edits or group agrees)--> resolved
proposed --(48 h with no dispute)-->     agreed
agreed/resolved --(settle)-->            settled
"""
import hashlib
import logging
from datetime import datetime, timedelta, timezone
from pathlib import Path

from app import db

log = logging.getLogger(__name__)

UPLOADS = Path(__file__).resolve().parent.parent / "uploads"
AGREE_WINDOW = timedelta(hours=48)
VOTES = ("agree", "dispute")


def _ledger(entry_type: str, payload: dict, stripe_id: str | None = None) -> None:
    try:
        from app import ledger  # Omer's module
        ledger.append(entry_type, payload, stripe_id)
    except Exception as exc:
        log.warning("ledger.append(%s) skipped: %s", entry_type, exc)


def _expense(expense_id) -> dict:
    exp = db.query_one("SELECT * FROM expenses WHERE id = ?", (expense_id,))
    if exp is None:
        raise ValueError(f"expense {expense_id} not found")
    return exp


def save_receipt(image_bytes: bytes, suffix: str = ".jpg") -> tuple[str, str]:
    """Store a receipt image under uploads/. Returns (receipt_path, receipt_hash)."""
    receipt_hash = hashlib.sha256(image_bytes).hexdigest()
    UPLOADS.mkdir(exist_ok=True)
    path = UPLOADS / f"{receipt_hash}{suffix}"
    path.write_bytes(image_bytes)
    return f"uploads/{path.name}", receipt_hash


def propose(group_id, paid_by, description, amount_cents, category="general", split_rule="equal",
            source="self_reported", receipt_path=None, receipt_hash=None) -> int:
    if amount_cents <= 0:
        raise ValueError("amount must be positive")
    if split_rule not in ("equal", "weights", "subset"):
        raise ValueError(f"unknown split rule {split_rule!r}")
    expense_id = db.execute(
        "INSERT INTO expenses (group_id, paid_by_member_id, description, amount_cents, category, split_rule, "
        "source, receipt_path, receipt_hash) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (group_id, paid_by, description, amount_cents, category, split_rule, source, receipt_path, receipt_hash),
    )
    _ledger("expense_proposed", {
        "group_id": group_id, "expense_id": expense_id, "paid_by": paid_by, "description": description,
        "amount_cents": amount_cents, "category": category, "split_rule": split_rule, "source": source,
        "receipt_hash": receipt_hash,
    })
    return expense_id


def _set_status(expense_id, status, reason) -> None:
    db.execute("UPDATE expenses SET status = ? WHERE id = ?", (status, expense_id))
    _ledger(f"expense_{status}", {"expense_id": expense_id, "reason": reason})


def _all_others_agree(exp: dict) -> bool:
    others = {m["id"] for m in db.query(
        "SELECT id FROM members WHERE group_id = ? AND status = 'active' AND id != ?",
        (exp["group_id"], exp["paid_by_member_id"]))}
    agreed = {v["member_id"] for v in db.query(
        "SELECT member_id FROM expense_votes WHERE expense_id = ? AND vote = 'agree'", (exp["id"],))}
    return others <= agreed


def vote(expense_id, member_id, vote) -> str:
    """Record (or change) a member's vote and return the expense's new status."""
    if vote not in VOTES:
        raise ValueError(f"vote must be one of {VOTES}")
    exp = _expense(expense_id)
    if member_id == exp["paid_by_member_id"]:
        raise ValueError("the payer cannot vote on their own expense")
    if exp["status"] not in ("proposed", "disputed"):
        raise ValueError(f"expense is {exp['status']}, voting is closed")
    db.execute(
        "INSERT INTO expense_votes (expense_id, member_id, vote) VALUES (?, ?, ?) "
        "ON CONFLICT(expense_id, member_id) DO UPDATE SET vote = excluded.vote, created_at = CURRENT_TIMESTAMP",
        (expense_id, member_id, vote),
    )
    _ledger("expense_voted", {"expense_id": expense_id, "member_id": member_id, "vote": vote})

    if vote == "dispute":
        if exp["status"] == "proposed":
            _set_status(expense_id, "disputed", f"member {member_id} disputed")
            return "disputed"
        return exp["status"]
    if _all_others_agree(exp):
        new = "agreed" if exp["status"] == "proposed" else "resolved"
        _set_status(expense_id, new, "all other members agreed")
        return new
    return exp["status"]


def resolve(expense_id) -> None:
    """The payer edited the expense (or the group talked it through): a disputed expense now counts."""
    exp = _expense(expense_id)
    if exp["status"] != "disputed":
        raise ValueError(f"only disputed expenses can be resolved (this one is {exp['status']})")
    _set_status(expense_id, "resolved", "resolved by payer")


def _ts(dt: datetime) -> str:
    """Same format as SQLite CURRENT_TIMESTAMP (UTC)."""
    if dt.tzinfo is not None:
        dt = dt.astimezone(timezone.utc).replace(tzinfo=None)
    return dt.strftime("%Y-%m-%d %H:%M:%S")


def auto_agree(now: datetime | None = None) -> int:
    """proposed + older than 48 h + no dispute -> agreed. Returns how many changed."""
    now = now or datetime.now(timezone.utc)
    rows = db.query(
        "SELECT id FROM expenses WHERE status = 'proposed' AND created_at <= ? AND id NOT IN "
        "(SELECT expense_id FROM expense_votes WHERE vote = 'dispute')",
        (_ts(now - AGREE_WINDOW),),
    )
    for r in rows:
        _set_status(r["id"], "agreed", "48 h passed with no dispute")
    return len(rows)


def fast_forward_48h(group_id) -> None:
    """DEMO: pretend 49 h passed for this group's proposed expenses, then run auto_agree."""
    db.execute(
        "UPDATE expenses SET created_at = datetime(created_at, '-49 hours') WHERE group_id = ? AND status = 'proposed'",
        (group_id,),
    )
    _ledger("demo_fast_forward_48h", {"group_id": group_id})
    auto_agree()
