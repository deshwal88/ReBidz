-- Upgrades a database built with the earlier schema (e.g. the current Neon load) to the new rules,
-- without reloading the 1.1M bids. Safe to run more than once. Runs as one transaction.
--
--   PowerShell:  Get-Content migration.sql | docker exec -i rutgers_postgresql psql -U postgres -d thrift
--   Neon:        psql "<DATABASE_URL>" -f migration.sql
--
-- A database rebuilt with generate_data.py already has all of this.

BEGIN;

-- ---------------------------------------------------------------- users: username, date of birth, demo card
ALTER TABLE users ADD COLUMN IF NOT EXISTS username      TEXT;
ALTER TABLE users ADD COLUMN IF NOT EXISTS date_of_birth DATE;
ALTER TABLE users ADD COLUMN IF NOT EXISTS card_brand    TEXT;
ALTER TABLE users ADD COLUMN IF NOT EXISTS card_last4    TEXT;
ALTER TABLE users ADD COLUMN IF NOT EXISTS card_exp      TEXT;

-- existing users: username = the part of the email before @ (dots -> underscores); add the id if two clash
UPDATE users u SET username = x.uname
FROM (SELECT user_id, replace(split_part(lower(email), '@', 1), '.', '_') AS base,
             CASE WHEN count(*) OVER (PARTITION BY replace(split_part(lower(email), '@', 1), '.', '_')) > 1
                  THEN replace(split_part(lower(email), '@', 1), '.', '_') || '_' || user_id
                  ELSE replace(split_part(lower(email), '@', 1), '.', '_') END AS uname
      FROM users) x
WHERE u.user_id = x.user_id AND u.username IS NULL;
ALTER TABLE users ALTER COLUMN username SET NOT NULL;

ALTER TABLE users DROP CONSTRAINT IF EXISTS users_card_last4_check;
ALTER TABLE users ADD  CONSTRAINT users_card_last4_check CHECK (card_last4 ~ '^[0-9]{4}$');
ALTER TABLE users DROP CONSTRAINT IF EXISTS users_card_exp_check;
ALTER TABLE users ADD  CONSTRAINT users_card_exp_check CHECK (card_exp ~ '^(0[1-9]|1[0-2])/[0-9]{2}$');
CREATE UNIQUE INDEX IF NOT EXISTS uq_users_username_ci ON users (lower(username));
CREATE UNIQUE INDEX IF NOT EXISTS uq_users_email_ci    ON users (lower(email));

-- ---------------------------------------------------------------- auctions: who cancelled and why
ALTER TABLE auctions ADD COLUMN IF NOT EXISTS cancelled_at  TIMESTAMPTZ;
ALTER TABLE auctions ADD COLUMN IF NOT EXISTS cancelled_by  INTEGER;
ALTER TABLE auctions ADD COLUMN IF NOT EXISTS cancel_reason TEXT;
ALTER TABLE auctions DROP CONSTRAINT IF EXISTS fk_auctions_canceller;
ALTER TABLE auctions ADD  CONSTRAINT fk_auctions_canceller FOREIGN KEY (cancelled_by) REFERENCES users (user_id);
CREATE UNIQUE INDEX IF NOT EXISTS uq_auctions_one_active_per_item ON auctions (item_id) WHERE status IN ('scheduled', 'open');
CREATE INDEX IF NOT EXISTS idx_auctions_scheduled_start ON auctions (start_at) WHERE status = 'scheduled';

-- ---------------------------------------------------------------- pickups: 'cancelled'
ALTER TABLE pickups DROP CONSTRAINT IF EXISTS pickups_status_check;
ALTER TABLE pickups ADD  CONSTRAINT pickups_status_check
      CHECK (status IN ('awaiting', 'picked_up', 'no_show', 'cancelled'));

-- ---------------------------------------------------------------- offers: no more accept step
-- Old pending offers (from the offer-and-accept rule) are closed; those items go back on the shelf below.
UPDATE second_chance_offers SET status = 'expired' WHERE status = 'pending';

-- ---------------------------------------------------------------- items: item_status from the latest auction
ALTER TABLE items ADD COLUMN IF NOT EXISTS item_status TEXT NOT NULL DEFAULT 'new';
ALTER TABLE items DROP CONSTRAINT IF EXISTS items_item_status_check;
ALTER TABLE items ADD  CONSTRAINT items_item_status_check
      CHECK (item_status IN ('new', 'live', 'awaiting_pickup', 'relist', 'sold'));

WITH latest AS (
    SELECT DISTINCT ON (item_id) item_id, auction_id, status
    FROM auctions ORDER BY item_id, start_at DESC, auction_id DESC
)
UPDATE items i SET item_status = CASE
        WHEN l.status IN ('scheduled', 'open') THEN 'live'
        WHEN l.status = 'sold' AND EXISTS (SELECT 1 FROM pickups p WHERE p.auction_id = l.auction_id AND p.status = 'picked_up') THEN 'sold'
        WHEN l.status = 'sold' AND EXISTS (SELECT 1 FROM pickups p WHERE p.auction_id = l.auction_id AND p.status = 'awaiting')  THEN 'awaiting_pickup'
        WHEN l.status = 'cancelled' AND l.auction_id = (SELECT min(auction_id) FROM auctions a2 WHERE a2.item_id = i.item_id) THEN 'new'
        ELSE 'relist' END
FROM latest l WHERE l.item_id = i.item_id;

CREATE INDEX IF NOT EXISTS idx_items_status_created ON items (item_status, created_at) WHERE item_status IN ('new', 'relist');

COMMIT;
ANALYZE users; ANALYZE items; ANALYZE auctions;

-- quick look at the result
SELECT item_status, count(*) FROM items GROUP BY 1 ORDER BY 2 DESC;
