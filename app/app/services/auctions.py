"""Auction rules, each as one all-or-nothing transaction.

  place_bid        lock the auction and the wallets, check the rules, move the hold, record the bid
  close_expired    lazily open scheduled auctions and close ended ones (Vercel has no background jobs)
  end_auction_now  owner: end a live auction early; the leading bidder wins as if time ran out
  schedule_auction staff/owner: put a new or relist item up for auction (now or later)
  complete_pickup  staff/owner: buyer collected the item; take the deposit and the rest; item is sold
  mark_no_show     staff/owner: buyer did not come; forfeit the deposit, add a strike; the runner-up wins
                   automatically (first no-show) or the item goes back to relist (second no-show)
  cancel_auction   staff/owner: cancel a scheduled, live or not-yet-collected auction; release holds and
                   refund forfeited deposits

items.item_status is updated in the same transaction as every step, so it always matches the auctions.

Money is in integer cents. Times come from the database clock (now()), never from Python.
"""
import psycopg

from ..db import get_conn

SOFT_CLOSE_SECONDS = 120     # a bid in the last 2 minutes adds 2 minutes
PICKUP_DAYS = 3
MIN_OPENING_CENTS = 100
MIN_DURATION_MIN = 60                 # auctions run 1 hour ...
MAX_DURATION_MIN = 14 * 24 * 60       # ... to 14 days
MAX_START_AHEAD_DAYS = 30
STAFF_ROLES = ("staff", "owner")


class BidError(Exception):
    """A rule stopped the action; the message is shown to the user."""


def require_user_role(cur, user_id, *roles):
    """Verify the database-backed actor role before a service mutation."""
    cur.execute("SELECT role, status FROM users WHERE user_id = %s", (user_id,))
    actor = cur.fetchone()
    if actor is None or actor["status"] != "active" or actor["role"] not in roles:
        raise BidError("This account is not authorized to perform that action.")
    return actor


def increment(cents):
    """Minimum raise over the current high bid."""
    return 25 if cents < 500 else 50 if cents < 2500 else 100 if cents < 10000 else 250 if cents < 25000 else 500


def hold_for(amount, no_show_count):
    """20% of the bid (40% for bidders who have missed a pickup), at least $2, never more than the bid."""
    pct = 0.40 if no_show_count >= 1 else 0.20
    return min(amount, max(200, round(amount * pct)))


def round_price(cents):
    """Round to the nearest 50 cents, at least $1."""
    return max(MIN_OPENING_CENTS, int(round(cents / 50) * 50))


def suggested_opening(item):
    """New items: cost + 10%. Relist items: 80% of the last opening price."""
    if item.get("last_opening"):
        return round_price(item["last_opening"] * 0.8)
    return round_price(item["cost_cents"] * 1.10)


def min_next_bid(auction):
    high = auction["current_high_cents"]
    return auction["opening_cents"] if high is None else high + increment(high)


