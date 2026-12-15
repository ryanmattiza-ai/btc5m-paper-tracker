# 5m Up/Down PAPER tracker — BTC + ETH + SOL on Polymarket US (multi-coin since Dec 13, 2026 ~1:15 PM CT; fallback added Dec 13, 2026 ~9 PM CT)
STRATEGY (per coin, one trade per market per coin, $1 per ticket, fee theta 0.11):
  (1) RULE A (unchanged, main): with <90 s left, buy the side whose best ask is 0.75-0.85 (closer to 0.80 if both).      -> markets.source = 'A'
  (2) FALLBACK (added Dec 13 ~9 PM CT, owner request): if Rule A has not traded this window, then once <60 s remain, buy the first side
      whose best ask is > 0.80 (strictly), NO upper cap (a 1.00 ask has no payoff and is skipped; 0.99 happens a lot), higher ask if both. -> source = 'F'
      Rule A has priority at any poll where its band holds, so in practice the fallback only fires at asks > 0.85 (the 0.80-0.85 bucket stays empty).
      Causal caveat: the fallback can fire at, say, 55 s on a 0.93 ask before Rule A would have triggered later in the window (price falling back
      into 0.75-0.85); that window becomes an F trade instead of an A trade (backtest: 8 of 206 windows, see reports/combined_backtest_20261213.txt).
