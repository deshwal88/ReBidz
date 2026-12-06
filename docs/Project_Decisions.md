# Thrift Store Auction: Final Build Decisions

Group 7 · Data Management for Advanced Data Science Application · Fall 2026
Decided Sun 11/22. Final deliverables due **Wed 12/9, 11:59 PM**; presentation **Thu 12/10**.

---

## 1. Tech stack

| Layer | Decision | Why | Notes |
|---|---|---|---|
| Database | **PostgreSQL** (local for development, **Neon** free tier for the live site) | Free hosting, real row locks (`SELECT … FOR UPDATE`), detailed query plans (`EXPLAIN (ANALYZE, BUFFERS)`) | Replaces MySQL: Aiven's free MySQL tier was retired. Note the switch on the project page. Neon free tier is ~0.5 GB; keep the database well under it |
| App | **Python + Flask**, server-rendered templates (Jinja) | Team knows Python; mockups convert directly to templates | Use `psycopg` (v3) for the database |
| Hosting | **Vercel** (Hobby plan, free) | Fast cold starts (~1 s), free, simple deploys from GitHub | Flask runs as serverless functions |
| Auth | **Flask-Login + hashed passwords** in `users.password_hash` | One less service; roles and access rules live in PostgreSQL either way | Firebase Auth dropped: adds wiring with no grading benefit. Revisit only if a teammate already knows it |
| Item photos | **Store image URLs** (or Supabase Storage / Vercel Blob if uploads are needed) | Vercel has no permanent disk | Placeholder images are fine for generated items |
| Code | **GitHub** repo, connected to Vercel | Auto-deploy on push; graded "documented codebase" | Include README with setup steps |

## 2. Rules for the Vercel + Neon setup

| Issue | Decision |
|---|---|
| Database connections from serverless functions | Use Neon's **pooled** connection string in production, never the direct one |
| No background jobs on Vercel | **Close expired auctions and lapsed pickups lazily**, when a page touches them. Document as a design decision |
| Loading 1.1M rows | Run the generator **from a laptop straight into Neon**, not through Vercel |
| Secrets | Database URL and Flask secret key in Vercel environment variables, never in the repo |
| Development | Everyone develops against a **local PostgreSQL**; scale experiments can run locally too |

## 3. Schema (from the midterm design, MySQL → PostgreSQL)

Same 11 tables: `users`, `wallets`, `wallet_ledger`, `categories`, `items`, `item_details`, `auctions`, `bids` (primary), `watchlist`, `second_chance_offers`, `pickups`.

| MySQL (midterm) | PostgreSQL (final) |
|---|---|
| `INT UNSIGNED AUTO_INCREMENT` | `INTEGER GENERATED ALWAYS AS IDENTITY` (`BIGINT` for `bids`, `wallet_ledger`) |
| `ENUM(...)` | `TEXT` + `CHECK` constraint (or native enum types) |
| `DATETIME(3)` | `TIMESTAMPTZ` |
| `FULLTEXT (title, brand)` | `tsvector` column + GIN index |
| `LOAD DATA INFILE` | `COPY ... FROM STDIN` |
| `EXPLAIN ANALYZE` | `EXPLAIN (ANALYZE, BUFFERS)` |

Money stays in **integer cents**. Design decisions from the midterm stay: high bid stored on `auctions`, running hold total on `wallets`, one `users` table with a role, descriptions in `item_details`.

## 3a. ER diagram

**Status: final.** PostgreSQL types, key columns, row counts from the actual full build. Foreign keys whose lines would clutter the picture (`items.listed_by`, `auctions.leader_id`, `pickups.handled_by`, `wallet_ledger.auction_id`) are tagged "→ table" on their rows. Every column is in `db/schema.sql` and in the Mermaid diagram below.

![ER diagram, final](ER_Diagram_Final.svg)

*Keep `ER_Diagram_Final.svg` in the same folder as this file for the picture to show. `ER_Diagram_Final.svg` is the sharp version for the project page.*