def place_bid(auction_id, user_id, amount):
    conn = get_conn()
    with conn.transaction(), conn.cursor() as cur:
        # 1. Lock the auction row: anyone else bidding on it waits here until we commit.
        cur.execute("""SELECT auction_id, status, start_at, end_at, opening_cents, current_high_cents, leader_id,
                              now() AS now, end_at - now() < make_interval(secs => %s) AS in_soft_close
                       FROM auctions WHERE auction_id = %s FOR UPDATE""", (SOFT_CLOSE_SECONDS, auction_id))
        a = cur.fetchone()
        if a is None:
            raise BidError("This auction does not exist.")
        if a["status"] != "open" or a["now"] >= a["end_at"] or a["now"] < a["start_at"]:
            raise BidError("This auction is not open for bids.")
        if a["leader_id"] == user_id:
            raise BidError("You are already the highest bidder.")
        need = min_next_bid(a)
        if amount < need:
            raise BidError(f"Bid too low: the minimum is ${need / 100:,.2f}.")

        # 2. Lock the bidder's wallet and the previous leader's wallet, always in user_id order (avoids deadlocks).
        ids = sorted({user_id, a["leader_id"]} - {None})
        cur.execute("""SELECT w.user_id, w.balance_cents, w.held_cents, u.no_show_count, u.status, u.role
                       FROM wallets w JOIN users u USING (user_id)
                       WHERE w.user_id = ANY(%s) ORDER BY w.user_id FOR UPDATE OF w""", (ids,))
        wallets = {r["user_id"]: r for r in cur.fetchall()}
        me = wallets[user_id]
        if me["role"] != "bidder" or me["status"] != "active":
            raise BidError("Only active bidder accounts can bid.")
        hold = hold_for(amount, me["no_show_count"])
        available = me["balance_cents"] - me["held_cents"]
        if available < hold:
            raise BidError(f"Not enough available balance: this bid holds ${hold / 100:,.2f}, "
                           f"you have ${available / 100:,.2f}. Top up your wallet first.")

        # 3. Move the hold: release the previous leader's, take the new one.
        if a["leader_id"] is not None:
            prev = wallets[a["leader_id"]]
            released = hold_for(a["current_high_cents"], prev["no_show_count"])
            cur.execute("UPDATE wallets SET held_cents = GREATEST(held_cents - %s, 0), updated_at = now() WHERE user_id = %s",
                        (released, a["leader_id"]))
        cur.execute("UPDATE wallets SET held_cents = held_cents + %s, updated_at = now() WHERE user_id = %s", (hold, user_id))

        # 4. Record the bid and update the auction (soft close extends the end time).
        cur.execute("INSERT INTO bids (auction_id, user_id, amount_cents, placed_at) VALUES (%s, %s, %s, now())",
                    (auction_id, user_id, amount))
        cur.execute("""UPDATE auctions SET current_high_cents = %s, leader_id = %s, bid_count = bid_count + 1,
                              end_at = CASE WHEN %s THEN end_at + make_interval(secs => %s) ELSE end_at END,
                              extension_count = extension_count + CASE WHEN %s THEN 1 ELSE 0 END
                       WHERE auction_id = %s""",
                    (amount, user_id, a["in_soft_close"], SOFT_CLOSE_SECONDS, a["in_soft_close"], auction_id))
    return {"hold": hold, "extended": a["in_soft_close"]}


def close_expired(limit=50):
    """Open scheduled auctions whose start time has come, and close open auctions whose end time has passed.
    Called at the start of pages that show auctions. SKIP LOCKED: if another request is already closing an
    auction, leave it to that request."""
    conn = get_conn()
    closed = 0
    with conn.transaction(), conn.cursor() as cur:
        cur.execute("UPDATE auctions SET status = 'open' WHERE status = 'scheduled' AND start_at <= now()")
        cur.execute("""SELECT a.auction_id, a.item_id, a.end_at, a.current_high_cents, a.leader_id, a.bid_count, u.no_show_count
                       FROM auctions a LEFT JOIN users u ON u.user_id = a.leader_id
                       WHERE a.status = 'open' AND a.end_at <= now()
                       ORDER BY a.end_at LIMIT %s FOR UPDATE OF a SKIP LOCKED""", (limit,))
        for a in cur.fetchall():
            settle_closed(cur, a)
            closed += 1
    return closed


def settle_closed(cur, a):
    """An auction just ended (a row locked FOR UPDATE, with the leader's no_show_count).
    No bids: unsold, item back to relist. Otherwise: sold, the leader's hold becomes the pickup deposit,
    and a pickup due 3 days after the end goes into the staff queue. Returns the new pickup, or None."""
    if a["bid_count"] == 0:
        cur.execute("UPDATE auctions SET status = 'unsold' WHERE auction_id = %s", (a["auction_id"],))
        cur.execute("UPDATE items SET item_status = 'relist' WHERE item_id = %s", (a["item_id"],))
        return None
    deposit = hold_for(a["current_high_cents"], a["no_show_count"])
    cur.execute("UPDATE auctions SET status = 'sold' WHERE auction_id = %s", (a["auction_id"],))
    cur.execute("""INSERT INTO pickups (auction_id, buyer_id, final_cents, deposit_cents, due_at, status)
                   VALUES (%s, %s, %s, %s, %s + make_interval(days => %s), 'awaiting') RETURNING pickup_id, due_at""",
                (a["auction_id"], a["leader_id"], a["current_high_cents"], deposit, a["end_at"], PICKUP_DAYS))
    pickup = cur.fetchone()
    cur.execute("UPDATE users SET win_count = win_count + 1 WHERE user_id = %s", (a["leader_id"],))
    cur.execute("UPDATE items SET item_status = 'awaiting_pickup' WHERE item_id = %s", (a["item_id"],))
    return pickup


