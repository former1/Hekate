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


# ---------------------------------------------------------------- Home

def make_home(names):
    gid = db.execute("INSERT INTO groups (name, type) VALUES ('Flat', 'home')")
    return gid, [db.execute("INSERT INTO members (group_id, name) VALUES (?, ?)", (gid, n)) for n in names]


def add_expense(gid, paid_by, cents, status="agreed", category="general", split_rule="equal"):
    return db.execute(
        "INSERT INTO expenses (group_id, paid_by_member_id, description, amount_cents, category, split_rule, status) "
        "VALUES (?, ?, 'x', ?, ?, ?, ?)", (gid, paid_by, cents, category, split_rule, status))


def apply_lines(bal, lines):
    bal = dict(bal)
    for f, t, c in lines:
        bal[f] += c
        bal[t] -= c
    return bal


def test_classic_two_payers_three_members():
    gid, (a, b, c) = make_home(["A", "B", "C"])
    add_expense(gid, a, 9000)
    add_expense(gid, b, 3000)

    bal = splits.balances(gid)
    assert bal == {a: 5000, b: -1000, c: -4000}
    lines = splits.net_balances(gid)
    assert lines == [(c, a, 4000), (b, a, 1000)]
    assert all(v == 0 for v in apply_lines(bal, lines).values())


def test_only_agreed_and_resolved_expenses_count():
    gid, (a, b, c) = make_home(["A", "B", "C"])
    add_expense(gid, a, 3000, status="agreed")
    add_expense(gid, b, 3000, status="resolved")
    for status in ("proposed", "disputed", "settled"):
        add_expense(gid, c, 99999, status=status)
    assert splits.balances(gid) == {a: 1000, b: 1000, c: -2000}


def test_weights_and_subset():
    gid, (a, b, c) = make_home(["A", "B", "C"])
    for m, w in ((a, 20), (b, 12), (c, 8)):  # rent by room m2
        db.execute("INSERT INTO split_weights VALUES (?, 'rent', ?, ?)", (gid, m, w))
    db.execute("INSERT INTO split_weights VALUES (?, 'netflix', ?, 1)", (gid, a))
    db.execute("INSERT INTO split_weights VALUES (?, 'netflix', ?, 1)", (gid, c))
    rent = add_expense(gid, a, 100000, category="rent", split_rule="weights")
    tv = add_expense(gid, a, 1599, category="netflix", split_rule="subset")
    assert splits.split_expense(rent) == {a: 50000, b: 30000, c: 20000}
    assert splits.split_expense(tv) == {a: 800, c: 799}


def test_net_balances_random_groups_settle_to_zero():
    import random
    rng = random.Random(7)
    for _ in range(30):
        gid, ids = make_home([f"M{i}" for i in range(rng.randint(2, 7))])
        for _ in range(rng.randint(1, 10)):
            add_expense(gid, rng.choice(ids), rng.randint(1, 50000))
        bal = splits.balances(gid)
        assert sum(bal.values()) == 0
        lines = splits.net_balances(gid)
        assert len(lines) <= len(ids) - 1
        assert all(c > 0 for _, _, c in lines)
        assert all(v == 0 for v in apply_lines(bal, lines).values())