Both kinds of trade go into the SAME $100 paper account per coin (balance = $100 + that coin's all-time net P&L); old history is all Rule A (source NULL -> A).
Config: FALLBACK_ON (default 1; env FALLBACK_ON=0 disables), FALLBACK_SECS=60, FALLBACK_MIN=0.80 (env overrides) at the top of tracker.py.
DB: markets.source TEXT ('A' | 'F'); added by tracker.py's migration, existing trades back-filled 'A'. Post-entry dip tracking and the stop-loss replay cover both.
DB has a `coin` column in markets and polls (old rows = BTC). One tracker process, one thread per coin.
Slugs: cpc-btc-updown-5m-… / cpceth-eth-updown-5m-… / cpcsol-sol-updown-5m-… (UTC window start). ETH/SOL have no polymarket.com (com_*) columns;
btc_open/btc_entry/btc_close hold each coin's own Coinbase USD spot.

Backtest of the combined rule on recorded polls: python3 backtest_ruleb.py [db]   (default remote/btc5m_us.sqlite; saved output in reports/combined_backtest_20261213.txt)

## REPORT COMMANDS (always run from /workspace/btc5m-paper)
    ./pull_remote.sh                                                     # fetch GitHub primary data -> remote/btc5m_us.sqlite (+ remote/combined.sqlite)
    python3 summary.py 12 remote/btc5m_us.sqlite                         # one section per coin (BTC, ETH, SOL) + COMBINED
    python3 summary.py 12 remote/btc5m_us.sqlite --coin ETH              # one coin (BTC | ETH | SOL); --coin ALL = combined only
    python3 summary.py 12 remote/btc5m_us.sqlite --since '2026-12-13 12:00'    # report period (America/Chicago) next to all-time, per coin
    python3 summary.py 12 remote/btc5m_us.sqlite --since '2026-12-13 12:00' --coin SOL --dips   # + per-trade post-entry bid table
    python3 summary.py 12 remote/btc5m_us.sqlite --since '2026-12-13 20:00' --dips      # standard report: per coin + COMBINED, since-period vs all-time, dips, stop-loss (all + fallback-only)
    cat remote/runner_status.txt                                         # last_sync should be < ~10 min old
summary.py prints per coin and combined: balance (+period change), lowest/highest balance (all-time), W/L, win rate, staked, net P&L, ROI, average entry,
breakeven win rate, trades/net by source (A vs fallback), by-source table, Rule A entry buckets, FALLBACK entry buckets (0.80-0.85/0.85-0.90/0.90-0.95/0.95-0.99, ask=0.99, cap<=0.95/0.90 what-ifs), thin-book fallback count, no-trade markets, markets observed / missed, by side, by entry-price bucket, post-entry dip counts, and the STOP-LOSS REPLAY:
for levels 0.30..0.70 (step 0.05) every resolved trade that has post-entry polls is replayed: exit at the bid of the first post-entry poll at or below the
level (real gapped bid, not the level) minus a sell fee 0.11*shares*p*(1-p); otherwise the actual outcome stands. Shows net P&L vs no stop, winners cut,
losers cut, average exit price, and how many trades had tracking. Respects --since. Polls with an empty bid are skipped. Run for ALL trades (A+fallback) and, when there are any, for fallback trades alone.

# (BTC-era notes below still apply) PRIMARY NOW RUNS ON GITHUB ACTIONS (since Dec 13, 2026 7:09 AM CT)
This box gets suspended for minutes to ~1 hour at a time, so the always-on primary tracker runs on GitHub Actions:
- Repo (public, no secrets): https://github.com/ryanmattiza-ai/btc5m-paper-tracker   Actions: .../actions
- Workflow .github/workflows/tracker.yml -> gh/run_job.sh: ~5h40m jobs that chain into the next run (clean handoff a few seconds
  after a window closes, well before the next entry window); concurrency group = one tracker at a time; schedule :07/:27/:47 restarts a broken chain.
- Data committed every ~5 min: data/btc5m_us.sql (SQL dump of the sqlite DB), data/markets_us.csv, logs/tracker_latest.log, logs/runner_status.txt (last_sync time).
- Seeded with this box's data as of Dec 13 ~7:08 AM CT, so all-time history continues there.

## Reports: always use the GitHub (primary) data
    cd /workspace/btc5m-paper && ./pull_remote.sh            # fetches repo into remote/, rebuilds remote/btc5m_us.sqlite + remote/combined.sqlite
    python3 summary.py 12 remote/btc5m_us.sqlite             # primary record (use this for reports; see REPORT COMMANDS above for --coin/--since)
    python3 summary.py 12 remote/combined.sqlite             # primary + markets only the box backup saw (dedup by slug, primary wins)
    cat remote/runner_status.txt                             # if last_sync is >15 min old, the GitHub tracker may be down
Check the remote is alive: last_sync in remote/runner_status.txt should be < ~10 min old. If it is stale, check the Actions page
(GitHub connector: actions_list list_workflow_runs on ryanmattiza-ai/btc5m-paper-tracker) and start one with actions_run_trigger run_workflow tracker.yml ref main.

## Post-entry bid tracking (added Dec 13)
After a paper entry the tracker keeps polling until close and stores our side's best bid path: post_min_bid, post_min_secs_left, post_min_ts,
post_max_bid, post_max_secs_left, post_last_bid, n_post_polls (all polls stay in the polls table). summary.py prints per-trade min bid and
counts of wins that dipped below 70c/60c/50c (stop-loss analysis). Entry logic is unchanged.

## Box copy = BACKUP only (still running; not the record of truth)
No real orders, no wallet, no keys; read-only public GETs only.

- Start (idempotent): ./start.sh     Stop: ./stop.sh     Status/results: python3 summary.py [n]
- Logs: logs/tracker.log   Data: data/btc5m_us.sqlite (tables markets, polls), data/markets_us.csv
- Config at top of tracker.py (stake, band 0.75-0.85, 90s window, poll 2s, FEE_THETA=0.11)
- Venue: gateway.polymarket.us  slug <prefix>-updown-5m-YYYY-MM-DD-HHMMz (UTC start; prefixes cpc-btc / cpceth-eth / cpcsol-sol). IMPORTANT: gateway responses are CDN-cached
  (max-age=30); tracker appends ?_=<ms> to bypass. Market page appears ~30-45s after window start.
- Polymarket.com (gamma/clob, slug btc-updown-5m-<unix_start>) logged as secondary columns (com_*).
- Archives: data/archive_* hold earlier runs (polymarket.com-only run; two invalid US runs: 'asks' vs 'offers' bug, stale cache).
- No cron on this box: after a box restart, rerun ./start.sh.


## Spot filter (added Dec 15 2026, owner-approved)
Before ANY entry (Rule A or fallback F) the coin's Coinbase USD spot must have moved >= SPOT_FILTER_BPS (2.0) basis points past the window-open spot toward the chosen side
(Up: spot above open; Down: spot below open). move_bps = (spot_now - spot_open) / spot_open * 10000, sign-flipped for Down. If it fails, no trade at that poll; later polls are still checked
(A while <90s, F under its own <60s condition). Missing spot data fails closed for that poll.
* Window open = spot sampled when the market row is created (normally 0-10 s after window start; stored in markets.btc_open / open_ts / open_src='spot'). If the row is created more than 20 s late
  (restart / late market page) the Coinbase 1-minute candle open for the window start is used instead (open_src='candle').
* Real trades store markets.move_bps, spot_filter_bps; markets.filter_blocks counts polls where the filter blocked a valid candidate; polls.spot holds spot at each poll.
* Table shadow_trades = the trade the OLD rules would have taken (first trigger, ignoring the filter) with outcome and P&L computed identically; passed=0 means the filter blocked it.
  summary.py prints "Spot filter" rows (skipped count, would-have W/L and net, later-replaced trades, avg move_bps).
* Test: python3 test_spot_filter.py
* DISABLE: edit tracker.py: SPOT_FILTER_BPS = 0.0 (or env SPOT_FILTER_BPS=0 / SPOT_FILTER_ON=0). Shadow logging continues while disabled.  (superseded: see the BTC-only section below)



## Spot filter is BTC ONLY (changed Dec 15 2026, Ryan, 8:47 AM CT)
The threshold is per coin: SPOT_FILTER_BPS_BY_COIN = {"BTC": 2.0, "ETH": 0.0, "SOL": 0.0} in tracker.py. 0.0 means no filter (plain Rule A + fallback F).
ETH and SOL were filtered from 06:08 AM CT until this change; before 06:08 AM and after it they are unfiltered. BTC stays filtered at 2.0 bps.
Shadow logging and move_bps continue for all coins (ETH/SOL shadow rows simply always pass). markets.spot_filter_bps now records the applied threshold on every polled market
(trade or not; before this change only trades recorded it), so reports can tell filtered from unfiltered periods. summary.py prints the applied threshold timeline per coin.
DISABLE BTC: set "BTC": 0.0 in SPOT_FILTER_BPS_BY_COIN (or env SPOT_FILTER_ON=0 for all coins) and restart the tracker. To put the filter back on ETH/SOL set their value to 2.0.