def end_auction_now(auction_id, owner_id):
    """Owner only: end a live auction right now. The leading bidder wins exactly as if time had run out
    (pickup in the queue, due in 3 days); with no bids the item goes back to relist.
    Returns {"winner": name, "amount": cents, "pickup_id", "due_at"} or {"winner": None}."""
    conn = get_conn()
    with conn.transaction(), conn.cursor() as cur:
        require_user_role(cur, owner_id, "owner")
        # Same lock a bid takes: a bid either lands before the end or is refused after it.
        cur.execute("""SELECT a.auction_id, a.item_id, a.status, a.start_at, a.current_high_cents, a.leader_id, a.bid_count,
                              u.no_show_count, u.full_name
                       FROM auctions a LEFT JOIN users u ON u.user_id = a.leader_id
                       WHERE a.auction_id = %s FOR UPDATE OF a""", (auction_id,))
        a = cur.fetchone()
        if a is None:
            raise BidError("This auction does not exist.")
        if a["status"] != "open":
            raise BidError("Only a live auction can be ended early.")
        # end now (both end columns, so the end_at >= original_end_at > start_at check still holds)
        cur.execute("""UPDATE auctions SET original_end_at = GREATEST(now(), start_at + interval '1 second'),
                                           end_at = GREATEST(now(), start_at + interval '1 second')
                       WHERE auction_id = %s RETURNING end_at""", (auction_id,))
        a["end_at"] = cur.fetchone()["end_at"]
        pickup = settle_closed(cur, a)
    if pickup is None:
        return {"winner": None}
    return {"winner": a["full_name"], "amount": a["current_high_cents"], "pickup_id": pickup["pickup_id"],
            "due_at": pickup["due_at"]}


def schedule_auction(item_id, actor_id, opening_cents, duration_min, start_at=None):
    """Put a 'new' or 'relist' item up for auction. start_at None = start now; otherwise a future
    timezone-aware datetime (the auction is 'scheduled' and opens on its own at that time).
    Three layers stop an item being in two auctions: the button is greyed out, this function locks the
    item row and re-checks its status, and a unique index refuses a second active auction for the item."""
    if opening_cents < MIN_OPENING_CENTS:
        raise BidError("The opening price must be at least $1.00.")
    if not MIN_DURATION_MIN <= duration_min <= MAX_DURATION_MIN:
        raise BidError("Auctions run from 1 hour to 14 days.")
    conn = get_conn()
    try:
        with conn.transaction(), conn.cursor() as cur:
            require_user_role(cur, actor_id, *STAFF_ROLES)
            cur.execute("SELECT item_id, item_status FROM items WHERE item_id = %s FOR UPDATE", (item_id,))
            item = cur.fetchone()
            if item is None:
                raise BidError("This item does not exist.")
            if item["item_status"] not in ("new", "relist"):
                raise BidError("This item is already in an auction or sold, so it can't be scheduled.")
            cur.execute("""SELECT coalesce(%s, now()) AS start_at,
                                  coalesce(%s, now()) < now() - interval '5 minutes' AS in_past,
                                  coalesce(%s, now()) > now() + make_interval(days => %s) AS too_far""",
                        (start_at, start_at, start_at, MAX_START_AHEAD_DAYS))
            t = cur.fetchone()
            if t["in_past"]:
                raise BidError("The start time is in the past.")
            if t["too_far"]:
                raise BidError(f"Auctions can be scheduled at most {MAX_START_AHEAD_DAYS} days ahead.")
            cur.execute("SELECT auction_id FROM auctions WHERE item_id = %s AND status <> 'cancelled' "
                        "ORDER BY start_at DESC LIMIT 1", (item_id,))
            prev = cur.fetchone()
            cur.execute("""INSERT INTO auctions (item_id, relist_of, opening_cents, min_increment_cents, start_at,
                                                 original_end_at, end_at, status)
                           VALUES (%s, %s, %s, %s, %s, %s + make_interval(mins => %s), %s + make_interval(mins => %s),
                                   CASE WHEN %s <= now() THEN 'open' ELSE 'scheduled' END)
                           RETURNING auction_id, status""",
                        (item_id, prev["auction_id"] if prev else None, opening_cents, increment(opening_cents),
                         t["start_at"], t["start_at"], duration_min, t["start_at"], duration_min, t["start_at"]))
            new = cur.fetchone()
            cur.execute("UPDATE items SET item_status = 'live' WHERE item_id = %s", (item_id,))
            return new
    except psycopg.errors.UniqueViolation:
        raise BidError("This item is already in an auction.")


