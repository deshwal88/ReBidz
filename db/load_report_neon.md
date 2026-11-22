# Load report

Generated 2026-11-22 18:10 EST · scale 1.0 · seed 42

| Table | Rows | Table size | Index size | Total |
|---|---:|---:|---:|---:|
| bids | 1,102,207 | 63.4 MB | 80.4 MB | 143.9 MB |
| wallet_ledger | 248,221 | 17.0 MB | 12.5 MB | 29.6 MB |
| watchlist | 269,637 | 11.5 MB | 11.2 MB | 22.8 MB |
| items | 97,358 | 16.3 MB | 3.8 MB | 20.2 MB |
| auctions | 110,250 | 10.6 MB | 8.1 MB | 18.7 MB |
| pickups | 91,444 | 8.6 MB | 8.5 MB | 17.1 MB |
| item_details | 97,358 | 14.6 MB | 2.1 MB | 16.7 MB |
| users | 40,010 | 4.4 MB | 3.3 MB | 7.8 MB |
| wallets | 40,010 | 2.0 MB | 0.9 MB | 2.9 MB |
| second_chance_offers | 5,486 | 0.5 MB | 0.3 MB | 0.9 MB |
| categories | 40 | 0.0 MB | 0.0 MB | 0.0 MB |

**Database size:** 288.5 MB

| Step | Seconds |
|---|---:|
| users | 2.7 |
| items | 1.7 |
| auctions and bids (simulation) | 11.9 |
| pickups, no-shows, offers | 0.8 |
| wallets and ledger | 1.1 |
| watchlist | 1.0 |
| final ids and rows | 8.4 |
| create tables (schema.sql) | 0.2 |
| COPY all tables | 7.5 |
| reset id sequences | 0.1 |
| foreign keys + indexes | 2.8 |
| ANALYZE | 0.7 |
| **Total** | **40.9** |