**Final ER diagram (PostgreSQL types, every column and foreign key).** Renders automatically on GitHub; elsewhere, paste it into [mermaid.live](https://mermaid.live).

```mermaid
erDiagram
    categories ||--o{ items : "has"
    users ||--o{ items : "lists (listed_by)"
    items ||--|| item_details : "is described by"
    items ||--o{ auctions : "runs as"
    auctions |o--o| auctions : "relisted as (relist_of)"
    users |o--o{ auctions : "leads (leader_id)"
    auctions ||--o{ bids : "receives"
    users ||--o{ bids : "places"
    users ||--o{ watchlist : "watches"
    auctions ||--o{ watchlist : "is watched in"
    auctions ||--o{ second_chance_offers : "offered again in"
    users ||--o{ second_chance_offers : "receives"
    auctions ||--o{ pickups : "collected through"
    users ||--o{ pickups : "buys (buyer_id)"
    users |o--o{ pickups : "handles (handled_by)"
    second_chance_offers |o--o| pickups : "runner-up's pickup"
    users ||--|| wallets : "owns"
    users ||--o{ wallet_ledger : "has entries"
    auctions |o--o{ wallet_ledger : "paid through"

    categories {
        smallint category_id PK
        text name UK
    }
    items {
        integer item_id PK
        smallint category_id FK
        integer listed_by FK "staff user"
        text title
        text brand
        text item_condition "new, like_new, good, fair"
        integer cost_cents
        text photo_url
        text data_source "collected, generated"
        timestamptz created_at
    }
    item_details {
        integer item_id PK, FK
        text description
    }
    auctions {
        integer auction_id PK
        integer item_id FK
        integer relist_of FK "previous auction"
        integer opening_cents
        integer min_increment_cents
        timestamptz start_at
        timestamptz original_end_at
        timestamptz end_at "moves on soft close"
        smallint extension_count
        text status "scheduled, open, sold, unsold, forfeited, cancelled"
        integer current_high_cents
        integer leader_id FK
        integer bid_count
    }
    bids {
        bigint bid_id PK
        integer auction_id FK
        integer user_id FK
        integer amount_cents
        timestamptz placed_at
    }
    watchlist {
        integer user_id PK, FK
        integer auction_id PK, FK
        timestamptz added_at
    }
    second_chance_offers {
        integer offer_id PK
        integer auction_id FK
        integer user_id FK
        integer amount_cents
        timestamptz offered_at
        timestamptz expires_at
        text status "pending, accepted, declined, expired"
    }
    pickups {
        integer pickup_id PK
        integer auction_id FK
        integer buyer_id FK
        integer offer_id FK
        integer final_cents
        integer deposit_cents
        timestamptz due_at
        text status "awaiting, picked_up, no_show"
        timestamptz completed_at
        integer handled_by FK "staff user"
    }
    users {
        integer user_id PK
        text role "bidder, staff, owner"
        text full_name
        text email UK
        text password_hash
        text status "active, suspended"
        integer win_count
        smallint no_show_count
        timestamptz created_at
    }
    wallets {
        integer user_id PK, FK
        integer balance_cents
        integer held_cents
        timestamptz updated_at
    }
    wallet_ledger {
        bigint entry_id PK
        integer user_id FK
        integer auction_id FK
        text entry_type "topup, deposit_capture, pickup_payment, forfeit, refund"
        integer amount_cents "signed"
        timestamptz created_at
    }
```

## 4. Auction rules (unchanged from the pitch)

| Rule | Value |
|---|---|
| Auction length | Staff/owner choose: 1 hour to 14 days (default 7 days); start now or at a scheduled time |
| Listing flow | New listing adds the item to **Items → New**; staff/owner schedule the auction from there. An item can never be in two auctions at once (unique index) |
| Item status | `new` → `live` → `awaiting_pickup` → `sold` (collected and paid); back to `relist` if no bids, both buyers miss pickup, or a later auction is cancelled |
| Opening price | Set by staff/owner; suggested cost + 10% (new) or 80% of the last opening (relist) |
| Deposit hold on leading bid | 20% (min $2); 40% for unreliable bidders; released when outbid |
| Minimum increment | $0.25 under $5 · $0.50 to $25 · $1 to $100 · $2.50 to $250 · $5 above (changed from the pitch's $1/$2/$5: thrift items are cheap, and a $1 step on a $3 item ends bidding too early) |
| Soft close | A bid in the last 2 min adds 2 min |
| Retractions | Not allowed |
| Pickup window | 3 days; no-show = deposit forfeited + strike; 3 strikes = suspended |
| Runner-up | If the winner misses pickup, the next-highest bidder **wins automatically** at their last bid (no accept step); deposit taken from their wallet, 3 days to collect. Stated next to the Place bid button |
| Ending early | Owner can end a live auction now: the leading bidder wins exactly as if time ran out (pickup due in 3 days) |
| Second no-show | Item goes back to Items → Relist (also if no runner-up or they can't cover the deposit) |
| Relisting | Staff/owner reschedule relist items; suggested opening 80% of the last |
| Cancelling | Staff/owner can cancel a scheduled, live or not-yet-collected auction with a reason: holds released, forfeited deposits refunded (`refund` ledger entry); collected auctions can't be cancelled |
| Sign-up | Full name, unique username (case-insensitive), unique email, password (8+), date of birth (18+), demo card (any digits; only brand, last 4, expiry stored). New accounts are bidders; login by email or username |

## 5. Access rules (must be enforced in Flask on every route)

| Data | Bidder | Staff | Owner |
|---|---|---|---|
| Listings, auctions, bid amounts | Read | Read | Read |
| Own bids, wins, wallet, watchlist | Read + write | No | Read |
| Other bidders' identities | No ("Bidder 3", own bids shown as "You") | Name + username on bid history; email on pickups only | Name + username on bid history; email on pickups |
| Other bidders' wallets | No | No | Read |
| Items and auctions | No | Create, edit, cancel | Read + write |
| Pickups | Own only | Read + mark collected / no-show | Read + mark collected / no-show |
| Reports, pricing rule, staff accounts | No | No | Read + write |

A page reachable by editing the URL is not protected; every route checks the logged-in user's role and ID.

## 6. Data generator

| Item | Decision |
|---|---|
| Language | Python (NumPy + Faker), one command, **fixed random seed**, rebuilds from an empty database |
| Test mode | `--scale 0.01` builds a tiny version in seconds |
| History | 3 years; listings grow from ~60 to ~120 a day, Mon–Sat (~90 average) |
| Primary table | **1,111,955 bids** (seed 42), simulated auction by auction |
| Skew (measured) | Median 6 bids per auction, average 10, top 1% over 56; 20% of auctions get no bids; top 5% of bidders place 52% of bids |
| Timing | ~40% of bids in the final hour; evening and weekend closes; quiet overnight; soft-close extensions simulated |
| Outcomes (measured) | 77% sell; ~7% no-shows → forfeits, strikes; the runner-up wins automatically; unsold items relisted once; typical final price 2.4× opening, 4–6× in vintage and designer categories |
| Money | Each user's wallet replayed in time order, so balances always equal the ledger and never go negative |
| Loading | Tables created without indexes → `COPY` → indexes and foreign keys → `ANALYZE` |
| Report | Prints row count, table size, index size and load time per table (needed on the project page) |
| Real data | 150–200 real store items if we collect them; otherwise all generated, stated honestly on the page |

Actual rows (full build, seed 42): bids 1,111,955 · watchlist ~272K · wallet_ledger ~249K · auctions ~112K · items ~99K · item_details ~99K · pickups ~92K · users 40,010 · wallets 40,010 · second_chance_offers ~5.5K · categories 40. Database ~293 MB (over the guideline's ~256 MB recommendation, which isn't graded; fits Neon's free tier). Full build takes ~40 s locally. Files: `db/` folder (see `db/README.md`).

## 7. Plan and split

| When | Data & database | Backend | Frontend & docs |
|---|---|---|---|
| 11/22–11/28 | Generator, load 1.1M bids locally, record counts/sizes/load time | Flask skeleton, Flask-Login, role checks, bid transaction | Convert Replit mockups to Jinja templates |
| 11/29–12/5 | Behavior-at-scale experiments (below) | Wallet, watchlist, listing form, pickup queue, no-shows, second-chance offers, lazy closing | Owner dashboard queries and pages |
| 12/6–12/8 | Load Neon, concurrency demo script, final numbers | Deploy to Vercel, sample accounts, test from another machine | User guide per role with screenshots; update project page |
| 12/9 | Buffer; PDF of project page to Canvas; try two other teams' sites | | |

**Behavior-at-scale experiments** (query plan + timing, before and after):
1. "My bids" and an auction's bid history, with and without their indexes.
2. Stored vs computed current high bid (the design decision promised in the pitch).
3. The slowest owner-dashboard query, and its fix.

## 8. Final deliverables checklist (due 12/9)

- [ ] Live site link on the project page, reachable from someone else's machine
- [ ] Sample sign-ins for bidder, staff and owner (created for this purpose only)
- [ ] ≥1M rows in `bids`, produced by the submitted script
- [ ] Per-table row counts, table + index sizes, load time on the project page
- [ ] Access rules enforced in the app
- [ ] One user guide per role (~1 page each, screenshots, sample sign-in)
- [ ] Documented code + README with setup instructions
- [ ] Project page sections: value proposition, working with the data, behavior at scale, engineering difficulties (incl. one thing that didn't work), sustainability, given more time
- [ ] Final schema and user guides on the page; PDF/Word copy submitted to Canvas

## 9. Still open

| Question | Owner | Needed by |
|---|---|---|
| Collect 150–200 real store items, or generate everything? | Team | 11/24 |
| Who takes which column of the split? | Team | 11/23 |

## 10. Some changes are made on 4th December some are mine
