import logging
import os
import re
from contextlib import asynccontextmanager
from datetime import datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from urllib.parse import urlencode

from dotenv import load_dotenv
from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse, Response
from markupsafe import Markup
from fastapi.templating import Jinja2Templates

from app import db, expenses, qr, receipts, splits

load_dotenv()
log = logging.getLogger(__name__)

BASE_URL = os.getenv("BASE_URL", "http://localhost:8000").rstrip("/")
RESTAURANT_ACCOUNT = os.getenv("RESTAURANT_ACCOUNT", "")


@asynccontextmanager
async def lifespan(app: FastAPI):
    db.init_db()
    yield


app = FastAPI(lifespan=lifespan)

try:
    from app.webhooks import router as webhook_router  # Omer's file; may not exist yet
    app.include_router(webhook_router)
except ImportError:
    pass

templates = Jinja2Templates(directory=str(Path(__file__).resolve().parent.parent / "templates"))
templates.env.filters["eur"] = lambda cents: f"€{(cents or 0) / 100:,.2f}"
# Status pill text: raw db statuses -> words people read ("past_due" -> "Payment failed")
STATUS_LABELS = {"past_due": "Payment failed", "iou": "IOU", "picked_up": "Picked up", "held": "Card held"}
templates.env.filters["label"] = lambda s: STATUS_LABELS.get(s or "", (s or "").replace("_", " ").capitalize())
# ---------------------------------------------------------------- brand + icons
# The Hekate logo (two flowing bands) and the line icons used instead of emoji, as inline SVG.
LOGO_BAND = ("M76 208H124C220 208 256 64 352 64H404Q416 64 416 76V132Q416 144 404 144H352"
             "C256 144 220 288 124 288H76Q64 288 64 276V220Q64 208 76 208Z")
LOGO_SVG = ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="40 40 400 400" fill="{fill}" aria-hidden="true">'
            f'<path d="{LOGO_BAND}"/><path transform="translate(0 128)" d="{LOGO_BAND}"/></svg>')
ICONS = {
    "receipt": '<path d="M6 3h12v18l-3-2-3 2-3-2-3 2z"/><path d="M9 8h6M9 12h6M9 16h3"/>',
    "bag": '<path d="M4 9h16l-1.5 11h-13z"/><path d="M8 9V7a4 4 0 0 1 8 0v2"/>',
    "home": '<path d="M3 11l9-7 9 7"/><path d="M5 9.5V20h5v-6h4v6h5V9.5"/>',
    "repeat": '<path d="M17 3l3 3-3 3"/><path d="M4 11V9a3 3 0 0 1 3-3h13"/><path d="M7 21l-3-3 3-3"/><path d="M20 13v2a3 3 0 0 1-3 3H4"/>',
    "ledger": '<path d="M5 3h11l3 3v15H5z"/><path d="M9 9h6M9 13h6M9 17h4"/>',
    "link": '<path d="M10 13a5 5 0 0 0 7.5.5l3-3a5 5 0 0 0-7-7l-1.7 1.7"/><path d="M14 11a5 5 0 0 0-7.5-.5l-3 3a5 5 0 0 0 7 7l1.7-1.7"/>',
    "pin": '<path d="M12 21s-7-6.2-7-11a7 7 0 0 1 14 0c0 4.8-7 11-7 11z"/><circle cx="12" cy="10" r="2.5"/>',
    "forward": '<path d="M4 6l7 6-7 6z"/><path d="M13 6l7 6-7 6z"/>',
    "play": '<rect x="3" y="5" width="18" height="14" rx="3"/><path d="M10 9.5v5l4.5-2.5z"/>',
    "check": '<path d="M5 12.5l4.5 4.5L19 7.5"/>',
    "users": '<circle cx="9" cy="8" r="3.5"/><path d="M2.5 20a6.5 6.5 0 0 1 13 0"/><path d="M16 4.5a3.5 3.5 0 0 1 0 7M18 14.5a6.5 6.5 0 0 1 3.5 5.5"/>',
}


def _icon(name: str, cls: str = "") -> Markup:
    return Markup(f'<svg class="ic {cls}" viewBox="0 0 24 24" aria-hidden="true">{ICONS[name]}</svg>')


templates.env.globals["icon"] = _icon
templates.env.globals["logo"] = Markup(LOGO_SVG.format(fill="currentColor"))
ASSETS = Path(__file__).resolve().parent / "assets"


@app.get("/favicon.svg", include_in_schema=False)
@app.get("/favicon.ico", include_in_schema=False)
def favicon():
    return Response(LOGO_SVG.format(fill="#5B4CF0"), media_type="image/svg+xml",
                    headers={"Cache-Control": "public, max-age=86400"})


@app.get("/apple-touch-icon.png", include_in_schema=False)
def apple_touch_icon():
    return FileResponse(ASSETS / "apple-touch-icon.png", media_type="image/png")


# Avatar colour class: stable per name, one of .avatar.c0 … .c4 in base.html
templates.env.filters["av"] = lambda name: f"c{sum(map(ord, name or '?')) % 5}"


# ---------------------------------------------------------------- helpers

def ledger_append(entry_type: str, payload: dict, stripe_id: str | None = None) -> None:
    """ledger.append is Omer's. Until it lands, log instead of failing the page."""
    try:
        from app import ledger
        ledger.append(entry_type, payload, stripe_id)
    except Exception as exc:
        log.warning("ledger.append(%s) skipped: %s", entry_type, exc)


def money_call(request: Request, fn_name: str, *args, **kwargs):
    """Call money.<fn_name>. Returns (result, None) or (None, error HTMLResponse)."""
    try:
        from app import money
        return getattr(money, fn_name)(*args, **kwargs), None
    except Exception as exc:
        log.exception("money.%s failed", fn_name)
        resp = templates.TemplateResponse(
            request, "error.html",
            {"title": f"money.{fn_name} failed", "error": f"{type(exc).__name__}: {exc}",
             "back": request.headers.get("referer", "/")},
            status_code=500,
        )
        return None, resp


ITEM_LINE = re.compile(r"^(?P<name>.+?)\s*[,;]\s*(?:EUR|€)?\s*(?P<price>\d+(?:[.,]\d{1,2})?)\s*(?:EUR|€)?$", re.I)