def complete_pickup(pickup_id, staff_id):
    """Buyer collected the item: take the deposit and the rest of the price; the item is sold."""
    conn = get_conn()
    with conn.transaction(), conn.cursor() as cur:
        require_user_role(cur, staff_id, *STAFF_ROLES)
        cur.execute("SELECT * FROM pickups WHERE pickup_id = %s FOR UPDATE", (pickup_id,))
        p = cur.fetchone()
        if p is None or p["status"] != "awaiting":
            raise BidError("This pickup is not waiting to be collected.")
        cur.execute("SELECT balance_cents, held_cents FROM wallets WHERE user_id = %s FOR UPDATE", (p["buyer_id"],))
        w = cur.fetchone()
        rest = p["final_cents"] - p["deposit_cents"]
        free = w["balance_cents"] - w["held_cents"]          # money not held for other bids
        cash = max(0, rest - free)                            # anything the wallet can't cover is paid at the counter
        if cash:
            cur.execute("INSERT INTO wallet_ledger (user_id, auction_id, entry_type, amount_cents, created_at) "
                        "VALUES (%s, NULL, 'topup', %s, now())", (p["buyer_id"], cash))
        cur.execute("INSERT INTO wallet_ledger (user_id, auction_id, entry_type, amount_cents, created_at) VALUES "
                    "(%s, %s, 'deposit_capture', %s, now()), (%s, %s, 'pickup_payment', %s, now())",
                    (p["buyer_id"], p["auction_id"], -p["deposit_cents"], p["buyer_id"], p["auction_id"], -rest))
        cur.execute("UPDATE wallets SET balance_cents = balance_cents + %s - %s, held_cents = held_cents - %s, "
                    "updated_at = now() WHERE user_id = %s", (cash, p["final_cents"], p["deposit_cents"], p["buyer_id"]))
        cur.execute("UPDATE pickups SET status = 'picked_up', completed_at = now(), handled_by = %s WHERE pickup_id = %s",
                    (staff_id, pickup_id))
        cur.execute("UPDATE items SET item_status = 'sold' FROM auctions a "
                    "WHERE a.auction_id = %s AND items.item_id = a.item_id", (p["auction_id"],))
    return cash


