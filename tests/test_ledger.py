"""Ledger hash-chain tests. Runs on a temporary SQLite file, never app.db.

Uses a small stand-in for app/db.py (same API as tasks/00_shared.md), so this test
works before and after Emre's db.py lands.
"""
import sqlite3
import sys
import types
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))  # so `import app` works with plain `pytest`
SCHEMA = ROOT / "app" / "schema.sql"
LEDGER_DDL = """
CREATE TABLE IF NOT EXISTS ledger (
  id INTEGER PRIMARY KEY, prev_hash TEXT NOT NULL, entry_type TEXT NOT NULL,
  payload_json TEXT NOT NULL, stripe_id TEXT, hash TEXT NOT NULL,
  created_at TEXT DEFAULT CURRENT_TIMESTAMP);
"""


def _fake_db(path: Path) -> types.ModuleType:
    mod = types.ModuleType("app.db")

    def get_conn():
        conn = sqlite3.connect(path)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        return conn

    def init_db():
        conn = get_conn()
        conn.executescript(SCHEMA.read_text() if SCHEMA.exists() else LEDGER_DDL)
        conn.close()

    def query(sql, params=()):
        conn = get_conn()
        try:
            return [dict(r) for r in conn.execute(sql, params).fetchall()]
        finally:
            conn.close()

    def query_one(sql, params=()):
        rows = query(sql, params)
        return rows[0] if rows else None

    def execute(sql, params=()):
        conn = get_conn()
        try:
            cur = conn.execute(sql, params)
            conn.commit()
            return cur.lastrowid
        finally:
            conn.close()

    mod.get_conn, mod.init_db = get_conn, init_db
    mod.query, mod.query_one, mod.execute = query, query_one, execute
    return mod


@pytest.fixture
def ledger(tmp_path, monkeypatch):
    fake = _fake_db(tmp_path / "test.db")
    fake.init_db()
    import app

    # Install the stand-in before importing ledger (db.py may not exist yet).
    monkeypatch.setitem(sys.modules, "app.db", fake)
    monkeypatch.setattr(app, "db", fake, raising=False)
    sys.modules.pop("app.ledger", None)
    from app import ledger as ledger_mod

    monkeypatch.setattr(ledger_mod, "db", fake)
    yield ledger_mod
    sys.modules.pop("app.ledger", None)


def test_chain_verifies_then_detects_tamper(ledger):
    h1 = ledger.append("bill_created", {"bill_id": 1, "total": 3300})
    h2 = ledger.append("hold_authorized", {"bill_id": 1}, stripe_id="pi_123")
    h3 = ledger.append("share_paid", {"bill_id": 1, "member_id": 2, "amount_cents": 1100})
    assert len({h1, h2, h3}) == 3
    assert ledger.verify() == (True, None)

    ledger.tamper(2)
    assert ledger.verify() == (False, 2)


def test_rows_link_to_previous_hash(ledger):
    h1 = ledger.append("a", {"x": 1})
    ledger.append("b", {"x": 2})
    newest, oldest = ledger.entries()
    assert oldest["prev_hash"] == ledger.GENESIS
    assert newest["prev_hash"] == h1
    assert newest["payload"] == {"x": 2}


def test_stripe_id_is_part_of_hash(ledger):
    ledger.append("transfer_sent", {"line_id": 1}, stripe_id="tr_1")
    ledger.db.execute("UPDATE ledger SET stripe_id = 'tr_evil' WHERE id = 1")
    assert ledger.verify() == (False, 1)