def parse_eur(text: str) -> int:
    """'12.50', '12,50', '€12' -> 1250 cents."""
    cleaned = (text or "").strip().replace("€", "").replace("EUR", "").replace(",", ".").strip()
    try:
        cents = int((Decimal(cleaned) * 100).quantize(Decimal(1)))
    except InvalidOperation:
        raise ValueError(f"Can't read amount {text!r}. Use e.g. 12.50.")
    if cents <= 0:
        raise ValueError("Amount must be more than 0.")
    return cents


def parse_items_text(text: str) -> list[dict]:
    """'Pizza Margherita, 9.50' one per line -> [{"name", "price_cents"}]."""
    items = []
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue
        m = ITEM_LINE.match(line)
        if not m:
            raise ValueError(f"Can't read line: {line!r}. Use 'Name, 9.50'.")
        try:
            cents = int((Decimal(m["price"].replace(",", ".")) * 100).quantize(Decimal(1)))
        except InvalidOperation:
            raise ValueError(f"Bad price on line: {line!r}")
        items.append({"name": m["name"].strip(), "price_cents": cents})
    return items


def get_bill(bill_id: int) -> dict:
    bill = db.query_one(
        "SELECT b.*, g.name AS name FROM bills b JOIN groups g ON g.id = b.group_id WHERE b.id = ?", (bill_id,)
    )
    if bill is None:
        raise HTTPException(404, "Bill not found")
    return bill


def get_member(bill: dict, member_id: int | None) -> dict | None:
    if member_id is None:
        return None
    return db.query_one("SELECT * FROM members WHERE id = ? AND group_id = ?", (member_id, bill["group_id"]))


def items_with_claims(bill_id: int) -> list[dict]:
    items = db.query("SELECT * FROM items WHERE bill_id = ? ORDER BY id", (bill_id,))
    rows = db.query(
        "SELECT c.item_id, m.id AS member_id, m.name FROM claims c JOIN members m ON m.id = c.member_id "
        "JOIN items i ON i.id = c.item_id WHERE i.bill_id = ? ORDER BY m.id",
        (bill_id,),
    )
    for item in items:
        item["claimers"] = [r for r in rows if r["item_id"] == item["id"]]
        item["claimer_ids"] = {r["member_id"] for r in item["claimers"]}
    return items


def share_payment(bill_id: int, member_id: int) -> dict | None:
    return db.query_one(
        "SELECT * FROM payments WHERE bill_id = ? AND member_id = ? AND kind = 'share' ORDER BY id DESC LIMIT 1",
        (bill_id, member_id),
    )


def progress_context(bill_id: int) -> dict:
    total = splits.bill_total(bill_id)
    paid_rows = db.query(
        "SELECT p.*, m.name FROM payments p LEFT JOIN members m ON m.id = p.member_id "
        "WHERE p.bill_id = ? AND p.kind = 'share' AND p.status IN ('paid', 'captured') ORDER BY p.id",
        (bill_id,),
    )
    paid = sum(p["amount_cents"] for p in paid_rows)
    hold = db.query_one(
        "SELECT * FROM payments WHERE bill_id = ? AND kind = 'hold' ORDER BY id DESC LIMIT 1", (bill_id,)
    )
    return {
        "total": total, "paid": paid, "paid_rows": paid_rows, "hold": hold,
        "pct": min(100, round(100 * paid / total)) if total else 0,
    }


def guest_items_context(bill: dict, member: dict) -> dict:
    shares = splits.split_bill(bill["id"])
    return {
        "bill": bill, "member": member, "items": items_with_claims(bill["id"]),
        "share": shares.get(member["id"], 0), "payment": share_payment(bill["id"], member["id"]),
    }


# ---------------------------------------------------------------- dashboard

def _start_links() -> dict:
    # Newest bill, so a bill you just made is always one tap away; first home/subs group (the seeded demo ones).
    bill = db.query_one(
        "SELECT b.id, g.name FROM bills b JOIN groups g ON g.id = b.group_id ORDER BY b.id DESC LIMIT 1")
    home = db.query_one("SELECT id, name FROM groups WHERE type = 'home' ORDER BY id LIMIT 1")
    subs = db.query_one("SELECT id, name FROM groups WHERE type = 'subscription' ORDER BY id LIMIT 1")
    return {"bill": bill, "home": home, "subs": subs}


@app.get("/")
def dashboard(request: Request):
    # App-style start screen (same phone shell and tab bar as every other page).
    return templates.TemplateResponse(request, "start.html", _start_links())


@app.get("/about")
def about(request: Request):
    # The marketing landing page, kept for the pitch.
    return templates.TemplateResponse(request, "landing.html", _start_links())


# ---------------------------------------------------------------- Table: host

@app.get("/t/")
@app.get("/t")
def table_index(request: Request):
    # The Table tab: every bill so far, newest first, with "New bill" on top.
    bills = db.query(
        "SELECT b.id, b.status, b.tip_pct, g.name, g.created_at, h.name AS host, "
        "COUNT(i.id) AS item_count, COALESCE(SUM(i.price_cents), 0) AS subtotal "
        "FROM bills b JOIN groups g ON g.id = b.group_id "
        "LEFT JOIN members h ON h.id = b.host_member_id LEFT JOIN items i ON i.bill_id = b.id "
        "GROUP BY b.id ORDER BY b.id DESC")
    for b in bills:
        b["total"] = b["subtotal"] + round(b["subtotal"] * b["tip_pct"] / 100)
        try:
            d = datetime.strptime((b["created_at"] or "")[:10], "%Y-%m-%d")
            b["day"] = f"{d.day} {d:%b}"
        except ValueError:
            b["day"] = ""
    return templates.TemplateResponse(request, "table_index.html", {"bills": bills})


@app.get("/t/new")
def table_new_form(request: Request):
    return templates.TemplateResponse(request, "table_new.html", {"form": {}, "error": None})


