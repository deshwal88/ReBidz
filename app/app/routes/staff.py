"""Staff and owner pages: Items (new / relist / scheduled / sold), scheduling, new listings,
the pickup queue, and cancelling auctions."""
from datetime import datetime
from zoneinfo import ZoneInfo

from flask import Blueprint, abort, flash, redirect, render_template, request, url_for
from flask_login import current_user

from ..auth import role_required
from ..db import get_conn, query
from ..services.auctions import (BidError, STAFF_ROLES, cancel_auction, close_expired, complete_pickup,
                                 mark_no_show, schedule_auction, suggested_opening)

bp = Blueprint("staff", __name__)
NY = ZoneInfo("America/New_York")
PAGE = 30
TABS = ("new", "relist", "scheduled", "sold")


# ---------------------------------------------------------------- Items
@bp.route("/items")
@role_required(*STAFF_ROLES)
def items():
    close_expired()
    tab = request.args.get("tab", "new")
    if tab not in TABS:
        tab = "new"
    q = request.args.get("q", "").strip()
    cat = request.args.get("category", type=int)
    page = max(1, request.args.get("page", 1, type=int))
    where, params = [], []
    if q:
        where.append("i.search @@ plainto_tsquery('english', %s)"); params.append(q)
    if cat:
        where.append("i.category_id = %s"); params.append(cat)
    extra = "".join(" AND " + w for w in where)
    limit = [PAGE + 1, (page - 1) * PAGE]          # fetch one extra row to know if there is a next page

    if tab in ("new", "relist"):
        # last_*: the item's most recent auction, so relist rows show how it went last time
        rows = query(f"""
            SELECT i.item_id, i.title, i.brand, i.item_condition, i.cost_cents, i.photo_url, i.item_status, i.created_at,
                   c.name AS category, la.auction_id AS last_auction_id, la.opening_cents AS last_opening,
                   la.status AS last_status, la.end_at AS last_end, la.bid_count AS last_bids
            FROM items i JOIN categories c USING (category_id)
            LEFT JOIN LATERAL (SELECT auction_id, opening_cents, status, end_at, bid_count FROM auctions a
                               WHERE a.item_id = i.item_id AND a.status <> 'cancelled'
                               ORDER BY a.start_at DESC LIMIT 1) la ON true
            WHERE i.item_status = %s {extra}
            ORDER BY {'i.created_at DESC' if tab == 'new' else 'la.end_at DESC NULLS LAST, i.item_id DESC'}
            LIMIT %s OFFSET %s""", [tab] + params + limit)
        for r in rows:
            r["suggested"] = suggested_opening(r)
    elif tab == "scheduled":
        rows = query(f"""
            SELECT a.auction_id, a.start_at, a.end_at, a.opening_cents, i.item_id, i.title, i.brand, i.photo_url,
                   c.name AS category
            FROM auctions a JOIN items i USING (item_id) JOIN categories c USING (category_id)
            WHERE a.status = 'scheduled' {extra} ORDER BY a.start_at LIMIT %s OFFSET %s""", params + limit)
    else:   # sold = collected and paid
        rows = query(f"""
            SELECT i.item_id, i.title, i.brand, i.photo_url, c.name AS category, p.final_cents, p.completed_at,
                   p.auction_id, u.full_name AS buyer
            FROM items i JOIN categories c USING (category_id)
            JOIN LATERAL (SELECT pk.* FROM pickups pk JOIN auctions a USING (auction_id)
                          WHERE a.item_id = i.item_id AND pk.status = 'picked_up'
                          ORDER BY pk.completed_at DESC LIMIT 1) p ON true
            JOIN users u ON u.user_id = p.buyer_id
            WHERE i.item_status = 'sold' {extra} ORDER BY p.completed_at DESC LIMIT %s OFFSET %s""", params + limit)

    counts = {r["k"]: r["n"] for r in query("""
        SELECT item_status AS k, count(*) AS n FROM items WHERE item_status IN ('new', 'relist', 'sold') GROUP BY 1
        UNION ALL SELECT 'scheduled', count(*) FROM auctions WHERE status = 'scheduled'""")}
    categories = query("SELECT category_id, name FROM categories ORDER BY name")
    return render_template("staff/items.html", rows=rows[:PAGE], has_next=len(rows) > PAGE, tab=tab, tabs=TABS,
                           counts=counts, categories=categories, q=q, cat=cat, page=page)


@bp.route("/items/<int:item_id>/schedule", methods=["GET", "POST"])
@role_required(*STAFF_ROLES)
def schedule(item_id):
    item = query("""SELECT i.item_id, i.title, i.brand, i.cost_cents, i.item_status, i.photo_url, c.name AS category,
                           (SELECT opening_cents FROM auctions a WHERE a.item_id = i.item_id AND a.status <> 'cancelled'
                            ORDER BY a.start_at DESC LIMIT 1) AS last_opening
                    FROM items i JOIN categories c USING (category_id) WHERE i.item_id = %s""", (item_id,), one=True)
    if not item:
        abort(404)
    if item["item_status"] not in ("new", "relist"):
        flash("This item is already in an auction or sold, so it can't be scheduled.", "error")
        return redirect(url_for("staff.items"))
    item["suggested"] = suggested_opening(item)
    form = request.form if request.method == "POST" else {}
    if request.method == "POST":
        try:
            opening = round(float(form["opening"]) * 100)
            length = float(form.get("length") or 0)
            duration_min = round(length * (60 if form.get("unit") == "hours" else 1440))
            start_at = None
            if form.get("start") == "later":
                start_at = datetime.strptime(form.get("start_at", ""), "%Y-%m-%dT%H:%M").replace(tzinfo=NY)
        except (KeyError, ValueError):
            flash("Check the opening price, the length and the start time.", "error")
        else:
            try:
                a = schedule_auction(item_id, current_user.id, opening, duration_min, start_at)
                flash("Auction is live." if a["status"] == "open"
                      else f"Auction scheduled for {start_at:%b %d, %I:%M %p}.", "ok")
                return redirect(url_for("bidder.auction", auction_id=a["auction_id"]) if a["status"] == "open"
                                else url_for("staff.items", tab="scheduled"))
            except BidError as e:
                flash(str(e), "error")
    return render_template("staff/schedule.html", item=item, form=form)


