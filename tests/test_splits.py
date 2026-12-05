import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))  # so `pytest` works without -m

from app import db, splits  # noqa: E402


@pytest.fixture(autouse=True)
def fresh_db(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "test.db")
    db.init_db()


def make_bill(tip_pct, items, members):
    gid = db.execute("INSERT INTO groups (name, type) VALUES ('Dinner', 'table')")
    mids = [db.execute("INSERT INTO members (group_id, name) VALUES (?, ?)", (gid, n)) for n in members]
    bid = db.execute(
        "INSERT INTO bills (group_id, host_member_id, restaurant_account_id, tip_pct) VALUES (?, ?, 'acct_x', ?)",
        (gid, mids[0], tip_pct),
    )
    iids = [db.execute("INSERT INTO items (bill_id, name, price_cents) VALUES (?, ?, ?)", (bid, n, p)) for n, p in items]
    return bid, mids, iids


def claim(item_id, member_id):
    db.execute("INSERT INTO claims (item_id, member_id) VALUES (?, ?)", (item_id, member_id))


def test_largest_remainder_ten_euros_three_ways():
    assert splits.largest_remainder({1: 1, 2: 1, 3: 1}, 1000) == {1: 334, 2: 333, 3: 333}


def test_largest_remainder_always_sums_exactly():
    for total in (0, 1, 7, 999, 1001, 123457):
        shares = splits.largest_remainder({1: 0.3, 2: 1.7, 3: 2.25, 4: 5}, total)
        assert sum(shares.values()) == total


def test_three_items_one_shared_tip_ten_percent():
    bid, (a, b, c), (pizza, pasta, wine) = make_bill(
        10, [("Pizza", 950), ("Pasta", 1300), ("Wine", 2000)], ["A", "B", "C"]
    )
    claim(pizza, a)
    claim(pasta, b)
    claim(wine, a)
    claim(wine, c)  # wine shared by 2

    shares = splits.split_bill(bid)
    claimed_subtotal = 950 + 1300 + 2000
    assert sum(shares.values()) == claimed_subtotal + round(claimed_subtotal * 0.10)
    assert splits.bill_total(bid) == claimed_subtotal + 425
    # A: 950 + 1000 = 1950 + 195 tip; B: 1300 + 130; C: 1000 + 100
    assert shares == {a: 2145, b: 1430, c: 1100}


def test_unclaimed_items_and_leftover_split():
    bid, (a, b, c), (pizza, pasta, wine) = make_bill(
        0, [("Pizza", 950), ("Pasta", 1300), ("Wine", 2000)], ["A", "B", "C"]
    )
    claim(pizza, a)
    claim(pasta, b)

    assert [i["id"] for i in splits.unclaimed_items(bid)] == [wine]
    splits.split_leftovers_evenly(bid)
    assert splits.unclaimed_items(bid) == []

    shares = splits.split_bill(bid)
    assert sum(shares.values()) == splits.bill_total(bid) == 4250
    assert shares == {a: 1950, b: 2300}  # C never claimed anything, so not included