@app.post("/t/new")
async def table_new(
    request: Request,
    bill_name: str = Form(...),
    host_name: str = Form(...),
    tip_pct: int = Form(0),
    items_text: str = Form(""),
    receipt: UploadFile | None = File(None),
):
    form = {"bill_name": bill_name, "host_name": host_name, "tip_pct": tip_pct, "items_text": items_text}
    try:
        if tip_pct not in (0, 5, 10):
            raise ValueError("Tip must be 0, 5 or 10 %.")
        image = await receipt.read() if receipt and receipt.filename else b""
        if image:
            items = receipts.parse_receipt(image, receipt.content_type or "image/jpeg")
        else:
            items = parse_items_text(items_text)
        if not items:
            raise ValueError("Add at least one item or upload a receipt photo.")
    except ValueError as exc:
        return templates.TemplateResponse(request, "table_new.html", {"form": form, "error": str(exc)}, status_code=400)

    group_id = db.execute("INSERT INTO groups (name, type) VALUES (?, 'table')", (bill_name.strip(),))
    host_id = db.execute(
        "INSERT INTO members (group_id, name, role) VALUES (?, ?, 'owner')", (group_id, host_name.strip())
    )
    bill_id = db.execute(
        "INSERT INTO bills (group_id, host_member_id, restaurant_account_id, tip_pct) VALUES (?, ?, ?, ?)",
        (group_id, host_id, RESTAURANT_ACCOUNT, tip_pct),
    )
    for item in items:
        db.execute("INSERT INTO items (bill_id, name, price_cents) VALUES (?, ?, ?)",
                   (bill_id, item["name"], item["price_cents"]))
    ledger_append("bill_created", {
        "group_id": group_id, "bill_id": bill_id, "host_member_id": host_id, "tip_pct": tip_pct,
        "items": items, "source": "receipt" if image else "manual",
    })
    return RedirectResponse(f"/t/{bill_id}/host", status_code=303)


@app.get("/t/{bill_id}/host")
def table_host(request: Request, bill_id: int, partial: str | None = None):
    bill = get_bill(bill_id)
    ctx = {"bill": bill, "items": items_with_claims(bill_id), "unclaimed": splits.unclaimed_items(bill_id)}
    if partial == "items":
        return templates.TemplateResponse(request, "partials/host_items.html", ctx)
    guest_url = f"{BASE_URL}/t/{bill_id}"
    ctx.update({
        "guest_url": guest_url, "qr": qr.qr_data_uri(guest_url),
        "progress": progress_context(bill_id), "subtotal": splits.bill_subtotal(bill_id),
    })
    return templates.TemplateResponse(request, "table_host.html", ctx)


@app.post("/t/{bill_id}/hold")
def table_hold(request: Request, bill_id: int):
    get_bill(bill_id)
    url, err = money_call(request, "start_hold", bill_id)
    return err or RedirectResponse(url, status_code=303)


@app.post("/t/{bill_id}/leftovers")
def table_leftovers(bill_id: int):
    get_bill(bill_id)
    unclaimed = [i["id"] for i in splits.unclaimed_items(bill_id)]
    splits.split_leftovers_evenly(bill_id)
    ledger_append("leftovers_split", {"bill_id": bill_id, "item_ids": unclaimed})
    return RedirectResponse(f"/t/{bill_id}/host", status_code=303)


@app.post("/t/{bill_id}/close")
def table_close(request: Request, bill_id: int):
    bill = get_bill(bill_id)
    # money.capture_remainder closes the bill and writes the bill_closed / iou ledger rows itself.
    result, err = money_call(request, "capture_remainder", bill_id)
    if err:
        return err
    host = db.query_one("SELECT * FROM members WHERE id = ?", (bill["host_member_id"],))
    names = {m["id"]: m["name"] for m in db.query("SELECT id, name FROM members WHERE group_id = ?", (bill["group_id"],))}
    ious = [{"name": names.get(i["debtor"], f"#{i['debtor']}"), "cents": i["amount_cents"]} for i in result.get("ious", [])]
    return templates.TemplateResponse(request, "table_closed.html", {
        "bill": get_bill(bill_id), "host": host, "captured": result.get("captured_cents", 0), "ious": ious})


@app.get("/t/{bill_id}/progress", response_class=HTMLResponse)
def table_progress(request: Request, bill_id: int):
    bill = get_bill(bill_id)
    return templates.TemplateResponse(request, "partials/progress.html", {"bill": bill, "progress": progress_context(bill_id)})


# ---------------------------------------------------------------- Table: guests

@app.get("/t/{bill_id}")
def table_guest(request: Request, bill_id: int, m: int | None = None):
    bill = get_bill(bill_id)
    member = get_member(bill, m)
    if member is None:
        return templates.TemplateResponse(request, "table_join.html", {"bill": bill})
    return templates.TemplateResponse(request, "table_guest.html", guest_items_context(bill, member))


@app.post("/t/{bill_id}/join")
def table_join(bill_id: int, name: str = Form(...)):
    bill = get_bill(bill_id)
    member_id = db.execute("INSERT INTO members (group_id, name) VALUES (?, ?)", (bill["group_id"], name.strip()))
    ledger_append("member_joined", {"group_id": bill["group_id"], "bill_id": bill_id, "member_id": member_id})
    return RedirectResponse(f"/t/{bill_id}?m={member_id}", status_code=303)


@app.post("/t/{bill_id}/claim/{item_id}", response_class=HTMLResponse)
def table_claim(request: Request, bill_id: int, item_id: int, m: int):
    bill = get_bill(bill_id)
    member = get_member(bill, m)
    item = db.query_one("SELECT * FROM items WHERE id = ? AND bill_id = ?", (item_id, bill_id))
    if member is None or item is None:
        raise HTTPException(404, "Unknown member or item")
    if bill["status"] == "closed":
        raise HTTPException(409, "Bill is closed")
    existing = db.query_one("SELECT id FROM claims WHERE item_id = ? AND member_id = ?", (item_id, m))
    if existing:
        db.execute("DELETE FROM claims WHERE id = ?", (existing["id"],))
        ledger_append("item_unclaimed", {"bill_id": bill_id, "item_id": item_id, "member_id": m})
    else:
        db.execute("INSERT INTO claims (item_id, member_id) VALUES (?, ?)", (item_id, m))
        ledger_append("item_claimed", {"bill_id": bill_id, "item_id": item_id, "member_id": m})
    return templates.TemplateResponse(request, "partials/guest_items.html", guest_items_context(bill, member))