def mark_no_show(pickup_id, staff_id):
    """Buyer did not come: forfeit the deposit and add a strike (3 strikes = suspended).
    First no-show on an auction: the runner-up wins automatically at their last bid; their deposit is taken
    from their wallet now and they have 3 days to collect.
    Second no-show (or no runner-up, or the runner-up can't cover the deposit): the item goes back to relist.
    Returns {"runner_up": {...} or None}."""
    conn = get_conn()
    with conn.transaction(), conn.cursor() as cur:
        require_user_role(cur, staff_id, *STAFF_ROLES)
        cur.execute("SELECT * FROM pickups WHERE pickup_id = %s FOR UPDATE", (pickup_id,))
        p = cur.fetchone()
        if p is None or p["status"] != "awaiting":
            raise BidError("This pickup is not waiting to be collected.")
        cur.execute("SELECT item_id FROM auctions WHERE auction_id = %s FOR UPDATE", (p["auction_id"],))
        item_id = cur.fetchone()["item_id"]

        # Find the runner-up first (only on the first no-show), so both wallets can be locked in user_id order.
        ru = None
        if p["offer_id"] is None:
            cur.execute("""SELECT b.user_id, max(b.amount_cents) AS amount, u.full_name
                           FROM bids b JOIN users u USING (user_id)
                           WHERE b.auction_id = %s AND b.user_id <> %s AND u.status = 'active' AND u.role = 'bidder'
                           GROUP BY b.user_id, u.full_name ORDER BY amount DESC LIMIT 1""", (p["auction_id"], p["buyer_id"]))
            ru = cur.fetchone()
        ids = sorted({p["buyer_id"]} | ({ru["user_id"]} if ru else set()))
        cur.execute("""SELECT w.user_id, w.balance_cents, w.held_cents, u.no_show_count
                       FROM wallets w JOIN users u USING (user_id) WHERE w.user_id = ANY(%s)
                       ORDER BY w.user_id FOR UPDATE OF w""", (ids,))
        wallets = {r["user_id"]: r for r in cur.fetchall()}

        # 1. The buyer who didn't come: forfeit, strike, maybe suspend.
        cur.execute("INSERT INTO wallet_ledger (user_id, auction_id, entry_type, amount_cents, created_at) "
                    "VALUES (%s, %s, 'forfeit', %s, now())", (p["buyer_id"], p["auction_id"], -p["deposit_cents"]))
        cur.execute("UPDATE wallets SET balance_cents = balance_cents - %s, held_cents = held_cents - %s, updated_at = now() "
                    "WHERE user_id = %s", (p["deposit_cents"], p["deposit_cents"], p["buyer_id"]))
        cur.execute("UPDATE pickups SET status = 'no_show', completed_at = now(), handled_by = %s WHERE pickup_id = %s",
                    (staff_id, pickup_id))
        cur.execute("UPDATE users SET no_show_count = no_show_count + 1, "
                    "status = CASE WHEN no_show_count + 1 >= 3 THEN 'suspended' ELSE status END WHERE user_id = %s",
                    (p["buyer_id"],))

        # 2. The runner-up wins automatically, if they can cover the deposit.
        if ru:
            w = wallets[ru["user_id"]]
            deposit = hold_for(ru["amount"], w["no_show_count"])
            if w["balance_cents"] - w["held_cents"] >= deposit:
                cur.execute("UPDATE wallets SET held_cents = held_cents + %s, updated_at = now() WHERE user_id = %s",
                            (deposit, ru["user_id"]))
                cur.execute("""INSERT INTO second_chance_offers (auction_id, user_id, amount_cents, offered_at, expires_at, status)
                               VALUES (%s, %s, %s, now(), now(), 'accepted') RETURNING offer_id""",
                            (p["auction_id"], ru["user_id"], ru["amount"]))
                offer_id = cur.fetchone()["offer_id"]
                cur.execute("""INSERT INTO pickups (auction_id, buyer_id, offer_id, final_cents, deposit_cents, due_at, status)
                               VALUES (%s, %s, %s, %s, %s, now() + make_interval(days => %s), 'awaiting')
                               RETURNING pickup_id, due_at""",
                            (p["auction_id"], ru["user_id"], offer_id, ru["amount"], deposit, PICKUP_DAYS))
                new = cur.fetchone()
                cur.execute("UPDATE users SET win_count = win_count + 1 WHERE user_id = %s", (ru["user_id"],))
                return {"runner_up": {"name": ru["full_name"], "amount": ru["amount"], "deposit": deposit,
                                      "pickup_id": new["pickup_id"], "due_at": new["due_at"]}}

        # 3. Nobody left to buy it: back on the shelf.
        cur.execute("UPDATE auctions SET status = 'forfeited' WHERE auction_id = %s", (p["auction_id"],))
        cur.execute("UPDATE items SET item_status = 'relist' WHERE item_id = %s", (item_id,))
    return {"runner_up": None}


