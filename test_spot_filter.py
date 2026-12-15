#!/usr/bin/env python3
"""Unit tests for the spot filter (python3 test_spot_filter.py). Covers the BTC-only rule (Dec 15 2026 8:47 AM CT)."""
import os, sys, time, tempfile, sqlite3
os.environ["SPOT_FILTER_BPS"] = "2.0"
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import tracker as T
ok = True
def chk(name, got, want):
    global ok
    good = got == want; ok &= good; print(("PASS " if good else "FAIL ") + name, got)
O = 100000.0
chk("Up, +3bps passes", T.spot_filter("Up", O * 1.0003, O)[0], True)
chk("Up, +1.99bps fails", T.spot_filter("Up", O * 1.000199, O)[0], False)
chk("Up, exactly +2.0bps passes", T.spot_filter("Up", O * 1.0002, O)[0], True)
chk("Up, below open fails", T.spot_filter("Up", O * 0.9995, O)[0], False)
chk("Down, -3bps (spot below open) passes", T.spot_filter("Down", O * 0.9997, O)[0], True)
chk("Down, spot above open fails", T.spot_filter("Down", O * 1.0005, O)[0], False)
chk("Down, -1bps fails", T.spot_filter("Down", O * 0.9999, O)[0], False)
chk("move_bps Up +5", round(T.move_bps("Up", O * 1.0005, O), 6), 5.0)
chk("move_bps Down sign flipped (-5 spot move => +5)", round(T.move_bps("Down", O * 0.9995, O), 6), 5.0)
chk("missing spot fails closed", T.spot_filter("Up", None, O)[0], False)
chk("missing open fails closed", T.spot_filter("Down", O, None)[0], False)
chk("threshold 0 (disabled) passes everything", T.spot_filter("Up", O * 0.99, O, thr=0)[0], True)
# per-coin thresholds
chk("BTC threshold is 2.0", T.filter_bps("BTC"), 2.0)
chk("ETH threshold is 0.0 (filter off)", T.filter_bps("ETH"), 0.0)
chk("SOL threshold is 0.0 (filter off)", T.filter_bps("SOL"), 0.0)
chk("BTC filter active", T.spot_filter_active("BTC"), True)
chk("ETH filter inactive", T.spot_filter_active("ETH"), False)
chk("BTC: flat spot fails", T.spot_filter("Up", O, O, thr=T.filter_bps("BTC"))[0], False)
chk("ETH: flat spot passes (filter off)", T.spot_filter("Up", O, O, thr=T.filter_bps("ETH"))[0], True)
chk("SOL: spot against side passes (filter off)", T.spot_filter("Down", O * 1.001, O, thr=T.filter_bps("SOL"))[0], True)
chk("ETH: missing spot passes (filter off)", T.spot_filter("Up", None, O, thr=T.filter_bps("ETH"))[0], True)

# integration: mocked book, ETH enters with a flat spot; BTC does not
d = tempfile.mkdtemp(); os.environ["BTC5M_DB"] = d + "/t.sqlite"; os.environ["BTC5M_CSV"] = d + "/t.csv"
T.DB = d + "/t.sqlite"; T.CSV_OUT = d + "/t.csv"
c = T.db()
state = {"spot": 100000.0}
def book(slug):
    ua = [(0.80, 50.0)]; ub = [(0.78, 50.0)]
    da = sorted((round(1 - p, 4), q) for p, q in ub); db_ = sorted(((round(1 - p, 4), q) for p, q in ua), reverse=True)
    return ua, ub, da, db_, "MARKET_STATE_OPEN"
T.us_book = book; T.spot_px = lambda coin: state["spot"]
def run(slug, coin):
    start = int(time.time()) - 250
    c.execute("INSERT INTO markets(slug,start_ts,end_ts,status,btc_open,coin,open_ts,open_src) VALUES(?,?,?,?,?,?,?,?)", (slug, start, start + 300, "watching", 100000.0, coin, time.time(), "spot")); c.commit()
    T.poll_and_maybe_enter(c, c.execute("SELECT * FROM markets WHERE slug=?", (slug,)).fetchone())
    return c.execute("SELECT status, side, spot_filter_bps, move_bps, filter_blocks FROM markets WHERE slug=?", (slug,)).fetchone()
r = run("btc1", "BTC"); chk("BTC flat spot: no trade, threshold recorded 2.0", (r["status"], r["spot_filter_bps"], r["filter_blocks"]), ("watching", 2.0, 1))
r = run("eth1", "ETH"); chk("ETH flat spot: trades (filter off), threshold recorded 0.0", (r["status"], r["side"], r["spot_filter_bps"]), ("trade", "Up", 0.0))
chk("ETH trade still records move_bps", round(r["move_bps"], 6), 0.0)
r = run("sol1", "SOL"); chk("SOL flat spot: trades (filter off), threshold recorded 0.0", (r["status"], r["spot_filter_bps"]), ("trade", 0.0))
print("shadow thresholds:", [tuple(x) for x in c.execute("SELECT coin, threshold, passed FROM shadow_trades ORDER BY coin")])
sys.exit(0 if ok else 1)