@app.post("/t/{bill_id}/pay")
def table_pay(request: Request, bill_id: int, m: int):
    bill = get_bill(bill_id)
    if get_member(bill, m) is None:
        raise HTTPException(404, "Unknown member")
    url, err = money_call(request, "create_share_checkout", bill_id, m)
    return err or RedirectResponse(url, status_code=303)


# ---------------------------------------------------------------- Home

def get_group(group_id: int, type_: str) -> dict:
    group = db.query_one("SELECT * FROM groups WHERE id = ? AND type = ?", (group_id, type_))
    if group is None:
        raise HTTPException(404, "Group not found")
    return group


def home_url(group_id: int, m: int | None, **extra) -> str:
    params = urlencode({k: v for k, v in {"m": m, **extra}.items() if v is not None})
    return f"/h/{group_id}" + (f"?{params}" if params else "")


def settlement_context(group_id: int, settlement_id: int | None = None) -> dict:
    if settlement_id is None:
        s = db.query_one("SELECT * FROM settlements WHERE group_id = ? ORDER BY id DESC LIMIT 1", (group_id,))
    else:
        s = db.query_one("SELECT * FROM settlements WHERE id = ? AND group_id = ?", (settlement_id, group_id))
    if s is None:
        return {"settlement": None, "lines": []}
    lines = db.query(
        "SELECT l.*, f.name AS from_name, t.name AS to_name FROM settlement_lines l "
        "JOIN members f ON f.id = l.from_member_id JOIN members t ON t.id = l.to_member_id "
        "WHERE l.settlement_id = ? ORDER BY l.id", (s["id"],))
    return {"settlement": s, "lines": lines}


@app.get("/h/")
def home_index(request: Request):
    groups = db.query("SELECT * FROM groups WHERE type = 'home' ORDER BY id")
    return templates.TemplateResponse(request, "home_index.html", {"groups": groups, "error": None})


@app.post("/h/")
def home_create(request: Request, name: str = Form(...), members: str = Form(...)):
    names = [n.strip() for n in members.split(",") if n.strip()]
    if len(names) < 2:
        groups = db.query("SELECT * FROM groups WHERE type = 'home' ORDER BY id")
        return templates.TemplateResponse(request, "home_index.html",
                                          {"groups": groups, "error": "Add at least two flatmates."}, status_code=400)
    group_id = db.execute("INSERT INTO groups (name, type) VALUES (?, 'home')", (name.strip(),))
    for i, n in enumerate(names):
        db.execute("INSERT INTO members (group_id, name, role) VALUES (?, ?, ?)",
                   (group_id, n, "owner" if i == 0 else "member"))
    ledger_append("group_created", {"group_id": group_id, "type": "home", "members": names})
    return RedirectResponse(f"/h/{group_id}", status_code=303)


@app.get("/h/{group_id}")
def home_page(request: Request, group_id: int, m: int | None = None, error: str | None = None):
    group = get_group(group_id, "home")
    members = db.query("SELECT * FROM members WHERE group_id = ? AND status = 'active' ORDER BY id", (group_id,))
    if not members:
        raise HTTPException(404, "Group has no members")
    names = {mm["id"]: mm["name"] for mm in members}
    if m not in names:
        return RedirectResponse(home_url(group_id, members[0]["id"]), status_code=303)
    expenses.auto_agree()  # the real 48 h rule; the demo button just moves the clock

    feed = db.query("SELECT * FROM expenses WHERE group_id = ? ORDER BY id DESC", (group_id,))
    votes = db.query(
        "SELECT v.* FROM expense_votes v JOIN expenses e ON e.id = v.expense_id WHERE e.group_id = ?", (group_id,))
    for e in feed:
        e["payer"] = names.get(e["paid_by_member_id"], "?")
        e["votes"] = [{"name": names.get(v["member_id"], "?"), "vote": v["vote"]} for v in votes if v["expense_id"] == e["id"]]
        e["my_vote"] = next((v["vote"] for v in votes if v["expense_id"] == e["id"] and v["member_id"] == m), None)

    bal = splits.balances(group_id)
    try:
        from app import money
        payouts = money.payout_status(m)  # none | pending | ready
    except Exception:
        log.exception("payout_status failed")
        payouts = None
    ctx = {
        "group": group, "members": members, "m": m, "me": names[m], "feed": feed, "error": error,
        "payouts": payouts,
        "balances": [{"name": names.get(mid, "?"), "cents": c} for mid, c in bal.items()],
        "plan": [{"from": names.get(f, "?"), "to": names.get(t, "?"), "cents": c} for f, t, c in splits.net_balances(group_id)],
        **settlement_context(group_id),
    }
    return templates.TemplateResponse(request, "home.html", ctx)


# ---------------------------------------------------------------- Payouts (receive money)

@app.get("/payouts/{member_id}")
def payouts_start(request: Request, member_id: int):
    # Also Stripe's refresh_url: opening it again makes a fresh onboarding link.
    url, err = money_call(request, "payout_onboarding_url", member_id)
    return err or RedirectResponse(url, status_code=303)


@app.get("/payouts/{member_id}/done")
def payouts_done(request: Request, member_id: int):
    url, err = money_call(request, "payout_return_url", member_id)
    return err or RedirectResponse(url, status_code=303)


@app.post("/h/{group_id}/expense")
async def home_add_expense(
    request: Request, group_id: int, m: int,
    description: str = Form(""), amount: str = Form(""), category: str = Form("general"),
    split_rule: str = Form("equal"), receipt: UploadFile | None = File(None),
):
    get_group(group_id, "home")
    try:
        image = await receipt.read() if receipt and receipt.filename else b""
        receipt_path = receipt_hash = None
        if image:
            items = receipts.parse_receipt(image, receipt.content_type or "image/jpeg")
            receipt_path, receipt_hash = expenses.save_receipt(image, Path(receipt.filename).suffix or ".jpg")
            amount_cents = parse_eur(amount) if amount.strip() else sum(i["price_cents"] for i in items)
            description = description.strip() or f"Receipt: {', '.join(i['name'] for i in items[:3])}" + ("…" if len(items) > 3 else "")
        else:
            amount_cents = parse_eur(amount)
        if not description.strip():
            raise ValueError("Add a description.")
        expenses.propose(group_id, m, description.strip(), amount_cents, category.strip().lower() or "general",
                         split_rule, receipt_path=receipt_path, receipt_hash=receipt_hash)
    except ValueError as exc:
        return RedirectResponse(home_url(group_id, m, error=str(exc)), status_code=303)
    return RedirectResponse(home_url(group_id, m), status_code=303)


