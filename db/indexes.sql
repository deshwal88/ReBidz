-- Thrift Store Auction — foreign keys and secondary indexes.
-- Run after the data is loaded (generate_data.py does this for you), then ANALYZE.
-- Only indexes that a known query needs are created; the behavior-at-scale experiments
-- drop and re-create some of these to measure their effect.

-- ---------------------------------------------------------------- foreign keys
ALTER TABLE wallets              ADD CONSTRAINT fk_wallets_user      FOREIGN KEY (user_id)     REFERENCES users (user_id);
ALTER TABLE wallet_ledger        ADD CONSTRAINT fk_ledger_user       FOREIGN KEY (user_id)     REFERENCES users (user_id);
ALTER TABLE wallet_ledger        ADD CONSTRAINT fk_ledger_auction    FOREIGN KEY (auction_id)  REFERENCES auctions (auction_id);
ALTER TABLE items                ADD CONSTRAINT fk_items_category    FOREIGN KEY (category_id) REFERENCES categories (category_id);
ALTER TABLE items                ADD CONSTRAINT fk_items_staff       FOREIGN KEY (listed_by)   REFERENCES users (user_id);
ALTER TABLE item_details         ADD CONSTRAINT fk_details_item      FOREIGN KEY (item_id)     REFERENCES items (item_id);
ALTER TABLE auctions             ADD CONSTRAINT fk_auctions_item     FOREIGN KEY (item_id)     REFERENCES items (item_id);
ALTER TABLE auctions             ADD CONSTRAINT fk_auctions_relist   FOREIGN KEY (relist_of)   REFERENCES auctions (auction_id);
ALTER TABLE auctions             ADD CONSTRAINT fk_auctions_leader   FOREIGN KEY (leader_id)   REFERENCES users (user_id);
ALTER TABLE auctions             ADD CONSTRAINT fk_auctions_canceller FOREIGN KEY (cancelled_by) REFERENCES users (user_id);
ALTER TABLE bids                 ADD CONSTRAINT fk_bids_auction      FOREIGN KEY (auction_id)  REFERENCES auctions (auction_id);
ALTER TABLE bids                 ADD CONSTRAINT fk_bids_user         FOREIGN KEY (user_id)     REFERENCES users (user_id);
ALTER TABLE watchlist            ADD CONSTRAINT fk_watch_user        FOREIGN KEY (user_id)     REFERENCES users (user_id);
ALTER TABLE watchlist            ADD CONSTRAINT fk_watch_auction     FOREIGN KEY (auction_id)  REFERENCES auctions (auction_id);
ALTER TABLE second_chance_offers ADD CONSTRAINT fk_offers_auction    FOREIGN KEY (auction_id)  REFERENCES auctions (auction_id);
ALTER TABLE second_chance_offers ADD CONSTRAINT fk_offers_user       FOREIGN KEY (user_id)     REFERENCES users (user_id);
ALTER TABLE pickups              ADD CONSTRAINT fk_pickups_auction   FOREIGN KEY (auction_id)  REFERENCES auctions (auction_id);
ALTER TABLE pickups              ADD CONSTRAINT fk_pickups_buyer     FOREIGN KEY (buyer_id)    REFERENCES users (user_id);
ALTER TABLE pickups              ADD CONSTRAINT fk_pickups_offer     FOREIGN KEY (offer_id)    REFERENCES second_chance_offers (offer_id);
ALTER TABLE pickups              ADD CONSTRAINT fk_pickups_staff     FOREIGN KEY (handled_by)  REFERENCES users (user_id);

-- ---------------------------------------------------------------- secondary indexes
CREATE INDEX idx_bids_auction_amount   ON bids (auction_id, amount_cents);      -- bid history / high bid of one auction
CREATE INDEX idx_bids_user_time        ON bids (user_id, placed_at);            -- "my bids"
CREATE INDEX idx_auctions_status_end   ON auctions (status, end_at);            -- open auctions ending soonest
CREATE INDEX idx_auctions_item         ON auctions (item_id);
CREATE INDEX idx_items_category        ON items (category_id);
CREATE INDEX idx_items_search          ON items USING GIN (search);             -- title / brand search
CREATE INDEX idx_watch_auction         ON watchlist (auction_id);               -- watcher count per auction
CREATE INDEX idx_ledger_user_time      ON wallet_ledger (user_id, created_at);
CREATE INDEX idx_pickups_status_due    ON pickups (status, due_at);             -- staff pickup queue
CREATE INDEX idx_pickups_buyer         ON pickups (buyer_id);
CREATE INDEX idx_pickups_auction       ON pickups (auction_id);
CREATE INDEX idx_offers_user_status    ON second_chance_offers (user_id, status);

-- ---------------------------------------------------------------- rules enforced by unique indexes
CREATE UNIQUE INDEX uq_users_username_ci  ON users (lower(username));          -- usernames unique, ignoring case
CREATE UNIQUE INDEX uq_users_email_ci     ON users (lower(email));             -- same for email
CREATE UNIQUE INDEX uq_auctions_one_active_per_item ON auctions (item_id)      -- an item is never in two live auctions
       WHERE status IN ('scheduled', 'open');
CREATE INDEX idx_items_status_created  ON items (item_status, created_at)      -- staff Items page (new / relist tabs)
       WHERE item_status IN ('new', 'relist');
CREATE INDEX idx_auctions_scheduled_start ON auctions (start_at) WHERE status = 'scheduled';  -- opening scheduled auctions
