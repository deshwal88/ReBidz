# Load report

Generated 2026-11-22 17:37 EST · scale 1.0 · seed 42

| Table | Rows | Table size | Index size | Total |
|---|---:|---:|---:|---:|
| bids | 1,100,064 | 63.2 MB | 80.3 MB | 143.5 MB |
| wallet_ledger | 247,894 | 16.9 MB | 12.5 MB | 29.5 MB |
| watchlist | 267,948 | 11.3 MB | 11.3 MB | 22.6 MB |
| items | 97,343 | 16.1 MB | 3.8 MB | 20.0 MB |
| auctions | 110,141 | 10.5 MB | 8.1 MB | 18.6 MB |
| pickups | 91,270 | 8.6 MB | 8.5 MB | 17.1 MB |
| item_details | 97,343 | 14.5 MB | 2.1 MB | 16.6 MB |
| users | 40,010 | 4.3 MB | 3.3 MB | 7.7 MB |
| wallets | 40,010 | 2.0 MB | 0.9 MB | 2.9 MB |
| second_chance_offers | 5,492 | 0.4 MB | 0.3 MB | 0.7 MB |
| categories | 40 | 0.0 MB | 0.0 MB | 0.0 MB |

**Database size:** 288.4 MB

| Step | Seconds |
|---|---:|
| users | 4.3 |
| items | 2.3 |
| auctions and bids (simulation) | 12.4 |
| pickups, no-shows, offers | 1.3 |
| wallets and ledger | 1.2 |
| watchlist | 1.4 |
| final ids and rows | 8.7 |
| create tables (schema.sql) | 0.2 |
| COPY all tables | 5.2 |
| reset id sequences | 0.0 |
| foreign keys + indexes | 2.2 |
| ANALYZE | 0.5 |
| **Total** | **40.0** |