@app.post("/h/{group_id}/vote/{expense_id}")
def home_vote(group_id: int, expense_id: int, m: int, vote: str = Form(...)):
    try:
        expenses.vote(expense_id, m, vote)
    except ValueError as exc:
        return RedirectResponse(home_url(group_id, m, error=str(exc)), status_code=303)
    return RedirectResponse(home_url(group_id, m), status_code=303)


@app.post("/h/{group_id}/resolve/{expense_id}")
def home_resolve(group_id: int, expense_id: int, m: int):
    try:
        expenses.resolve(expense_id)
    except ValueError as exc:
        return RedirectResponse(home_url(group_id, m, error=str(exc)), status_code=303)
    return RedirectResponse(home_url(group_id, m), status_code=303)


@app.post("/h/{group_id}/buy")
def home_buy(request: Request, group_id: int, m: int, description: str = Form(...), amount: str = Form(...)):
    get_group(group_id, "home")
    try:
        amount_cents = parse_eur(amount)
    except ValueError as exc:
        return RedirectResponse(home_url(group_id, m, error=str(exc)), status_code=303)
    # money inserts the verified expense row; the webhook stores the PaymentIntent once Checkout completes.
    url, err = money_call(request, "create_house_purchase_checkout", group_id, m, description.strip(), amount_cents)
    return err or RedirectResponse(url, status_code=303)


@app.post("/h/{group_id}/settle")
def home_settle(request: Request, group_id: int, m: int):
    get_group(group_id, "home")
    settlement_id, err = money_call(request, "settle", group_id)
    return err or RedirectResponse(home_url(group_id, m), status_code=303)


@app.get("/h/{group_id}/settlement", response_class=HTMLResponse)
def home_settlement_partial(request: Request, group_id: int):
    get_group(group_id, "home")
    return templates.TemplateResponse(request, "partials/settlement.html", settlement_context(group_id))


@app.post("/h/{group_id}/fastforward")
def home_fast_forward(group_id: int, m: int):
    get_group(group_id, "home")
    expenses.fast_forward_48h(group_id)
    return RedirectResponse(home_url(group_id, m), status_code=303)


# ---------------------------------------------------------------- Subscriptions

def subs_url(group_id: int, **extra) -> str:
    params = urlencode({k: v for k, v in extra.items() if v is not None})
    return f"/s/{group_id}" + (f"?{params}" if params else "")


def services_context(group_id: int) -> dict:
    members = db.query("SELECT * FROM members WHERE group_id = ? AND status = 'active' ORDER BY id", (group_id,))
    services = db.query("SELECT * FROM services WHERE group_id = ? ORDER BY id", (group_id,))
    subs = db.query(
        "SELECT ms.* FROM member_subscriptions ms JOIN services s ON s.id = ms.service_id WHERE s.group_id = ?",
        (group_id,))
    for svc in services:
        rows = []
        for mem in members:
            if mem["id"] == svc["owner_member_id"]:
                continue
            sub = next((x for x in subs if x["service_id"] == svc["id"] and x["member_id"] == mem["id"]), None)
            rows.append({"member": mem, "sub": sub})
        svc["rows"] = rows
        svc["owner"] = next((mm["name"] for mm in members if mm["id"] == svc["owner_member_id"]), "?")
    return {"members": members, "services": services, "group_id": group_id}


@app.get("/s/")
def subs_index(request: Request):
    groups = db.query("SELECT * FROM groups WHERE type = 'subscription' ORDER BY id")
    return templates.TemplateResponse(request, "subs_index.html", {"groups": groups, "error": None})


@app.post("/s/")
def subs_create(request: Request, name: str = Form(...), members: str = Form(...)):
    names = [n.strip() for n in members.split(",") if n.strip()]
    if len(names) < 2:
        groups = db.query("SELECT * FROM groups WHERE type = 'subscription' ORDER BY id")
        return templates.TemplateResponse(request, "subs_index.html",
                                          {"groups": groups, "error": "Add the owner plus at least one member."},
                                          status_code=400)
    group_id = db.execute("INSERT INTO groups (name, type) VALUES (?, 'subscription')", (name.strip(),))
    for i, n in enumerate(names):
        db.execute("INSERT INTO members (group_id, name, role) VALUES (?, ?, ?)",
                   (group_id, n, "owner" if i == 0 else "member"))
    ledger_append("group_created", {"group_id": group_id, "type": "subscription", "members": names})
    return RedirectResponse(f"/s/{group_id}", status_code=303)


@app.get("/s/{group_id}")
def subs_page(request: Request, group_id: int, error: str | None = None, joined: str | None = None):
    group = get_group(group_id, "subscription")
    owner = db.query_one(
        "SELECT * FROM members WHERE group_id = ? AND role = 'owner' ORDER BY id LIMIT 1", (group_id,))
    return templates.TemplateResponse(request, "subs.html", {
        "group": group, "owner": owner, "error": error, "joined": joined, **services_context(group_id)})


@app.get("/s/{group_id}/services", response_class=HTMLResponse)
def subs_services_partial(request: Request, group_id: int):
    get_group(group_id, "subscription")
    return templates.TemplateResponse(request, "partials/services.html", services_context(group_id))


@app.post("/s/{group_id}/service")
def subs_add_service(request: Request, group_id: int, name: str = Form(...), total: str = Form(...),
                     seats: int = Form(...), renews_day: int = Form(...)):
    get_group(group_id, "subscription")
    owner = db.query_one(
        "SELECT * FROM members WHERE group_id = ? AND role = 'owner' ORDER BY id LIMIT 1", (group_id,))
    try:
        total_cents = parse_eur(total)
        if seats < 2:
            raise ValueError("A shared plan needs at least 2 seats.")
        if not 1 <= renews_day <= 28:
            raise ValueError("Renewal day must be between 1 and 28.")
        if owner is None:
            raise ValueError("This group has no owner.")
    except ValueError as exc:
        return RedirectResponse(subs_url(group_id, error=str(exc)), status_code=303)
    _, err = money_call(request, "create_service", group_id, owner["id"], name.strip(), total_cents, seats, renews_day)
    return err or RedirectResponse(subs_url(group_id), status_code=303)


