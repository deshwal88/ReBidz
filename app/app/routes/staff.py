"""Staff pages: pickup queue and new listings. The owner can use them too."""
from flask import Blueprint, flash, redirect, render_template, request, url_for
from flask_login import current_user

from ..auth import role_required
from ..db import get_conn, query
from ..services.auctions import BidError, close_expired, complete_pickup, increment, mark_no_show

bp = Blueprint("staff", __name__)


@bp.route("/pickups")
@role_required("staff", "owner")
def pickups():
    close_expired()
    code = request.args.get("code", "").strip()
    params, extra = [], ""
    if code.isdigit():
        extra, params = "AND p.pickup_id = %s", [int(code)]
    rows = query(f"""
        SELECT p.pickup_id, p.due_at, p.final_cents, p.deposit_cents, p.final_cents - p.deposit_cents AS to_collect,
               p.offer_id, (p.due_at < now()) AS overdue, i.title, u.full_name, u.email
        FROM pickups p JOIN auctions a USING (auction_id) JOIN items i USING (item_id) JOIN users u ON u.user_id = p.buyer_id
        WHERE p.status = 'awaiting' {extra} ORDER BY p.due_at LIMIT 100""", params)
    return render_template("staff/pickups.html", rows=rows, code=code)


@bp.route("/pickups/<int:pickup_id>/<action>", methods=["POST"])
@role_required("staff", "owner")
def pickup_action(pickup_id, action):
    try:
        if action == "collected":
            cash = complete_pickup(pickup_id, current_user.id)
            flash(f"Pickup {pickup_id} completed." + (f" Collect ${cash / 100:,.2f} at the counter." if cash else ""), "ok")
        elif action == "no-show":
            offered = mark_no_show(pickup_id, current_user.id)
            flash(f"Pickup {pickup_id} marked as a no-show; deposit forfeited."
                  + (" A second-chance offer went to the runner-up." if offered else ""), "ok")
    except BidError as e:
        flash(str(e), "error")
    return redirect(url_for("staff.pickups"))


@bp.route("/listings/new", methods=["GET", "POST"])
@role_required("staff", "owner")
def new_listing():
    categories = query("SELECT category_id, name FROM categories ORDER BY name")
    if request.method == "POST":
        f = request.form
        try:
            cost = round(float(f.get("cost") or 0) * 100)
            opening = round(float(f["opening"]) * 100) if f.get("opening") else max(100, round(cost * 1.10))
            days = min(14, max(1, int(f.get("days") or 7)))
        except ValueError:
            flash("Check the prices and the number of days.", "error")
            return render_template("staff/new_listing.html", categories=categories, form=f)
        conn = get_conn()
        with conn.transaction(), conn.cursor() as cur:
            cur.execute("""INSERT INTO items (category_id, listed_by, title, brand, item_condition, cost_cents, photo_url,
                                              data_source, created_at)
                           VALUES (%s, %s, %s, NULLIF(%s, ''), %s, %s, NULLIF(%s, ''), 'collected', now()) RETURNING item_id""",
                        (int(f["category"]), current_user.id, f["title"].strip(), f.get("brand", "").strip(),
                         f["condition"], cost, f.get("photo_url", "").strip()))
            item_id = cur.fetchone()["item_id"]
            cur.execute("INSERT INTO item_details (item_id, description) VALUES (%s, %s)",
                        (item_id, f.get("description", "").strip() or f["title"].strip()))
            cur.execute("""INSERT INTO auctions (item_id, opening_cents, min_increment_cents, start_at, original_end_at, end_at, status)
                           VALUES (%s, %s, %s, now(), now() + make_interval(days => %s), now() + make_interval(days => %s), 'open')
                           RETURNING auction_id""", (item_id, opening, increment(opening), days, days))
            auction_id = cur.fetchone()["auction_id"]
        flash("Listing is live.", "ok")
        return redirect(url_for("bidder.auction", auction_id=auction_id))
    return render_template("staff/new_listing.html", categories=categories, form={})
