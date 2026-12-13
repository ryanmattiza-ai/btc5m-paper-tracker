# btc5m-paper-tracker — PAPER trading only

Always-on paper tracker for **Polymarket US** BTC 5-minute Up/Down markets (slug `cpc-btc-updown-5m-YYYY-MM-DD-HHMMz`).
No real orders, no wallet, no keys, no secrets: it only makes read-only public GET requests
(gateway.polymarket.us, Polymarket Gamma/CLOB for comparison, Coinbase spot).

Strategy (config at the top of `tracker.py`): when fewer than 90 s remain, poll every 2 s; the first time either side's best ask
is 0.75–0.85, simulate a $1 buy at that ask (one trade per market; fee = 0.11 × contracts × p × (1−p)).
After entry it keeps polling until close and records our side's best-bid range (`post_min_bid`, `post_min_secs_left`, `post_max_bid`, `post_last_bid`).

## How it runs
- `.github/workflows/tracker.yml` runs `gh/run_job.sh` on GitHub Actions (public repo = free minutes).
- Each job runs ~5h40m, dispatches the next run ~2.5 min before its end, then exits cleanly a few seconds after a window closes
  (long before the next entry window). A concurrency group keeps exactly one tracker running; a schedule (:07/:27/:47) restarts the chain if it ever breaks.
- Data is committed every ~5 minutes and at job end: `data/btc5m_us.sql` (SQL text dump of the sqlite DB; tables `markets`, `polls`),
  `data/markets_us.csv`, `logs/tracker_latest.log`, `logs/runner_status.txt`.

## Read results
```
git clone https://github.com/ryanmattiza-ai/btc5m-paper-tracker && cd btc5m-paper-tracker
python3 gh/restore.py data/btc5m_us.sql work/btc5m_us.sqlite
BTC5M_DB=work/btc5m_us.sqlite python3 summary.py 12
```
