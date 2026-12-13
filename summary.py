#!/usr/bin/env python3
"""Summary of PAPER-TRADING results on Polymarket US BTC 5m Up/Down (read-only).  usage: summary.py [n_recent] [db_path]  (or env BTC5M_DB)"""
import sqlite3, os, sys
from datetime import datetime
DB = os.environ.get("BTC5M_DB") or (sys.argv[2] if len(sys.argv) > 2 else os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "btc5m_us.sqlite"))
c = sqlite3.connect(DB); c.row_factory = sqlite3.Row
q = lambda s, *a: c.execute(s, a).fetchall()
def pct(x): return "n/a" if x is None else "%.1f%%" % (100 * x)

trades = q("SELECT * FROM markets WHERE status='trade'")
res = [t for t in trades if t["won"] is not None]
pend = len(trades) - len(res)
wins = sum(1 for t in res if t["won"]); losses = len(res) - wins
staked = sum(t["stake"] for t in res); gross = sum(t["pnl_gross"] for t in res)
fees = sum(t["fee"] for t in res); net = sum(t["pnl"] for t in res)
avg_entry = sum(t["entry_ask"] for t in res) / len(res) if res else None
avg_fee_ps = sum(t["fee"] / t["shares"] for t in res) / len(res) if res else None
cnt = lambda st: q("SELECT COUNT(*) n FROM markets WHERE status=?", st)[0]["n"]
total = q("SELECT COUNT(*) n FROM markets")[0]["n"]
first = q("SELECT MIN(start_ts) a, MAX(start_ts) b FROM markets")[0]
print("=== BTC 5m Up/Down PAPER TRADING on Polymarket US (no real orders) ===")
if first["a"]:
    f = lambda t: datetime.fromtimestamp(t).strftime("%Y-%m-%d %H:%M %Z")
    print("Markets watched: %d  (%s -> %s local)" % (total, f(first["a"]), f(first["b"])))
print("Trades: %d   resolved: %d   pending resolution: %d" % (len(trades), len(res), pend))
print("Wins: %d   Losses: %d   Win rate: %s" % (wins, losses, pct(wins / len(res) if res else None)))
print("Avg entry price (ask): %s" % ("n/a" if avg_entry is None else "%.4f" % avg_entry))
print("BREAKEVEN win rate: %s (= avg entry, no fees)   |   %s incl. avg taker fee of %s/share" % (
    pct(avg_entry), pct(avg_entry + avg_fee_ps) if res else "n/a", "n/a" if avg_fee_ps is None else "$%.4f" % avg_fee_ps))
print("Total staked: $%.2f   Gross P&L: $%+.4f   Fees: $%.4f   NET P&L: $%+.4f   ROI (net/staked): %s" % (staked, gross, fees, net, pct(net / staked if staked else None)))
print("   (ROI gross of fees: %s;  fee theta used per trade, default 0.11 = Polymarket US app Tier 1)" % pct(gross / staked if staked else None))
if res:
    print("   Net P&L under alternative fee coefficients:")
    for name, th, mult in (("no fee", 0, 1), ("API theta 0.0695 (no rebate)", 0.0695, 1), ("API 0.0695 with 70% rebate", 0.0695, 0.3), ("app Tier 1 theta 0.11", 0.11, 1)):
        p = sum(t["pnl_gross"] - th * mult * t["shares"] * t["entry_ask"] * (1 - t["entry_ask"]) for t in res)
        print("      %-30s net $%+.4f  ROI %s" % (name, p, pct(p / staked)))
print("No-trade markets: %d   incomplete (not fully observed): %d   currently watching: %d" % (cnt("no_trade"), cnt("incomplete"), cnt("watching")))
if trades:
    print("Trades where size at best ask < $1 (would need to walk the book): %d   avg spread at entry: %s" % (
        sum(1 for t in trades if t["fillable_at_best"] == 0), "%.3f" % (sum(t["spread"] or 0 for t in trades) / len(trades))))
cm = [t for t in trades if t["com_entry_ask"] is not None]
if cm: print("Secondary venue (polymarket.com) same-side ask at entry: avg %.3f vs Polymarket US avg %.3f (n=%d)" % (
    sum(t["com_entry_ask"] for t in cm) / len(cm), sum(t["entry_ask"] for t in cm) / len(cm), len(cm)))
