# Database: schema and data generator

| File | What it is |
|---|---|
| `schema.sql` | Creates the 11 tables (primary keys, `CHECK` constraints). Drops existing tables first. |
| `indexes.sql` | Foreign keys and secondary indexes, added after loading. |
| `generate_data.py` | Simulates 3 years of store activity and loads everything with `COPY`. Runs both SQL files for you. |
| `migration.sql` | Upgrades a database loaded with the earlier schema (e.g. Neon) to the current one **without reloading**: usernames, item status, cancel columns, demo card columns, new indexes. Safe to run twice. |
| `check_data.sql` | Sanity checks: bids per auction, skew, timing, no-shows, price ratios, and integrity (wallets equal ledger, bids increasing). |
| `load_report.md` | Row counts, table and index sizes, load time from the last full build. |
| `showcase.csv` | The real, photographed items that run as the **only live auctions** (template rows: replace with yours). |

## Run it

```bash
pip install -r requirements.txt
export DATABASE_URL="postgresql://user:password@localhost:5432/thrift"
python generate_data.py --scale 0.02     # quick test build (seconds)
python generate_data.py                  # full build: ~1.1M bids, ~40 s locally
python generate_data.py --showcase showcase.csv --end-date "2026-12-09 12:00"   # final build
psql "$DATABASE_URL" -f check_data.sql
```

- Same `--seed` and `--end-date` → identical data every time. Without `--end-date` the history ends "now", so counts shift slightly between runs.
- It **drops and rebuilds** every table, so never point it at a database you want to keep.
- **Already loaded the old schema?** Run `migration.sql` instead of rebuilding: `psql "$DATABASE_URL" -f migration.sql` (PowerShell + Docker: `Get-Content migration.sql | docker exec -i rutgers_postgresql psql -U postgres -d thrift`).
- **Neon:** load through the **direct** connection string, not the pooled one. Expect the load to take a few minutes over the network.
- Needs about 1.3 GB of free memory for the full build.

## Showcase items (the live auctions)

Only the items in `showcase.csv` are live; every generated auction has closed at least 10 days before the end of the history, and the app shows a category placeholder wherever `photo_url` is empty.

1. Photograph 10–15 items and save the files in the Flask app's `static/items/` folder.
2. Add one row per item to `showcase.csv`:

| Column | Example | Notes |
|---|---|---|
| `title` | Denim Trucker Jacket | |
| `brand` | Levi's | optional |
| `category` | Vintage Outerwear | must match a category name in `generate_data.py` (the script lists them if one doesn't match) |
| `condition` | good | `new`, `like_new`, `good` or `fair` |
| `cost_dollars` | 14 | what the store paid; 0 = donated. Opening price = cost + 10% |
| `photo` | denim-jacket.jpg | file name in `static/items/` (or a full `/path` or URL) |
| `description` | Light wash, size M… | optional |
| `ends_in_days` | 1 | days after the end of the history; the auction closes that evening (7–9 p.m.). Leave empty for a normal 7-day run |

3. Build with a fixed end time, so rebuilds are identical and the auctions close when you want them to:

```bash
python generate_data.py --showcase showcase.csv --end-date "2026-12-09 12:00"
```

With that end date, `ends_in_days = 1` closes an item on the evening of Thu 12/10 (presentation night). Each item is marked `data_source = 'collected'`, already has some bids, is watched by the demo bidder, and about half include a bid from the demo bidder. **Rebuild on Neon with the final end date just before the site goes live**, or the showcase auctions will have closed.

## Demo sign-ins

| Role | Email | Password |
|---|---|---|
| Bidder | `bidder@demo.edu` | `Thrift-Demo-2026` |
| Staff | `staff@demo.edu` | `Thrift-Demo-2026` |
| Owner | `owner@demo.edu` | `Thrift-Demo-2026` |

Change the password with `--demo-password` before the site goes live (don't reuse one you use elsewhere). Passwords are stored as werkzeug `pbkdf2:sha256` hashes, so Flask's `check_password_hash` works. Generated users have the password hash `!` and cannot sign in.

## What the full build produced (seed 42)

| Table | Rows | Total size |
|---|---:|---:|
| bids | 1,111,955 | 145 MB |
| watchlist | ~272K | 23 MB |
| wallet_ledger | ~249K | 30 MB |
| auctions | ~112K | 19 MB |
| items / item_details | ~99K each | 20 MB / 17 MB |
| pickups | ~92K | 18 MB |
| users / wallets | 40,010 each | 8 MB / 3 MB |
| second_chance_offers | ~5.5K | 1 MB |
| categories | 40 | — |
| **Database** | | **~293 MB** |

Measured distributions: median 6 bids per auction, average 10, top 1% above 56; 20% of auctions get no bids; 77% sell; top 5% of bidders place 52% of bids; 40% of bids land in the final hour, 2% between midnight and 6 a.m.; 31% of auctions get a soft-close extension; 6.9% no-shows; typical final price 2.4× the opening price, 4–6× in vintage and designer categories.
