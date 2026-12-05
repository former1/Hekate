import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))  # so `pytest` works without -m

from app import db, expenses  # noqa: E402


@pytest.fixture(autouse=True)
def fresh_db(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "test.db")
    db.init_db()


@pytest.fixture
def flat():
    gid = db.execute("INSERT INTO groups (name, type) VALUES ('Flat', 'home')")
    ids = [db.execute("INSERT INTO members (group_id, name) VALUES (?, ?)", (gid, n)) for n in "ABC"]
    return gid, ids


def status(eid):
    return db.query_one("SELECT status FROM expenses WHERE id = ?", (eid,))["status"]


def test_all_others_agree_gives_agreed(flat):
    gid, (a, b, c) = flat
    eid = expenses.propose(gid, a, "Groceries", 4200)
    assert expenses.vote(eid, b, "agree") == "proposed"
    assert expenses.vote(eid, c, "agree") == "agreed"
    assert status(eid) == "agreed"


def test_one_dispute_gives_disputed_then_resolve(flat):
    gid, (a, b, c) = flat
    eid = expenses.propose(gid, a, "Groceries", 4200)
    expenses.vote(eid, b, "agree")
    assert expenses.vote(eid, c, "dispute") == "disputed"
    expenses.resolve(eid)
    assert status(eid) == "resolved"


def test_disputed_then_everyone_agrees_gives_resolved(flat):
    gid, (a, b, c) = flat
    eid = expenses.propose(gid, a, "Groceries", 4200)
    expenses.vote(eid, b, "dispute")
    expenses.vote(eid, b, "agree")  # changes their mind
    assert expenses.vote(eid, c, "agree") == "resolved"


def test_48h_without_dispute_gives_agreed(flat):
    gid, (a, b, c) = flat
    quiet = expenses.propose(gid, a, "Quiet", 1000)
    disputed = expenses.propose(gid, a, "Contested", 1000)
    expenses.vote(disputed, b, "dispute")

    assert expenses.auto_agree() == 0  # too early
    later = datetime.now(timezone.utc) + timedelta(hours=49)
    assert expenses.auto_agree(now=later) == 1
    assert status(quiet) == "agreed"
    assert status(disputed) == "disputed"


def test_fast_forward_48h(flat):
    gid, (a, b, c) = flat
    eid = expenses.propose(gid, a, "Wifi", 2999)
    expenses.fast_forward_48h(gid)
    assert status(eid) == "agreed"


def test_payer_cannot_vote_and_bad_votes_rejected(flat):
    gid, (a, b, c) = flat
    eid = expenses.propose(gid, a, "Wifi", 2999)
    with pytest.raises(ValueError):
        expenses.vote(eid, a, "agree")
    with pytest.raises(ValueError):
        expenses.vote(eid, b, "maybe")


def test_receipt_hash_is_sha256(tmp_path, monkeypatch):
    import hashlib
    monkeypatch.setattr(expenses, "UPLOADS", tmp_path / "uploads")
    path, digest = expenses.save_receipt(b"fake image", ".jpg")
    assert digest == hashlib.sha256(b"fake image").hexdigest()
    assert (tmp_path / "uploads" / f"{digest}.jpg").read_bytes() == b"fake image"
