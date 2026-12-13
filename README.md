# btc5m-paper-tracker — PAPER trading only

Always-on paper tracker for **Polymarket US** 5-minute Up/Down markets on **BTC, ETH and SOL**
(slugs `cpc-btc-updown-5m-…`, `cpceth-eth-updown-5m-…`, `cpcsol-sol-updown-5m-…` with the UTC window start `YYYY-MM-DD-HHMMz`).
No real orders, no wallet, no keys, no secrets: it only makes read-only public GET requests
(gateway.polymarket.us, Polymarket Gamma/CLOB for BTC comparison, Coinbase spot).

Strategy (identical for every coin; config at the top of `tracker.py`): when fewer than 90 s remain, poll every ~2 s; the first time either side's best ask
is 0.75–0.85, simulate a $1 buy at that ask (one trade per market per coin; fee = 0.11 × contracts × p × (1−p)).
After entry it keeps polling until close and records our side's best-bid range (post_min_bid, post_min_secs_left, post_max_bid, post_last_bid; every poll is in the polls table).
**Each coin is its own $100 paper account: balance = $100 + that coin's all-time net P&L.**

## Multi-coin design (added Dec 13, 2026)
- One DB, one tracker process, one thread (own sqlite connection) per coin, so each coin gets its own ~2 s cadence (~40 polls in the final 90 s).
- `markets.coin` and `polls.coin` columns ('BTC' | 'ETH' | 'SOL'); all rows recorded before the change are BTC (column default). slug is still unique per market.
- ETH/SOL settle exactly like BTC (market status MARKET_STATUS_RESOLVED, outcomePrices ["1","0"]=Up / ["0","1"]=Down, feeCoefficient 0.11).
- Columns btc_open / btc_entry / btc_close hold the coin's own Coinbase USD spot (ETH-USD, SOL-USD for those coins) — names are historical.
- polymarket.com comparison columns (com_*) are filled for BTC only; ETH/SOL leave them NULL.
- Env `TRACK_COINS=BTC,ETH,SOL` (default) selects coins.

## How it runs
- `.github/workflows/tracker.yml` runs `gh/run_job.sh` on GitHub Actions (public repo = free minutes).
- Each job runs ~5h40m, dispatches the next run ~2.5 min before its end, then exits cleanly a few seconds after a window closes
  (long before the next entry window). A concurrency group keeps exactly one tracker running; a schedule (:07/:27/:47) restarts the chain if it ever breaks.
- Data is committed every ~5 minutes and at job end: `data/btc5m_us.sql` (SQL text dump of the sqlite DB; tables markets, polls),
  `data/markets_us.csv`, `logs/tracker_latest.log`, `logs/runner_status.txt` (last_sync).

## Read results
```
git clone https://github.com/ryanmattiza-ai/btc5m-paper-tracker && cd btc5m-paper-tracker
python3 gh/restore.py data/btc5m_us.sql work/btc5m_us.sqlite
BTC5M_DB=work/btc5m_us.sqlite python3 summary.py 12                         # one section per coin + COMBINED
BTC5M_DB=work/btc5m_us.sqlite python3 summary.py 12 --coin ETH              # one coin (BTC | ETH | SOL | ALL = combined only)
BTC5M_DB=work/btc5m_us.sqlite python3 summary.py 12 --since '2026-12-13 12:00'   # report period (America/Chicago) next to all-time
```

## summary.py
`python3 summary.py [n_recent] [db] [--coin BTC|ETH|SOL|ALL|EACH] [--since 'YYYY-MM-DD HH:MM'] [--dips]`
Per coin (and COMBINED): $100 balance (+ change in the period), lowest/highest balance (all-time), trades, W/L, win rate, staked, net P&L after app fees,
ROI, average entry, breakeven win rate with fees, no-trade markets, markets observed / missed of N windows (observed = polled in the entry window;
missed = no data for that window, e.g. tracker restart), alt-fee table, by side, by entry-price bucket, post-entry dip counts (--dips lists each trade),
and the stop-loss replay. `--since` is in America/Chicago time and filters the period column, buckets, dips and stop-loss replay; balance/lowest balance stay all-time.

### Stop-loss replay
For stop levels 0.30, 0.35 … 0.70 it replays every resolved trade that has post-entry polls (polls after entry_ts, our side's best bid: up_bid for Up, down_bid for Down).
Exit = the bid of the **first poll at or below the level** (the real gapped price, not the level) minus a sell fee 0.11 × shares × p × (1−p); trades never at or below the level keep their actual outcome.
Printed per level: net P&L, change vs no stop, trades stopped, winners cut (would have won), losers cut (would have lost), average exit price (all / winners).
It states how many trades had tracking (older BTC trades before Dec 13 7:09 AM CT have no post-entry polls). Polls with an empty bid are skipped. Small samples: treat as a guide only.