@app.post("/s/{group_id}/join/{service_id}")
def subs_join(request: Request, group_id: int, service_id: int, m: int):
    url, err = money_call(request, "subscribe", m, service_id)
    return err or RedirectResponse(url, status_code=303)


@app.post("/s/{group_id}/leave/{service_id}")
def subs_leave(request: Request, group_id: int, service_id: int, m: int):
    _, err = money_call(request, "cancel", m, service_id)
    return err or RedirectResponse(subs_url(group_id), status_code=303)


@app.get("/s/{group_id}/portal")
def subs_portal(request: Request, group_id: int, m: int):
    url, err = money_call(request, "portal_url", m)
    return err or RedirectResponse(url, status_code=303)


@app.post("/s/{group_id}/price/{service_id}")
def subs_change_price(request: Request, group_id: int, service_id: int, total: str = Form(...)):
    try:
        total_cents = parse_eur(total)
    except ValueError as exc:
        return RedirectResponse(subs_url(group_id, error=str(exc)), status_code=303)
    _, err = money_call(request, "change_price", service_id, total_cents)
    return err or RedirectResponse(subs_url(group_id), status_code=303)


@app.post("/s/{group_id}/advance")
def subs_advance(request: Request, group_id: int):
    _, err = money_call(request, "advance_clock", 31)
    return err or RedirectResponse(subs_url(group_id), status_code=303)


# ---------------------------------------------------------------- Group order
# One person posts the menu (like the lunch poll in the group chat); everyone picks their dishes and
# pays the restaurant from their phone, gets a pickup number, and nobody queues at the cashier.

def get_order(order_id: int) -> dict:
    order = db.query_one("SELECT * FROM orders WHERE id = ?", (order_id,))
    if order is None:
        raise HTTPException(404, "Order not found")
    return order


def order_tally(order_id: int) -> dict:
    """Poll-style count per dish (paid people only), the people list and the kitchen summary."""
    menu = db.query(
        "SELECT m.id, m.name, m.price_cents, "
        "COALESCE(SUM(CASE WHEN p.status IN ('paid', 'picked_up') THEN k.qty END), 0) AS paid_qty "
        "FROM order_menu m LEFT JOIN order_picks k ON k.menu_item_id = m.id "
        "LEFT JOIN order_people p ON p.id = k.person_id WHERE m.order_id = ? GROUP BY m.id ORDER BY m.id",
        (order_id,))
    top = max([m["paid_qty"] for m in menu] or [0])
    for m in menu:
        m["pct"] = round(100 * m["paid_qty"] / top) if top else 0
    people = db.query("SELECT * FROM order_people WHERE order_id = ? "
                      "ORDER BY pickup_code IS NULL, pickup_code, id", (order_id,))
    picks = db.query(
        "SELECT k.person_id, k.qty, m.name FROM order_picks k JOIN order_menu m ON m.id = k.menu_item_id "
        "JOIN order_people p ON p.id = k.person_id WHERE p.order_id = ? ORDER BY m.id", (order_id,))
    for person in people:
        person["dishes"] = ", ".join(f"{k['qty']}× {k['name']}" if k["qty"] > 1 else k["name"]
                                     for k in picks if k["person_id"] == person["id"])
    paid = [x for x in people if x["status"] in ("paid", "picked_up")]
    return {
        "menu": menu, "people": people,
        "paid_count": len(paid), "paid_cents": sum(x["amount_cents"] or 0 for x in paid),
        "picked_up": sum(1 for x in people if x["status"] == "picked_up"),
        "dish_count": sum(m["paid_qty"] for m in menu),
        "kitchen": "\n".join(f"{m['paid_qty']}× {m['name']}" for m in menu if m["paid_qty"]),
    }


def person_dishes(person_id: int) -> str:
    rows = db.query("SELECT k.qty, m.name FROM order_picks k JOIN order_menu m ON m.id = k.menu_item_id "
                    "WHERE k.person_id = ? ORDER BY m.id", (person_id,))
    return ", ".join(f"{r['qty']}× {r['name']}" if r["qty"] > 1 else r["name"] for r in rows)


@app.get("/o/")
@app.get("/o")
def order_index(request: Request):
    orders = db.query(
        "SELECT o.*, (SELECT COUNT(*) FROM order_people p WHERE p.order_id = o.id "
        "AND p.status IN ('paid', 'picked_up')) AS paid_count FROM orders o ORDER BY o.id DESC")
    return templates.TemplateResponse(request, "order_index.html", {"orders": orders, "form": {}, "error": None})


@app.post("/o/")
async def order_new(
    request: Request,
    title: str = Form(...),
    organizer_name: str = Form(...),
    menu_text: str = Form(""),
    pickup_note: str = Form(""),
    menu_photo: UploadFile | None = File(None),
):
    form = {"title": title, "organizer_name": organizer_name, "menu_text": menu_text, "pickup_note": pickup_note}
    try:
        image = await menu_photo.read() if menu_photo and menu_photo.filename else b""
        dishes = (receipts.parse_receipt(image, menu_photo.content_type or "image/jpeg") if image
                  else parse_items_text(menu_text))
        if not dishes:
            raise ValueError("Add at least one dish, or a photo of the menu.")
    except ValueError as exc:
        orders = db.query("SELECT o.*, 0 AS paid_count FROM orders o ORDER BY o.id DESC")
        return templates.TemplateResponse(request, "order_index.html",
                                          {"orders": orders, "form": form, "error": str(exc)}, status_code=400)
    order_id = db.execute(
        "INSERT INTO orders (title, organizer_name, restaurant_account_id, pickup_note) VALUES (?, ?, ?, ?)",
        (title.strip(), organizer_name.strip(), RESTAURANT_ACCOUNT, pickup_note.strip() or None))
    for d in dishes:
        db.execute("INSERT INTO order_menu (order_id, name, price_cents) VALUES (?, ?, ?)",
                   (order_id, d["name"], d["price_cents"]))
    ledger_append("order_created", {"order_id": order_id, "organizer": organizer_name.strip(), "dishes": len(dishes)})
    return RedirectResponse(f"/o/{order_id}/host", status_code=303)


