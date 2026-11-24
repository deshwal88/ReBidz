"""Bidder pages: browse (public), auction page (public), and the signed-in bidder's own pages."""
from flask import Blueprint, abort, flash, redirect, render_template, request, url_for
from flask_login import current_user

from ..auth import role_required
from ..db import get_conn, query
from ..services.auctions import BidError, answer_offer, close_expired, hold_for, min_next_bid, place_bid

bp = Blueprint("bidder", __name__)
PAGE = 24


@bp.route("/")
def browse():
    close_expired()
    q = request.args.get("q", "").strip()
    cat = request.args.get("category", type=int)
    page = max(1, request.args.get("page", 1, type=int))
    where, params = ["a.status = 'open'", "a.start_at <= now()"], []
    if q:
        where.append("i.search @@ plainto_tsquery('english', %s)"); params.append(q)
    if cat:
        where.append("i.category_id = %s"); params.append(cat)
    w = " AND ".join(where)
    total = query(f"SELECT count(*) AS n FROM auctions a JOIN items i USING (item_id) WHERE {w}", params, one=True)["n"]
    auctions = query(f"""
        SELECT a.auction_id, a.end_at, a.extension_count, a.bid_count, a.opening_cents, a.current_high_cents,
               i.title, i.brand, i.item_condition, i.photo_url, c.name AS category,
               (SELECT count(*) FROM watchlist x WHERE x.auction_id = a.auction_id) AS watchers
        FROM auctions a JOIN items i USING (item_id) JOIN categories c USING (category_id)
        WHERE {w} ORDER BY a.end_at LIMIT %s OFFSET %s""", params + [PAGE, (page - 1) * PAGE])
    categories = query("SELECT category_id, name FROM categories ORDER BY name")
    return render_template("bidder/browse.html", auctions=auctions, categories=categories, q=q, cat=cat,
                           page=page, pages=max(1, -(-total // PAGE)), total=total)


@bp.route("/auction/<int:auction_id>")
def auction(auction_id):
    close_expired()
    a = query("""SELECT a.*, i.title, i.brand, i.item_condition, i.photo_url, c.name AS category, d.description,
                        (SELECT count(*) FROM watchlist x WHERE x.auction_id = a.auction_id) AS watchers
                 FROM auctions a JOIN items i USING (item_id) JOIN categories c USING (category_id)
                 LEFT JOIN item_details d USING (item_id) WHERE a.auction_id = %s""", (auction_id,), one=True)
    if a is None:
        abort(404)
    me = current_user.id if current_user.is_authenticated else None
    # Bidders are anonymous to each other: "Bidder 3" = third person to bid on this auction.
    history = query("""
        WITH firsts AS (SELECT user_id, row_number() OVER (ORDER BY min(placed_at)) AS n
                        FROM bids WHERE auction_id = %s GROUP BY user_id)
        SELECT b.amount_cents, b.placed_at, f.n AS bidder_no, (b.user_id = %s) AS mine
        FROM bids b JOIN firsts f USING (user_id) WHERE b.auction_id = %s
        ORDER BY b.placed_at DESC LIMIT 50""", (auction_id, me, auction_id))
    watching = me is not None and query("SELECT 1 FROM watchlist WHERE user_id = %s AND auction_id = %s",
                                        (me, auction_id), one=True) is not None
    need = min_next_bid(a)
    hold = hold_for(need, current_user.no_show_count) if current_user.is_authenticated else hold_for(need, 0)
    return render_template("bidder/auction.html", a=a, history=history, watching=watching, need=need, hold=hold)


@bp.route("/auction/<int:auction_id>/bid", methods=["POST"])
@role_required("bidder")
def bid(auction_id):
    try:
        amount = round(float(request.form["amount"]) * 100)
        result = place_bid(auction_id, current_user.id, amount)
        msg = f"Bid placed. ${result['hold'] / 100:,.2f} is held from your wallet while you lead."
        if result["extended"]:
            msg += " Late bid: the auction was extended by 2 minutes."
        flash(msg, "ok")
    except (BidError, ValueError) as e:
        flash(str(e) if isinstance(e, BidError) else "Enter a valid amount.", "error")
    return redirect(url_for("bidder.auction", auction_id=auction_id))


@bp.route("/auction/<int:auction_id>/watch", methods=["POST"])
@role_required("bidder")
def watch(auction_id):
    with get_conn().cursor() as cur:
        cur.execute("DELETE FROM watchlist WHERE user_id = %s AND auction_id = %s", (current_user.id, auction_id))
        if cur.rowcount == 0:
            cur.execute("INSERT INTO watchlist (user_id, auction_id, added_at) VALUES (%s, %s, now())",
                        (current_user.id, auction_id))
    return redirect(url_for("bidder.auction", auction_id=auction_id))


@bp.route("/my/bids")
@role_required("bidder")
def my_bids():
    close_expired()
    rows = query("""
        SELECT a.auction_id, a.status, a.end_at, a.current_high_cents, (a.leader_id = %s) AS leading,
               i.title, i.photo_url, m.my_max, m.last_bid
        FROM (SELECT auction_id, max(amount_cents) AS my_max, max(placed_at) AS last_bid
              FROM bids WHERE user_id = %s GROUP BY auction_id) m
        JOIN auctions a USING (auction_id) JOIN items i USING (item_id)
        ORDER BY m.last_bid DESC LIMIT 60""", (current_user.id, current_user.id))
    return render_template("bidder/my_bids.html", rows=rows)


@bp.route("/my/wallet", methods=["GET", "POST"])
@role_required("bidder")
def wallet():
    if request.method == "POST":   # simulated top-up: no real payment
        cents = request.form.get("amount", type=int)
        if cents not in (1000, 2500, 5000, 10000):
            abort(400)
        conn = get_conn()
        with conn.transaction(), conn.cursor() as cur:
            cur.execute("UPDATE wallets SET balance_cents = balance_cents + %s, updated_at = now() WHERE user_id = %s",
                        (cents, current_user.id))
            cur.execute("INSERT INTO wallet_ledger (user_id, auction_id, entry_type, amount_cents, created_at) "
                        "VALUES (%s, NULL, 'topup', %s, now())", (current_user.id, cents))
        flash(f"Added ${cents / 100:,.2f} to your wallet.", "ok")
        return redirect(url_for("bidder.wallet"))
    w = query("SELECT * FROM wallets WHERE user_id = %s", (current_user.id,), one=True)
    holds = query("""SELECT a.auction_id, i.title, a.current_high_cents AS amount, 'Leading bid' AS reason, a.end_at AS until
                     FROM auctions a JOIN items i USING (item_id) WHERE a.leader_id = %s AND a.status = 'open'
                     UNION ALL
                     SELECT p.auction_id, i.title, p.deposit_cents, 'Deposit until pickup', p.due_at
                     FROM pickups p JOIN auctions a USING (auction_id) JOIN items i USING (item_id)
                     WHERE p.buyer_id = %s AND p.status = 'awaiting' ORDER BY until""", (current_user.id, current_user.id))
    ledger = query("""SELECT l.created_at, l.entry_type, l.amount_cents, l.auction_id, i.title
                      FROM wallet_ledger l LEFT JOIN auctions a USING (auction_id) LEFT JOIN items i USING (item_id)
                      WHERE l.user_id = %s ORDER BY l.created_at DESC LIMIT 50""", (current_user.id,))
    return render_template("bidder/wallet.html", w=w, holds=holds, ledger=ledger)


@bp.route("/my/wins")
@role_required("bidder")
def wins():
    close_expired()
    rows = query("""SELECT p.*, i.title, i.photo_url FROM pickups p JOIN auctions a USING (auction_id)
                    JOIN items i USING (item_id) WHERE p.buyer_id = %s ORDER BY p.due_at DESC LIMIT 60""", (current_user.id,))
    offers = query("""SELECT o.*, i.title FROM second_chance_offers o JOIN auctions a USING (auction_id)
                      JOIN items i USING (item_id) WHERE o.user_id = %s AND o.status = 'pending' AND o.expires_at > now()""",
                   (current_user.id,))
    stats = query("SELECT win_count, no_show_count FROM users WHERE user_id = %s", (current_user.id,), one=True)
    return render_template("bidder/wins.html", rows=rows, offers=offers, stats=stats)


@bp.route("/my/offers/<int:offer_id>", methods=["POST"])
@role_required("bidder")
def offer(offer_id):
    try:
        deposit = answer_offer(offer_id, current_user.id, request.form.get("answer") == "accept")
        flash("Offer accepted. Pick the item up within 3 days." if deposit else "Offer declined.", "ok")
    except BidError as e:
        flash(str(e), "error")
    return redirect(url_for("bidder.wins"))
