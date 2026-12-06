# ReBidz web app (Flask starter)

Flask + psycopg 3 + Flask-Login on the PostgreSQL database built by `db/generate_data.py`.
Plain SQL everywhere (no ORM), so every query can be shown and timed with `EXPLAIN ANALYZE` for the report.

## Run locally

```bash
cd app
python -m venv .venv && .venv\Scripts\activate      # macOS/Linux: source .venv/bin/activate
pip install -r requirements.txt
copy .env.example .env                                # then put your DATABASE_URL and SECRET_KEY in it
python run.py                                         # http://127.0.0.1:5000
```

Sign in with `bidder@demo.edu`, `staff@demo.edu`, `owner@demo.edu` (password from the generator, default `Thrift-Demo-2026`).
Generated users have no password, so they can't sign in.

## Deploy to Vercel

1. Import the repo in Vercel and set **Root Directory** to `app`.
2. Environment variables: `DATABASE_URL` = the **pooled** Neon string (host contains `-pooler`), `SECRET_KEY` = a random string.
3. Leave **Build Command** blank; Vercel detects `main.py` as the Flask entry point and routes requests to the Flask app. Do not add a catch-all rewrite.

## Structure

```
app/
  __init__.py          create_app(): config, blueprints, filters, error pages
  db.py                one psycopg connection per request; query() helper
  auth.py              User class, login/logout, role_required("bidder" | "staff" | "owner")
  filters.py           money, timeleft, local time, photo() placeholder
  services/auctions.py ALL money-moving transactions (bid, open/close, schedule, pickup, no-show, cancel)
  auth.py              also /signup (validation in validate_signup)
  routes/bidder.py     /  /auction/<id>  /my/bids  /my/wallet  /my/wins
  routes/staff.py      /staff/items (new/relist/scheduled/sold)  /staff/items/<id>/schedule  /staff/listings/new
                       /staff/pickups  /staff/auctions/<id>/cancel   (staff + owner)
  routes/owner.py      /owner/   dashboard queries
  templates/           Jinja pages; Material-style dark theme (navy, blue #213F84, beige #F1EAD2) in static/css/style.css
  static/              css/style.css, img/thrift-pattern.svg (background watermark), placeholder.svg, items/ (showcase photos go here)
main.py                Vercel Flask entry point
run.py                 local entry point
```

## Rules the code enforces

| Rule | Where |
|---|---|
| Every page checks the role; wrong role gets 403, signed-out gets the login page | `role_required` in `auth.py` |
| Bid locks the auction row (`FOR UPDATE`), then both wallets in `user_id` order (no deadlocks) | `place_bid` |
| Leader's hold = 20% of bid (40% after a no-show), min $2; released when outbid | `hold_for`, `place_bid` |
| Increments $0.25 / $0.50 / $1 / $2.50 / $5 | `increment` |
| Bid in the last 2 minutes extends the auction 2 minutes | `place_bid` |
| Expired auctions close lazily on page loads (`SKIP LOCKED`), since Vercel has no background jobs | `close_expired` |
| Scheduled auctions open lazily too; auction length 1 hour to 14 days | `close_expired`, `schedule_auction` |
| An item is never in two auctions: greyed-out button, item row locked and re-checked, unique index `uq_auctions_one_active_per_item` | `schedule_auction` |
| `items.item_status` (new / live / awaiting_pickup / relist / sold) changes in the same transaction as each step | every service function |
| Collected: deposit captured, rest charged, item `sold` | `complete_pickup` |
| No-show: deposit forfeited, strike (3 = suspended). 1st no-show: runner-up wins automatically, deposit taken from their wallet, 3 days to collect. 2nd no-show (or no runner-up / can't cover deposit): item back to `relist` | `mark_no_show` |
| End auction now (owner only): the leading bidder wins as if time ran out; pickup goes into the queue | `end_auction_now`, `settle_closed` |
| Cancel (staff/owner, reason required): leader hold or pickup deposit released, forfeited deposits refunded; collected auctions can't be cancelled | `cancel_auction` |
| Bid history: bidders anonymous to each other ("Bidder 3" / "You"); staff and owner see name + username | `auction_state` in `routes/bidder.py` |
| Live countdowns tick every second on the server's clock (offset sent with the page); the auction page asks `/auction/<id>/status` every 10 s for new bids, extensions and status changes | `base.html`, `auction.html`, `auction_status` |
| Sign-up: unique username and email ignoring case (unique indexes), 18+, password hashed, demo card keeps only brand/last 4/expiry; user + wallet in one transaction | `signup`, `validate_signup` |

Database time (`now()`) is used for all deadlines, never the web server's clock.

## Tested (Flask test client, local DB)

All pages for each role and signed out; 403s for wrong roles; too-low bid, already-leading, insufficient funds;
valid bid moves the hold from the old leader to the new one; staff collect, no-show and second-chance offer;
new listing; wallet top-up. `db/check_data.sql` integrity row stays all zeros afterwards.

### Access-rule test matrix (24 Nov 2026)

Automated Flask test cases verify:

| Test | bidder | staff | owner | signed out |
|---|---|---|---|---|
| `/my/bids` | 200 | 403 | 403 | login redirect |
| `/staff/pickups` | 403 | 200 | 200 | login redirect |
| `/staff/pickups/<id>/collected` | 403 | allowed | allowed | login redirect |
| `/staff/items`, `/staff/auctions/<id>/cancel` | 403 | allowed | allowed | login redirect |
| `/signup` | — | — | — | 200 |
| `/staff/listings/new` | 403 | 200 | 200 | login redirect |
| `/owner/` | 403 | 403 | 200 | login redirect |
| suspended account | 403 | 403 | 403 | login redirect |

## TODO (ideas, split as you like)

- CSRF protection (Flask-WTF) on POST forms before going live
- Photo upload for new listings (now a URL field); edit an item in Items → New
- Relist unsold items once at 80% of the opening price (staff button)
- Owner dashboard: per-category opening-price recommendation, export to CSV
- Behavior-at-scale section: `EXPLAIN (ANALYZE, BUFFERS)` on the browse, auction-history and dashboard queries, with and without indexes