def cancel_auction(auction_id, actor_id, reason):
    """Cancel a scheduled, live, or won-but-not-collected auction (e.g. listed by mistake, item damaged).
      open:   the leader's hold is released (it was only reserved, never taken)
      sold:   the waiting buyer's deposit hold is released and their pickup cancelled; any deposit already
              forfeited by an earlier no-show on this auction is refunded into that wallet
    Collected auctions can't be cancelled. The item goes back to 'new' (first auction) or 'relist'.
    Returns {"released": cents, "refunded": cents}."""
    reason = (reason or "").strip()
    if not reason:
        raise BidError("Give a reason for cancelling.")
    conn = get_conn()
    with conn.transaction(), conn.cursor() as cur:
        require_user_role(cur, actor_id, *STAFF_ROLES)
        # Same lock a bid takes, so no bid can slip in while we cancel.
        cur.execute("SELECT * FROM auctions WHERE auction_id = %s FOR UPDATE", (auction_id,))
        a = cur.fetchone()
        if a is None:
            raise BidError("This auction does not exist.")
        if a["status"] not in ("scheduled", "open", "sold"):
            raise BidError(f"This auction is already {a['status']}; there is nothing to cancel.")
        cur.execute("SELECT * FROM pickups WHERE auction_id = %s ORDER BY pickup_id FOR UPDATE", (auction_id,))
        pickups = cur.fetchall()
        if any(p["status"] == "picked_up" for p in pickups):
            raise BidError("This item was already collected and paid for, so the auction can't be cancelled.")

        affected = {p["buyer_id"] for p in pickups if p["status"] in ("awaiting", "no_show")}
        if a["status"] == "open" and a["leader_id"] is not None:
            affected.add(a["leader_id"])
        wallets = {}
        if affected:
            cur.execute("""SELECT w.user_id, u.no_show_count FROM wallets w JOIN users u USING (user_id)
                           WHERE w.user_id = ANY(%s) ORDER BY w.user_id FOR UPDATE OF w""", (sorted(affected),))
            wallets = {r["user_id"]: r for r in cur.fetchall()}

        released = refunded = 0
        if a["status"] == "open" and a["leader_id"] is not None:
            hold = hold_for(a["current_high_cents"], wallets[a["leader_id"]]["no_show_count"])
            cur.execute("UPDATE wallets SET held_cents = GREATEST(held_cents - %s, 0), updated_at = now() WHERE user_id = %s",
                        (hold, a["leader_id"]))
            released += hold
        for p in pickups:
            if p["status"] == "awaiting":                 # deposit was only held: release it
                cur.execute("UPDATE wallets SET held_cents = held_cents - %s, updated_at = now() WHERE user_id = %s",
                            (p["deposit_cents"], p["buyer_id"]))
                cur.execute("UPDATE pickups SET status = 'cancelled', completed_at = now(), handled_by = %s "
                            "WHERE pickup_id = %s", (actor_id, p["pickup_id"]))
                released += p["deposit_cents"]
            elif p["status"] == "no_show":                # deposit was taken: give it back (the strike stays)
                cur.execute("UPDATE wallets SET balance_cents = balance_cents + %s, updated_at = now() WHERE user_id = %s",
                            (p["deposit_cents"], p["buyer_id"]))
                cur.execute("INSERT INTO wallet_ledger (user_id, auction_id, entry_type, amount_cents, created_at) "
                            "VALUES (%s, %s, 'refund', %s, now())", (p["buyer_id"], auction_id, p["deposit_cents"]))
                refunded += p["deposit_cents"]

        cur.execute("""UPDATE auctions SET status = 'cancelled', cancelled_at = now(), cancelled_by = %s, cancel_reason = %s
                       WHERE auction_id = %s""", (actor_id, reason, auction_id))
        cur.execute("""UPDATE items SET item_status = CASE WHEN EXISTS (
                           SELECT 1 FROM auctions x WHERE x.item_id = %s AND x.auction_id <> %s AND x.status <> 'cancelled')
                         THEN 'relist' ELSE 'new' END
                       WHERE item_id = %s""", (a["item_id"], auction_id, a["item_id"]))
    return {"released": released, "refunded": refunded}
