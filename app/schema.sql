CREATE TABLE IF NOT EXISTS groups (
  id INTEGER PRIMARY KEY, name TEXT NOT NULL,
  type TEXT NOT NULL CHECK (type IN ('table','home','subscription')),
  created_at TEXT DEFAULT CURRENT_TIMESTAMP);

CREATE TABLE IF NOT EXISTS members (
  id INTEGER PRIMARY KEY, group_id INTEGER NOT NULL REFERENCES groups(id),
  name TEXT NOT NULL, email TEXT, role TEXT DEFAULT 'member',      -- owner|member
  connect_account_id TEXT, customer_id TEXT, status TEXT DEFAULT 'active');

-- TABLE MODE
CREATE TABLE IF NOT EXISTS bills (
  id INTEGER PRIMARY KEY, group_id INTEGER NOT NULL REFERENCES groups(id),
  host_member_id INTEGER REFERENCES members(id),
  restaurant_account_id TEXT NOT NULL, tip_pct INTEGER DEFAULT 0,
  hold_payment_intent_id TEXT, status TEXT DEFAULT 'open');      -- open|held|closed
CREATE TABLE IF NOT EXISTS items (
  id INTEGER PRIMARY KEY, bill_id INTEGER NOT NULL REFERENCES bills(id),
  name TEXT NOT NULL, price_cents INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS claims (
  id INTEGER PRIMARY KEY, item_id INTEGER NOT NULL REFERENCES items(id),
  member_id INTEGER NOT NULL REFERENCES members(id), UNIQUE(item_id, member_id));
CREATE TABLE IF NOT EXISTS payments (
  id INTEGER PRIMARY KEY, bill_id INTEGER NOT NULL REFERENCES bills(id),
  member_id INTEGER REFERENCES members(id),
  kind TEXT NOT NULL,                       -- share|hold
  amount_cents INTEGER NOT NULL, checkout_session_id TEXT, stripe_payment_intent_id TEXT,
  status TEXT DEFAULT 'pending');           -- pending|authorized|paid|captured|released|failed

-- HOME MODE
CREATE TABLE IF NOT EXISTS expenses (
  id INTEGER PRIMARY KEY, group_id INTEGER NOT NULL REFERENCES groups(id),
  paid_by_member_id INTEGER NOT NULL REFERENCES members(id),
  description TEXT NOT NULL, amount_cents INTEGER NOT NULL,
  category TEXT DEFAULT 'general', split_rule TEXT DEFAULT 'equal',   -- equal|weights|subset
  source TEXT DEFAULT 'self_reported',      -- verified|self_reported
  stripe_payment_intent_id TEXT, receipt_path TEXT, receipt_hash TEXT,
  status TEXT DEFAULT 'proposed',           -- proposed|agreed|disputed|resolved|settled
  created_at TEXT DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS expense_votes (
  id INTEGER PRIMARY KEY, expense_id INTEGER NOT NULL REFERENCES expenses(id),
  member_id INTEGER NOT NULL REFERENCES members(id),
  vote TEXT NOT NULL, created_at TEXT DEFAULT CURRENT_TIMESTAMP,     -- agree|dispute
  UNIQUE(expense_id, member_id));
CREATE TABLE IF NOT EXISTS split_weights (
  group_id INTEGER NOT NULL, category TEXT NOT NULL, member_id INTEGER NOT NULL,
  weight INTEGER NOT NULL, PRIMARY KEY (group_id, category, member_id));
CREATE TABLE IF NOT EXISTS settlements (
  id INTEGER PRIMARY KEY, group_id INTEGER NOT NULL REFERENCES groups(id),
  status TEXT DEFAULT 'collecting',          -- collecting|done
  created_at TEXT DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS settlement_lines (
  id INTEGER PRIMARY KEY, settlement_id INTEGER NOT NULL REFERENCES settlements(id),
  from_member_id INTEGER NOT NULL, to_member_id INTEGER NOT NULL, amount_cents INTEGER NOT NULL,
  checkout_url TEXT, stripe_payment_intent_id TEXT, stripe_transfer_id TEXT,
  status TEXT DEFAULT 'pending');            -- pending|paid|transferred|iou

-- SUBSCRIPTIONS MODE
CREATE TABLE IF NOT EXISTS services (
  id INTEGER PRIMARY KEY, group_id INTEGER NOT NULL REFERENCES groups(id),
  owner_member_id INTEGER NOT NULL REFERENCES members(id),
  name TEXT NOT NULL, total_cents INTEGER NOT NULL, seats INTEGER NOT NULL,
  renews_day INTEGER NOT NULL, share_cents INTEGER NOT NULL,
  stripe_product_id TEXT, stripe_price_id TEXT);
CREATE TABLE IF NOT EXISTS member_subscriptions (
  id INTEGER PRIMARY KEY, service_id INTEGER NOT NULL REFERENCES services(id),
  member_id INTEGER NOT NULL REFERENCES members(id), share_cents INTEGER NOT NULL,
  stripe_subscription_id TEXT, status TEXT DEFAULT 'pending',   -- pending|active|past_due|canceled
  last_paid_at TEXT, UNIQUE(service_id, member_id));

-- GROUP ORDER MODE (one person posts a menu, everyone picks and pays from their phone, nobody queues)
CREATE TABLE IF NOT EXISTS orders (
  id INTEGER PRIMARY KEY, title TEXT NOT NULL, organizer_name TEXT NOT NULL,
  restaurant_account_id TEXT NOT NULL, pickup_note TEXT,
  status TEXT DEFAULT 'open',               -- open|closed
  created_at TEXT DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS order_menu (
  id INTEGER PRIMARY KEY, order_id INTEGER NOT NULL REFERENCES orders(id),
  name TEXT NOT NULL, price_cents INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS order_people (
  id INTEGER PRIMARY KEY, order_id INTEGER NOT NULL REFERENCES orders(id),
  name TEXT NOT NULL, amount_cents INTEGER DEFAULT 0,
  checkout_session_id TEXT, stripe_payment_intent_id TEXT,
  status TEXT DEFAULT 'choosing',           -- choosing|paying|paid|picked_up
  pickup_code INTEGER,                      -- queue number, given when the payment lands
  created_at TEXT DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS order_picks (
  person_id INTEGER NOT NULL REFERENCES order_people(id),
  menu_item_id INTEGER NOT NULL REFERENCES order_menu(id),
  qty INTEGER NOT NULL CHECK (qty > 0), PRIMARY KEY (person_id, menu_item_id));

-- SHARED
CREATE TABLE IF NOT EXISTS ledger (
  id INTEGER PRIMARY KEY, prev_hash TEXT NOT NULL, entry_type TEXT NOT NULL,
  payload_json TEXT NOT NULL, stripe_id TEXT, hash TEXT NOT NULL,
  created_at TEXT DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS webhook_events (
  stripe_event_id TEXT PRIMARY KEY, type TEXT NOT NULL,
  received_at TEXT DEFAULT CURRENT_TIMESTAMP);