@app.get("/o/{order_id}/host")
def order_host(request: Request, order_id: int):
    order = get_order(order_id)
    link = f"{BASE_URL}/o/{order_id}"
    return templates.TemplateResponse(request, "order_host.html", {
        "order": order, "link": link, "qr": qr.qr_data_uri(link), **order_tally(order_id)})


@app.get("/o/{order_id}/tally", response_class=HTMLResponse)
def order_tally_partial(request: Request, order_id: int):
    return templates.TemplateResponse(request, "partials/order_tally.html",
                                      {"order": get_order(order_id), **order_tally(order_id)})


@app.post("/o/{order_id}/close")
def order_close(order_id: int):
    order = get_order(order_id)
    if order["status"] == "open":
        db.execute("UPDATE orders SET status = 'closed' WHERE id = ?", (order_id,))
        ledger_append("order_closed", {"order_id": order_id, "people": order_tally(order_id)["paid_count"]})
    return RedirectResponse(f"/o/{order_id}/host", status_code=303)


@app.post("/o/{order_id}/reopen")
def order_reopen(order_id: int):
    get_order(order_id)
    db.execute("UPDATE orders SET status = 'open' WHERE id = ?", (order_id,))
    return RedirectResponse(f"/o/{order_id}/host", status_code=303)


@app.post("/o/{order_id}/pickup/{person_id}")
def order_pickup(order_id: int, person_id: int):
    person = db.query_one("SELECT * FROM order_people WHERE id = ? AND order_id = ?", (person_id, order_id))
    if person and person["status"] == "paid":
        db.execute("UPDATE order_people SET status = 'picked_up' WHERE id = ?", (person_id,))
        ledger_append("order_picked_up", {"order_id": order_id, "person_id": person_id,
                                          "pickup_code": person["pickup_code"]})
    return RedirectResponse(f"/o/{order_id}/host#people", status_code=303)


@app.get("/o/{order_id}")
def order_guest(request: Request, order_id: int, p: int | None = None, error: str | None = None):
    order = get_order(order_id)
    person = db.query_one("SELECT * FROM order_people WHERE id = ? AND order_id = ?", (p, order_id)) if p else None
    if person is None:
        return templates.TemplateResponse(request, "order_join.html",
                                          {"order": order, "count": order_tally(order_id)["paid_count"]})
    menu = db.query("SELECT * FROM order_menu WHERE order_id = ? ORDER BY id", (order_id,))
    picked = {r["menu_item_id"]: r["qty"] for r in db.query(
        "SELECT menu_item_id, qty FROM order_picks WHERE person_id = ?", (person["id"],))}
    return templates.TemplateResponse(request, "order_guest.html", {
        "order": order, "person": person, "menu": menu, "picked": picked, "error": error,
        "dishes": person_dishes(person["id"]),
        "total": sum(m["price_cents"] * picked.get(m["id"], 0) for m in menu)})


@app.post("/o/{order_id}/join")
def order_join(order_id: int, name: str = Form(...)):
    order = get_order(order_id)
    if order["status"] != "open":
        return RedirectResponse(f"/o/{order_id}", status_code=303)
    person_id = db.execute("INSERT INTO order_people (order_id, name) VALUES (?, ?)", (order_id, name.strip()))
    return RedirectResponse(f"/o/{order_id}?p={person_id}", status_code=303)


@app.post("/o/{order_id}/pay")
async def order_pay(request: Request, order_id: int, p: int):
    order = get_order(order_id)
    person = db.query_one("SELECT * FROM order_people WHERE id = ? AND order_id = ?", (p, order_id))
    if person is None:
        raise HTTPException(404, "Not in this order")
    if person["status"] in ("paid", "picked_up"):
        return RedirectResponse(f"/o/{order_id}?p={p}", status_code=303)
    form = await request.form()
    menu_ids = {m["id"] for m in db.query("SELECT id FROM order_menu WHERE order_id = ?", (order_id,))}
    picks = {}
    for key, value in form.items():
        if key.startswith("qty_"):
            try:
                item_id, qty = int(key[4:]), int(value or 0)
            except ValueError:
                continue
            if item_id in menu_ids and 0 < qty <= 20:
                picks[item_id] = qty
    db.execute("DELETE FROM order_picks WHERE person_id = ?", (p,))
    for item_id, qty in picks.items():
        db.execute("INSERT INTO order_picks (person_id, menu_item_id, qty) VALUES (?, ?, ?)", (p, item_id, qty))
    if not picks:
        return RedirectResponse(f"/o/{order_id}?p={p}&error=pick", status_code=303)
    if order["status"] != "open":
        return RedirectResponse(f"/o/{order_id}?p={p}&error=closed", status_code=303)
    url, err = money_call(request, "create_order_checkout", p)
    return err or RedirectResponse(url, status_code=303)


@app.get("/o/{order_id}/me", response_class=HTMLResponse)
def order_me_partial(request: Request, order_id: int, p: int):
    # Polled on the guest page right after Checkout, until the webhook has given a pickup number.
    person = db.query_one("SELECT * FROM order_people WHERE id = ? AND order_id = ?", (p, order_id))
    if person is None:
        raise HTTPException(404)
    return templates.TemplateResponse(request, "partials/order_ticket.html",
                                      {"order": get_order(order_id), "person": person,
                                       "dishes": person_dishes(person["id"])})


# ---------------------------------------------------------------- Ledger

STRIPE_SEARCH = "https://dashboard.stripe.com/test/search?query="


def ledger_module():
    try:
        from app import ledger
        return ledger
    except ImportError:
        return None


MONEY_ENTRIES = {"hold_authorized", "share_paid", "bill_closed", "house_purchase", "settlement_paid", "transfer_sent",
                 "member_subscribed", "invoice_paid", "order_paid"}
PROBLEM_ENTRIES = {"iou", "invoice_failed", "expense_disputed"}


def _ledger_lookups() -> dict:
    """Names for every id a ledger payload can mention, loaded once per page."""
    def names(sql):
        return {r["id"]: r["name"] for r in db.query(sql)}
    return {
        "member": names("SELECT id, name FROM members"),
        "group": names("SELECT id, name FROM groups"),
        "bill": names("SELECT b.id, g.name FROM bills b JOIN groups g ON g.id = b.group_id"),
        "item": names("SELECT id, name FROM items"),
        "expense": names("SELECT id, description AS name FROM expenses"),
        "service": names("SELECT id, name FROM services"),
        "order": names("SELECT id, title AS name FROM orders"),
        "person": names("SELECT id, name FROM order_people"),
    }


