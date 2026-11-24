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
  services/auctions.py ALL money-moving transactions (bid, close, pickup, no-show, offers)
  routes/bidder.py     /  /auction/<id>  /my/bids  /my/wallet  /my/wins
  routes/staff.py      /staff/pickups  /staff/listings/new   (staff + owner)
  routes/owner.py      /owner/   dashboard queries
  templates/           Jinja pages, black-and-white mockup style
  static/              style.css, placeholder.svg, items/ (showcase photos go here)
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
| Pickup: deposit captured, rest charged; no-show forfeits deposit, adds a strike, 3 strikes suspends, runner-up gets a 24h offer | `complete_pickup`, `mark_no_show`, `answer_offer` |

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
| `/staff/pickups/<id>/collected` | 403 | allowed | 403 | login redirect |
| `/staff/listings/new` | 403 | 200 | 200 | login redirect |
| `/owner/` | 403 | 403 | 200 | login redirect |
| suspended account | 403 | 403 | 403 | login redirect |

## TODO (ideas, split as you like)

- CSRF protection (Flask-WTF) on POST forms before going live
- Sign-up page (create user + wallet in one transaction)
- Photo upload for new listings (now a URL field), edit/cancel a listing with no bids
- Relist unsold items once at 80% of the opening price (staff button)
- Owner dashboard: per-category opening-price recommendation, export to CSV
- Behavior-at-scale section: `EXPLAIN (ANALYZE, BUFFERS)` on the browse, auction-history and dashboard queries, with and without indexes
