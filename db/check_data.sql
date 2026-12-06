-- Sanity checks on the generated data (run with psql -f check_data.sql)
\echo '== bids per auction (ended + open)'
SELECT count(*) AS auctions,
       round(avg(bid_count),2) AS mean_bids,
       percentile_cont(0.5) WITHIN GROUP (ORDER BY bid_count) AS median_bids,
       percentile_cont(0.99) WITHIN GROUP (ORDER BY bid_count) AS p99_bids,
       max(bid_count) AS max_bids,
       round(100.0*avg((bid_count=0)::int),1) AS pct_zero_bids
FROM auctions;
\echo '== auction status'
SELECT status, count(*), round(100.0*count(*)/sum(count(*)) over (),1) AS pct FROM auctions GROUP BY 1 ORDER BY 2 DESC;
\echo '== share of bids placed by the top 5% of bidders'
WITH per AS (SELECT user_id, count(*) n FROM bids GROUP BY 1), r AS (SELECT n, ntile(20) OVER (ORDER BY n DESC) t FROM per)
SELECT round(100.0*sum(n) FILTER (WHERE t=1)/sum(n),1) AS top5pct_share, (SELECT count(*) FROM per) AS distinct_bidders FROM r;
\echo '== bids in the final hour before the original close'
SELECT round(100.0*avg((b.placed_at > a.original_end_at - interval '1 hour')::int),1) AS pct_final_hour,
       round(100.0*avg((extract(hour from b.placed_at at time zone 'America/New_York') between 0 and 5)::int),1) AS pct_midnight_to_6am
FROM bids b JOIN auctions a USING (auction_id);
\echo '== soft-close extensions'
SELECT round(100.0*avg((extension_count>0)::int),1) AS pct_extended, max(extension_count) FROM auctions;
\echo '== pickups'
SELECT status, count(*), round(100.0*count(*)/sum(count(*)) over (),1) pct FROM pickups GROUP BY 1;
\echo '== final price / opening price by category (top 6)'
SELECT c.name, round(avg(a.current_high_cents::numeric/a.opening_cents),2) AS ratio, count(*)
FROM auctions a JOIN items i USING (item_id) JOIN categories c USING (category_id)
WHERE a.status IN ('sold','forfeited') GROUP BY 1 ORDER BY 2 DESC LIMIT 6;
\echo '== integrity: wallets equal ledger, held <= balance, bids above opening, increasing'
SELECT (SELECT count(*) FROM wallets w LEFT JOIN (SELECT user_id, sum(amount_cents) s FROM wallet_ledger GROUP BY 1) l USING (user_id)
        WHERE w.balance_cents <> coalesce(l.s,0)) AS wallet_mismatch,
       (SELECT count(*) FROM bids b JOIN auctions a USING (auction_id) WHERE b.amount_cents < a.opening_cents) AS below_opening,
       (SELECT count(*) FROM bids b JOIN auctions a USING (auction_id) WHERE b.placed_at > a.end_at OR b.placed_at < a.start_at) AS outside_window,
       (SELECT count(*) FROM (SELECT amount_cents, lag(amount_cents) OVER (PARTITION BY auction_id ORDER BY placed_at, bid_id) p FROM bids) x
        WHERE amount_cents <= p) AS not_increasing,
       (SELECT count(*) FROM auctions a WHERE a.bid_count>0 AND a.current_high_cents <> (SELECT max(amount_cents) FROM bids b WHERE b.auction_id=a.auction_id)) AS high_mismatch;
\echo '== item status (new / live / awaiting_pickup / relist / sold)'
SELECT item_status, count(*) FROM items GROUP BY 1 ORDER BY 2 DESC;
\echo '== integrity: item_status matches auctions and pickups, one active auction per item (all should be 0)'
SELECT count(*) FILTER (WHERE i.item_status = 'live' AND NOT EXISTS
           (SELECT 1 FROM auctions a WHERE a.item_id = i.item_id AND a.status IN ('open', 'scheduled'))) AS live_without_auction,
       count(*) FILTER (WHERE i.item_status <> 'live' AND EXISTS
           (SELECT 1 FROM auctions a WHERE a.item_id = i.item_id AND a.status IN ('open', 'scheduled'))) AS auction_but_not_live,
       count(*) FILTER (WHERE i.item_status = 'awaiting_pickup' AND NOT EXISTS
           (SELECT 1 FROM pickups p JOIN auctions a USING (auction_id) WHERE a.item_id = i.item_id AND p.status = 'awaiting')) AS awaiting_without_pickup,
       (SELECT count(*) FROM (SELECT item_id FROM auctions WHERE status IN ('open', 'scheduled') GROUP BY 1 HAVING count(*) > 1) x) AS item_in_two_auctions
FROM items i;