def describe_entry(entry_type: str, p: dict, L: dict) -> dict:
    """One ledger entry as a plain sentence: {"text", "cents", "kind"} (kind: money | problem | activity)."""
    def n(kind, key):
        return L[kind].get(p.get(key), f"{kind} #{p.get(key)}" if p.get(key) is not None else "someone")
    mem, bill, exp, svc, grp = (lambda k="member_id": n("member", k)), (lambda: n("bill", "bill_id")), \
        (lambda: n("expense", "expense_id")), (lambda: n("service", "service_id")), (lambda: n("group", "group_id"))
    cents = p.get("amount_cents")
    text = {
        "demo_seeded": lambda: "Demo data loaded",
        "group_created": lambda: f"{grp()} created" + (f" with {', '.join(p['members'])}" if p.get("members") else ""),
        "bill_created": lambda: f"{n('member', 'host_member_id')} opened {bill()} · {len(p.get('items') or [])} items"
                                + (" read from a receipt photo" if p.get("source") == "receipt" else ""),
        "member_joined": lambda: f"{mem()} joined {bill()}",
        "item_claimed": lambda: f"{mem()} had the {n('item', 'item_id')}",
        "item_unclaimed": lambda: f"{mem()} removed the {n('item', 'item_id')}",
        "leftovers_split": lambda: f"Unclaimed items at {bill()} split between everyone",
        "hold_authorized": lambda: f"{mem()}'s card is holding the bill at {bill()}",
        "share_paid": lambda: f"{mem()} paid their share at {bill()}",
        "bill_closed": lambda: f"{bill()} closed · host's card charged for the rest",
        "iou": lambda: f"{n('member', 'debtor')} owes {n('member', 'creditor')}",
        "expense_proposed": lambda: f"{n('member', 'paid_by')} added {p.get('description') or exp()}",
        "expense_voted": lambda: f"{mem()} {'agreed to' if p.get('vote') == 'agree' else 'disputed'} {exp()}",
        "expense_agreed": lambda: f"{exp()} agreed by everyone",
        "expense_disputed": lambda: f"{exp()} disputed",
        "expense_resolved": lambda: f"{exp()} resolved",
        "house_purchase": lambda: f"{mem()} bought {exp()} for the house",
        "settlement_created": lambda: f"Settle-up started in {grp()} · {len(p.get('lines') or [])} payment(s)",
        "settlement_paid": lambda: f"{n('member', 'from_member')} paid their settle-up",
        "transfer_sent": lambda: f"Money sent to {n('member', 'to_member')}",
        "service_created": lambda: f"{p.get('name') or svc()} added · {p.get('seats')} seats",
        "member_subscribed": lambda: f"{mem()} joined {svc()}",
        "invoice_paid": lambda: f"{mem()} paid their {svc()} share",
        "invoice_failed": lambda: f"{mem()}'s card failed for {svc()}",
        "subscription_canceled": lambda: f"{mem()} left {svc()}",
        "price_changed": lambda: f"{svc()} price changed",
        "clock_advanced": lambda: f"Demo: billing clock moved {p.get('days')} days ahead",
        "payouts_started": lambda: f"{mem()} started payout setup",
        "payouts_ready": lambda: f"{mem()} can now receive money",
        "order_created": lambda: f"{p.get('organizer') or 'Someone'} started the group order {n('order', 'order_id')}"
                                 f" · {p.get('dishes')} dishes",
        "order_paid": lambda: f"{n('person', 'person_id')} paid for their order at {n('order', 'order_id')}"
                              f" · pickup #{p.get('pickup_code')}",
        "order_closed": lambda: f"Ordering closed for {n('order', 'order_id')} · {p.get('people')} people paid",
        "order_picked_up": lambda: f"{n('person', 'person_id')} picked up order #{p.get('pickup_code')}",
    }.get(entry_type)
    if entry_type == "bill_closed":
        cents = p.get("captured_cents")
    elif entry_type in ("service_created", "price_changed"):
        cents = p.get("total_cents") or p.get("new_total_cents")
    try:
        sentence = text() if text else entry_type.replace("_", " ").capitalize()
    except Exception:  # an odd payload must never break the page
        sentence = entry_type.replace("_", " ").capitalize()
    kind = "money" if entry_type in MONEY_ENTRIES else "problem" if entry_type in PROBLEM_ENTRIES else "activity"
    return {"text": sentence, "cents": cents, "kind": kind}


@app.get("/ledger")
def ledger_page(request: Request, verified: str | None = None, bad: int | None = None, tampered: int | None = None,
                show: str = "all"):
    lg = ledger_module()
    rows = lg.entries() if lg else []
    lookups = _ledger_lookups() if rows else {}
    for r in rows:
        r.update(describe_entry(r["entry_type"], r.get("payload") or {}, lookups))
        r["day"], _, r["time"] = (r["created_at"] or "").partition(" ")
    total = len(rows)
    if show in ("money", "problem"):
        rows = [r for r in rows if r["kind"] == show]
    return templates.TemplateResponse(request, "ledger.html", {
        "rows": rows, "total": total, "show": show, "available": lg is not None, "verified": verified,
        "bad": bad, "tampered": tampered, "stripe_search": STRIPE_SEARCH})


@app.post("/ledger/verify")
def ledger_verify():
    lg = ledger_module()
    if lg is None:
        return RedirectResponse("/ledger", status_code=303)
    ok, bad_id = lg.verify()
    return RedirectResponse("/ledger?verified=ok" if ok else f"/ledger?verified=bad&bad={bad_id}", status_code=303)


@app.post("/ledger/tamper")
def ledger_tamper():
    lg = ledger_module()
    ids = [r["id"] for r in db.query("SELECT id FROM ledger ORDER BY id")]
    if lg is None or not ids:
        return RedirectResponse("/ledger", status_code=303)
    row_id = ids[len(ids) // 2]
    lg.tamper(row_id)
    return RedirectResponse(f"/ledger?tampered={row_id}", status_code=303)