@bp.route("/listings/new", methods=["GET", "POST"])
@role_required(*STAFF_ROLES)
def new_listing():
    """Adds the item to Items -> New. It goes up for auction only when staff/owner schedule it."""
    categories = query("SELECT category_id, name FROM categories ORDER BY name")
    if request.method == "POST":
        f = request.form
        try:
            cost = round(float(f.get("cost") or 0) * 100)
            if cost < 0 or not f.get("title", "").strip():
                raise ValueError
        except ValueError:
            flash("Check the title and the cost.", "error")
            return render_template("staff/new_listing.html", categories=categories, form=f)
        conn = get_conn()
        with conn.transaction(), conn.cursor() as cur:
            cur.execute("""INSERT INTO items (category_id, listed_by, title, brand, item_condition, cost_cents, photo_url,
                                              data_source, item_status, created_at)
                           VALUES (%s, %s, %s, NULLIF(%s, ''), %s, %s, NULLIF(%s, ''), 'collected', 'new', now())
                           RETURNING item_id""",
                        (int(f["category"]), current_user.id, f["title"].strip(), f.get("brand", "").strip(),
                         f["condition"], cost, f.get("photo_url", "").strip()))
            item_id = cur.fetchone()["item_id"]
            cur.execute("INSERT INTO item_details (item_id, description) VALUES (%s, %s)",
                        (item_id, f.get("description", "").strip() or f["title"].strip()))
        flash(f"Saved to Items → New. Schedule “{f['title'].strip()}” when you're ready.", "ok")
        return redirect(url_for("staff.items", tab="new"))
    return render_template("staff/new_listing.html", categories=categories, form={})


# ---------------------------------------------------------------- pickups
@bp.route("/pickups")
@role_required(*STAFF_ROLES)
def pickups():
    close_expired()
    code = request.args.get("code", "").strip().upper().removeprefix("SRT-")
    params, extra = [], ""
    if code.isdigit():
        extra, params = "AND p.pickup_id = %s", [int(code)]
    rows = query(f"""
        SELECT p.pickup_id, p.auction_id, p.due_at, p.final_cents, p.deposit_cents,
               p.final_cents - p.deposit_cents AS to_collect,
               p.offer_id, (p.due_at < now()) AS overdue, i.title, u.full_name, u.email
        FROM pickups p JOIN auctions a USING (auction_id) JOIN items i USING (item_id) JOIN users u ON u.user_id = p.buyer_id
        WHERE p.status = 'awaiting' {extra} ORDER BY p.due_at LIMIT 100""", params)
    return render_template("staff/pickups.html", rows=rows, code=code)


@bp.route("/pickups/<int:pickup_id>/<action>", methods=["POST"])
@role_required(*STAFF_ROLES)
def pickup_action(pickup_id, action):
    try:
        if action == "collected":
            cash = complete_pickup(pickup_id, current_user.id)
            flash(f"Pickup SRT-{pickup_id} completed; the item is sold."
                  + (f" Collect ${cash / 100:,.2f} at the counter." if cash else ""), "ok")
        elif action == "no-show":
            ru = mark_no_show(pickup_id, current_user.id)["runner_up"]
            if ru:
                flash(f"SRT-{pickup_id} marked as a no-show; deposit forfeited. The runner-up, {ru['name']}, now wins "
                      f"at ${ru['amount'] / 100:,.2f} (pickup SRT-{ru['pickup_id']}, due {ru['due_at'].astimezone(NY):%b %d}).",
                      "ok")
            else:
                flash(f"SRT-{pickup_id} marked as a no-show; deposit forfeited. No runner-up can take it, "
                      "so the item is back in Items → Relist.", "ok")
        else:
            abort(404)
    except BidError as e:
        flash(str(e), "error")
    return redirect(url_for("staff.pickups"))


# ---------------------------------------------------------------- cancel
@bp.route("/auctions/<int:auction_id>/cancel", methods=["POST"])
@role_required(*STAFF_ROLES)
def cancel(auction_id):
    try:
        r = cancel_auction(auction_id, current_user.id, request.form.get("reason", ""))
        msg = "Auction cancelled; the item is back in Items."
        if r["released"]:
            msg += f" Released ${r['released'] / 100:,.2f} of holds."
        if r["refunded"]:
            msg += f" Refunded ${r['refunded'] / 100:,.2f} to wallets."
        flash(msg, "ok")
    except BidError as e:
        flash(str(e), "error")
    return redirect(url_for("bidder.auction", auction_id=auction_id))