dis = q("SELECT COUNT(*) n FROM markets WHERE outcome IN ('Up','Down') AND com_outcome IN ('Up','Down') AND outcome<>com_outcome")[0]["n"]
print("US vs .com settlement disagreements: %d" % dis)

def table(title, groups):
    print("\n-- %s --" % title)
    print("%-11s %6s %5s %6s %8s %9s %9s %8s" % ("", "trades", "wins", "win%", "avgEntry", "staked", "netP&L", "netROI"))
    for label, r in groups:
        if not r: print("%-11s %6d" % (label, 0)); continue
        w = sum(t["won"] for t in r); st = sum(t["stake"] for t in r); p = sum(t["pnl"] for t in r)
        print("%-11s %6d %5d %6s %8.4f %9.2f %+9.4f %8s" % (label, len(r), w, pct(w / len(r)), sum(t["entry_ask"] for t in r) / len(r), st, p, pct(p / st)))
table("By side", [(s, [t for t in res if t["side"] == s]) for s in ("Up", "Down")])
bk = [(0.75, 0.78), (0.78, 0.80), (0.80, 0.82), (0.82, 0.8501)]
table("By entry-price bucket (best ask)", [("%.2f-%.2f" % (lo, min(hi, 0.85)), [t for t in res if lo <= t["entry_ask"] + 1e-9 < hi]) for lo, hi in bk])

n = int(sys.argv[1]) if len(sys.argv) > 1 else 8
print("\n-- Last %d markets (local time) --" % n)
for r in q("SELECT * FROM markets ORDER BY start_ts DESC LIMIT ?", n)[::-1]:
    t = datetime.fromtimestamp(r["start_ts"]).strftime("%H:%M")
    if r["status"] == "trade":
        print("%s trade     %-5s ask=%.2f bid=%s size@ask=%.0f left=%.0fs fee=%.4f outcome=%s net=%s" % (t, r["side"], r["entry_ask"], r["entry_bid"], r["size_at_ask"], r["secs_left_entry"], r["fee"], r["outcome"], "%+.3f" % r["pnl"] if r["pnl"] is not None else "pending"))
    else:
        print("%s %-9s last US up ask=%s down ask=%s outcome=%s" % (t, r["status"], r["last_up_ask"], r["last_down_ask"], r["outcome"]))

# ---- Post-entry bid path (how far our side's best bid moved after entry, until close) ----
cols = {r[1] for r in c.execute("PRAGMA table_info(markets)")}
if "post_min_bid" in cols:
    tracked = [t for t in res if t["post_min_bid"] is not None and (t["n_post_polls"] or 0) > 0]
    print("\n-- Post-entry dips (our side's best bid after entry; tracked on %d of %d resolved trades) --" % (len(tracked), len(res)))
    tw = [t for t in tracked if t["won"]]; tl = [t for t in tracked if not t["won"]]
    for th in (0.70, 0.60, 0.50):
        print("Wins that dipped below %.0fc before recovering: %d of %d   | losses that were below %.0fc at some point: %d of %d" % (
            th * 100, sum(1 for t in tw if t["post_min_bid"] < th - 1e-9), len(tw), th * 100, sum(1 for t in tl if t["post_min_bid"] < th - 1e-9), len(tl)))
    print("%-16s %-5s %5s %7s %7s %7s %7s %6s" % ("market (local)", "side", "entry", "minBid", "@secsL", "maxBid", "lastBid", "result"))
    for t in q("SELECT * FROM markets WHERE status='trade' AND post_min_bid IS NOT NULL ORDER BY start_ts"):
        f2 = lambda x: "-" if x is None else "%.2f" % x
        print("%-16s %-5s %5.2f %7s %7s %7s %7s %6s" % (datetime.fromtimestamp(t["start_ts"]).strftime("%m-%d %H:%M"), t["side"], t["entry_ask"],
              f2(t["post_min_bid"]), "-" if t["post_min_secs_left"] is None else "%.0f" % t["post_min_secs_left"], f2(t["post_max_bid"]), f2(t["post_last_bid"]),
              "WON" if t["won"] else ("LOST" if t["won"] is not None else "pend")))
