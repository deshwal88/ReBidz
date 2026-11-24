"""Auction rules, each as one all-or-nothing transaction.

  place_bid        lock the auction and the wallets, check the rules, move the hold, record the bid
  close_expired    lazily close auctions whose end time has passed (Vercel has no background jobs)
  complete_pickup  staff: buyer collected the item; take the deposit and the rest of the price
  mark_no_show     staff: buyer did not come; forfeit the deposit, add a strike, offer the item to the runner-up
  answer_offer     bidder: accept or decline a second-chance offer

Money is in integer cents. Times come from the database clock (now()), never from Python.
"""
from ..db import get_conn

SOFT_CLOSE_SECONDS = 120     # a bid in the last 2 minutes adds 2 minutes
PICKUP_DAYS = 3
OFFER_HOURS = 24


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
    """Close open auctions whose end time has passed. Called at the start of pages that show auctions.
    SKIP LOCKED: if another request is already closing an auction, leave it to that request."""
    conn = get_conn()
    closed = 0
    with conn.transaction(), conn.cursor() as cur:
        cur.execute("""SELECT a.auction_id, a.end_at, a.current_high_cents, a.leader_id, a.bid_count, u.no_show_count
                       FROM auctions a LEFT JOIN users u ON u.user_id = a.leader_id
                       WHERE a.status = 'open' AND a.end_at <= now()
                       ORDER BY a.end_at LIMIT %s FOR UPDATE OF a SKIP LOCKED""", (limit,))
        for a in cur.fetchall():
            if a["bid_count"] == 0:
                cur.execute("UPDATE auctions SET status = 'unsold' WHERE auction_id = %s", (a["auction_id"],))
            else:
                # The winner's hold becomes the deposit and stays held until pickup.
                deposit = hold_for(a["current_high_cents"], a["no_show_count"])
                cur.execute("UPDATE auctions SET status = 'sold' WHERE auction_id = %s", (a["auction_id"],))
                cur.execute("""INSERT INTO pickups (auction_id, buyer_id, final_cents, deposit_cents, due_at, status)
                               VALUES (%s, %s, %s, %s, %s + make_interval(days => %s), 'awaiting')""",
                            (a["auction_id"], a["leader_id"], a["current_high_cents"], deposit, a["end_at"], PICKUP_DAYS))
                cur.execute("UPDATE users SET win_count = win_count + 1 WHERE user_id = %s", (a["leader_id"],))
            closed += 1
        # second-chance offers nobody answered in time
        cur.execute("UPDATE second_chance_offers SET status = 'expired' WHERE status = 'pending' AND expires_at <= now()")
    return closed


def complete_pickup(pickup_id, staff_id):
    conn = get_conn()
    with conn.transaction(), conn.cursor() as cur:
        require_user_role(cur, staff_id, "staff")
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
    return cash


def mark_no_show(pickup_id, staff_id):
    conn = get_conn()
    with conn.transaction(), conn.cursor() as cur:
        require_user_role(cur, staff_id, "staff")
        cur.execute("SELECT * FROM pickups WHERE pickup_id = %s FOR UPDATE", (pickup_id,))
        p = cur.fetchone()
        if p is None or p["status"] != "awaiting":
            raise BidError("This pickup is not waiting to be collected.")
        cur.execute("SELECT 1 FROM wallets WHERE user_id = %s FOR UPDATE", (p["buyer_id"],))
        cur.execute("INSERT INTO wallet_ledger (user_id, auction_id, entry_type, amount_cents, created_at) "
                    "VALUES (%s, %s, 'forfeit', %s, now())", (p["buyer_id"], p["auction_id"], -p["deposit_cents"]))
        cur.execute("UPDATE wallets SET balance_cents = balance_cents - %s, held_cents = held_cents - %s, updated_at = now() "
                    "WHERE user_id = %s", (p["deposit_cents"], p["deposit_cents"], p["buyer_id"]))
        cur.execute("UPDATE pickups SET status = 'no_show', completed_at = now(), handled_by = %s WHERE pickup_id = %s",
                    (staff_id, pickup_id))
        cur.execute("UPDATE users SET no_show_count = no_show_count + 1, "
                    "status = CASE WHEN no_show_count + 1 >= 3 THEN 'suspended' ELSE status END WHERE user_id = %s",
                    (p["buyer_id"],))
        cur.execute("UPDATE auctions SET status = 'forfeited' WHERE auction_id = %s", (p["auction_id"],))
        # Second chance: the runner-up's best bid (only once per auction, only active bidders).
        cur.execute("""SELECT b.user_id, max(b.amount_cents) AS amount FROM bids b JOIN users u USING (user_id)
                       WHERE b.auction_id = %s AND b.user_id <> %s AND u.status = 'active'
                       GROUP BY b.user_id ORDER BY amount DESC LIMIT 1""", (p["auction_id"], p["buyer_id"]))
        ru = cur.fetchone()
        cur.execute("SELECT 1 FROM second_chance_offers WHERE auction_id = %s", (p["auction_id"],))
        if ru and cur.fetchone() is None:
            cur.execute("""INSERT INTO second_chance_offers (auction_id, user_id, amount_cents, offered_at, expires_at, status)
                           VALUES (%s, %s, %s, now(), now() + make_interval(hours => %s), 'pending')""",
                        (p["auction_id"], ru["user_id"], ru["amount"], OFFER_HOURS))
            return True
    return False


def answer_offer(offer_id, user_id, accept):
    conn = get_conn()
    with conn.transaction(), conn.cursor() as cur:
        require_user_role(cur, user_id, "bidder")
        cur.execute("SELECT * FROM second_chance_offers WHERE offer_id = %s AND user_id = %s FOR UPDATE", (offer_id, user_id))
        o = cur.fetchone()
        if o is None:
            raise BidError("Offer not found.")
        cur.execute("SELECT now() >= %s AS expired", (o["expires_at"],))
        if o["status"] != "pending" or cur.fetchone()["expired"]:
            raise BidError("This offer is no longer open.")
        if not accept:
            cur.execute("UPDATE second_chance_offers SET status = 'declined' WHERE offer_id = %s", (offer_id,))
            return None
        cur.execute("SELECT w.balance_cents, w.held_cents, u.no_show_count FROM wallets w JOIN users u USING (user_id) "
                    "WHERE w.user_id = %s FOR UPDATE OF w", (user_id,))
        w = cur.fetchone()
        deposit = hold_for(o["amount_cents"], w["no_show_count"])
        if w["balance_cents"] - w["held_cents"] < deposit:
            raise BidError(f"Accepting holds a ${deposit / 100:,.2f} deposit. Top up your wallet first.")
        cur.execute("UPDATE wallets SET held_cents = held_cents + %s, updated_at = now() WHERE user_id = %s", (deposit, user_id))
        cur.execute("UPDATE second_chance_offers SET status = 'accepted' WHERE offer_id = %s", (offer_id,))
        cur.execute("""INSERT INTO pickups (auction_id, buyer_id, offer_id, final_cents, deposit_cents, due_at, status)
                       VALUES (%s, %s, %s, %s, %s, now() + make_interval(days => %s), 'awaiting')""",
                    (o["auction_id"], user_id, offer_id, o["amount_cents"], deposit, PICKUP_DAYS))
        cur.execute("UPDATE auctions SET status = 'sold' WHERE auction_id = %s", (o["auction_id"],))
        cur.execute("UPDATE users SET win_count = win_count + 1 WHERE user_id = %s", (user_id,))
        return deposit
