"""Owner dashboard: bidding history turned into pricing decisions.
These are the queries to time with EXPLAIN (ANALYZE, BUFFERS) for the behavior-at-scale section."""
from flask import Blueprint, flash, redirect, render_template, url_for
from flask_login import current_user

from ..auth import role_required
from ..db import query
from ..services.auctions import BidError, end_auction_now

bp = Blueprint("owner", __name__)


@bp.route("/")
@role_required("owner")
def dashboard():
    kpi = query("""
        SELECT round(100.0 * count(*) FILTER (WHERE status IN ('sold', 'forfeited'))
                     / NULLIF(count(*) FILTER (WHERE status IN ('sold', 'forfeited', 'unsold')), 0), 1) AS sell_through,
               round((percentile_cont(0.5) WITHIN GROUP (ORDER BY current_high_cents::numeric / opening_cents)
                      FILTER (WHERE status IN ('sold', 'forfeited')))::numeric, 2) AS median_ratio,
               count(*) FILTER (WHERE status = 'open') AS live
        FROM auctions WHERE end_at > now() - interval '180 days'""", one=True)
    pk = query("""
        SELECT round(100.0 * count(*) FILTER (WHERE status = 'no_show') / NULLIF(count(*) FILTER (WHERE status IN ('picked_up', 'no_show')), 0), 1) AS no_show_rate,
               coalesce(sum(final_cents) FILTER (WHERE status = 'picked_up' AND completed_at > now() - interval '30 days'), 0) AS revenue_30d
        FROM pickups WHERE due_at > now() - interval '180 days'""", one=True)
    # categories whose items regularly sell for 3x the opening price or more
    underpriced = query("""
        SELECT c.name, round(avg(a.current_high_cents::numeric / a.opening_cents), 2) AS ratio, count(*) AS sold
        FROM auctions a JOIN items i USING (item_id) JOIN categories c USING (category_id)
        WHERE a.status IN ('sold', 'forfeited') AND a.end_at > now() - interval '180 days'
        GROUP BY c.name HAVING avg(a.current_high_cents::numeric / a.opening_cents) >= 3
        ORDER BY ratio DESC""")
    # per category: what items open at, what they sell for, how often nobody bids
    pricing = query("""
        SELECT c.name,
               percentile_cont(0.5) WITHIN GROUP (ORDER BY a.opening_cents) AS median_opening,
               percentile_cont(0.5) WITHIN GROUP (ORDER BY a.current_high_cents) FILTER (WHERE a.bid_count > 0) AS median_final,
               round(100.0 * avg((a.bid_count = 0)::int), 1) AS pct_no_bids, count(*) AS auctions
        FROM auctions a JOIN items i USING (item_id) JOIN categories c USING (category_id)
        WHERE a.status IN ('sold', 'forfeited', 'unsold') AND a.end_at > now() - interval '180 days'
        GROUP BY c.name ORDER BY auctions DESC""")
    # bids in the final hour, by weekday and hour (New York time): when to schedule closes
    heat = query("""
        SELECT extract(isodow FROM b.placed_at AT TIME ZONE 'America/New_York')::int AS dow,
               extract(hour FROM b.placed_at AT TIME ZONE 'America/New_York')::int AS hour, count(*) AS n
        FROM bids b JOIN auctions a USING (auction_id)
        WHERE b.placed_at > a.original_end_at - interval '1 hour' AND b.placed_at > now() - interval '90 days'
        GROUP BY 1, 2""")
    grid = [[0] * 24 for _ in range(7)]
    for r in heat:
        grid[r["dow"] - 1][r["hour"]] = r["n"]
    top = max((max(row) for row in grid), default=0) or 1
    return render_template("owner/dashboard.html", kpi=kpi, pk=pk, underpriced=underpriced, pricing=pricing,
                           grid=grid, top=top)


@bp.route("/auctions/<int:auction_id>/end", methods=["POST"])
@role_required("owner")
def end_auction(auction_id):
    """End a live auction now: the leading bidder wins and the pickup goes into the queue."""
    try:
        r = end_auction_now(auction_id, current_user.id)
        if r["winner"]:
            flash(f"Auction ended. {r['winner']} wins at ${r['amount'] / 100:,.2f}; pickup SRT-{r['pickup_id']} "
                  f"is in the pickup queue (due {r['due_at']:%b %d}).", "ok")
        else:
            flash("Auction ended with no bids; the item is back in Items → Relist.", "ok")
    except BidError as e:
        flash(str(e), "error")
    return redirect(url_for("bidder.auction", auction_id=auction_id))

