#!/usr/bin/env python3
"""Summary of PAPER-TRADING results on Polymarket US 5m Up/Down markets: BTC, ETH, SOL (read-only; no real orders).

usage: summary.py [n_recent] [db_path] [--coin BTC|ETH|SOL|ALL|EACH] [--since 'YYYY-MM-DD HH:MM'] [--dips]
  n_recent   how many recent markets to list per coin (default 8)
  db_path    sqlite file (or env BTC5M_DB); default data/btc5m_us.sqlite
  --coin     one coin, ALL = all coins combined only, EACH (default) = one section per coin that has data + a COMBINED section
  --since    report-period start, America/Chicago time. Adds a "since" column next to all-time and filters the dips / stop-loss replay
             (the account balance and lowest balance are always all-time: balance = $100 + that coin's all-time net P&L)
  --dips     also print the per-trade post-entry bid table
Each coin is its own $100 paper account, $1 per trade. Strategy = Rule A (<90s left, best ask 0.75-0.85) + FALLBACK (if A has not traded: <60s left,
first side with best ask > 0.80, no cap); both go into the same account.
SPOT FILTER (from Dec 15 2026): entries need move_bps >= 2.0 toward the chosen side. Table shadow_trades holds the trade the old rules would have taken;
rows "Spot filter ..." report how many it skipped and what they would have netted (same $1 / theta 0.11 math). Works on older DBs without the table. markets.source = 'A' | 'F' (NULL = A). Reports show combined totals, a by-source
breakdown, fallback trades by entry bucket (0.80-0.85 / 0.85-0.90 / 0.90-0.95 / 0.95-0.99, + the ask=0.99 count and <=0.95 / <=0.90 cap variants), dips and
the stop-loss replay for all trades and for fallback trades alone.
"""
import sqlite3, os, sys, time
from datetime import datetime
from zoneinfo import ZoneInfo
CT = ZoneInfo("America/Chicago")
THETA = 0.11            # sell-fee coefficient for the stop-loss replay (same app Tier 1 fee as entries)
START_BAL = 100.0
COINS = ["BTC", "ETH", "SOL"]

# ---- args ----
a = sys.argv[1:]; pos = []; coin_arg = "EACH"; since_s = None; show_dips = False; i = 0
while i < len(a):
    if a[i] == "--coin": coin_arg = a[i + 1].upper(); i += 2
    elif a[i] == "--since": since_s = a[i + 1]; i += 2
    elif a[i] == "--dips": show_dips = True; i += 1
    else: pos.append(a[i]); i += 1
n_recent = int(pos[0]) if pos else 8
DB = os.environ.get("BTC5M_DB") or (pos[1] if len(pos) > 1 else os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "btc5m_us.sqlite"))
since_ts = None
if since_s:
    fmt = "%Y-%m-%d %H:%M" if len(since_s) <= 16 else "%Y-%m-%d %H:%M:%S"
    since_ts = datetime.strptime(since_s, fmt).replace(tzinfo=CT).timestamp()

c = sqlite3.connect(DB); c.row_factory = sqlite3.Row
q = lambda s, *x: c.execute(s, x).fetchall()
mcols = {r[1] for r in c.execute("PRAGMA table_info(markets)")}
has_coin = "coin" in mcols
def pct(x): return "n/a" if x is None else "%.1f%%" % (100 * x)
def money(x): return ("-$%.2f" if x < -0.005 else "+$%.2f") % abs(x)
fct = lambda t: datetime.fromtimestamp(t, CT).strftime("%Y-%m-%d %H:%M CT")
f2 = lambda x: "-" if x is None else "%.2f" % x

allrows = [dict(r) for r in q("SELECT * FROM markets ORDER BY start_ts")]
for r in allrows:
    r["coin"] = (r.get("coin") or "BTC") if has_coin else "BTC"
    r["source"] = (r.get("source") or "A") if r["status"] == "trade" else None
now_ts = time.time()
try:
    shadow_all = [dict(r) for r in q("SELECT * FROM shadow_trades ORDER BY start_ts")]
except sqlite3.OperationalError:
    shadow_all = []
mk_by_slug = {r["slug"]: r for r in allrows}

def stats(rows_):
    """rows_ = markets (dicts) for the period -> dict of table numbers"""
    tr = [t for t in rows_ if t["status"] == "trade"]
    res = [t for t in tr if t["won"] is not None]
    w = sum(1 for t in res if t["won"]); st = sum(t["stake"] for t in res); net = sum(t["pnl"] for t in res)
    gross = sum(t["pnl_gross"] for t in res); fees = sum(t["fee"] for t in res)
    avg = sum(t["entry_ask"] for t in res) / len(res) if res else None
    afee = sum(t["fee"] / t["shares"] for t in res) / len(res) if res else None
    return dict(tr=tr, res=res, pend=len(tr) - len(res), w=w, l=len(res) - w, st=st, net=net, gross=gross, fees=fees, avg=avg,
                be=(avg + afee) if res else None, roi=(net / st if st else None), notrade=sum(1 for t in rows_ if t["status"] == "no_trade"),
                incomplete=sum(1 for t in rows_ if t["status"] == "incomplete"), watching=sum(1 for t in rows_ if t["status"] == "watching"))

def coverage(rows_, t0, floor=None):
    """observed (status trade/no_trade = polled in the entry window) vs missed, over every 5-min window from t0 to the last completed one"""
    last_done = int((now_ts - 300) // 300 * 300)       # start of the last window that has fully closed
    if not rows_ and t0 is None: return (0, 0, 0)
    first = int(-(-t0 // 300) * 300) if t0 is not None else rows_[0]["start_ts"]
    if since_ts is None or t0 is None: first = min(r["start_ts"] for r in rows_) if rows_ else first
    if floor is not None: first = max(first, int(floor))      # a coin has no windows before its first recorded market
    exp = max(0, (last_done - first) // 300 + 1) if last_done >= first else 0
    obs = sum(1 for r in rows_ if r["status"] in ("trade", "no_trade") and first <= r["start_ts"] <= last_done)
    return (obs, max(0, exp - obs), exp)

def balance_path(rows_):
    """chronological resolved-trade P&L -> (current balance, lowest balance, highest)"""
    bal = lo = hi = START_BAL
    for t in sorted((t for t in rows_ if t["status"] == "trade" and t["won"] is not None), key=lambda t: t["start_ts"]):
        bal += t["pnl"]; lo = min(lo, bal); hi = max(hi, bal)
    return bal, lo, hi

def get_polls(slug_list):
    out = {}
    for k in range(0, len(slug_list), 200):
        part = slug_list[k:k + 200]
        for r in c.execute("SELECT slug, ts, secs_left, up_bid, down_bid FROM polls WHERE slug IN (%s) ORDER BY slug, ts" % ",".join("?" * len(part)), part):
            out.setdefault(r["slug"], []).append((r["ts"], r["secs_left"], r["up_bid"], r["down_bid"]))
    return out

def stoploss_replay(res, title):
    """Replay every resolved trade that has post-entry polls: exit at the bid of the first post-entry poll at or below the level
    (the real, gapped bid -- not the level) minus a sell fee THETA*shares*p*(1-p). Otherwise keep the actual outcome."""
    pl = get_polls([t["slug"] for t in res])
    tracked = []
    for t in res:
        path = []
        for ts, sl, ub, db_ in pl.get(t["slug"], []):
            if ts <= t["entry_ts"] + 1e-6: continue
            b = ub if t["side"] == "Up" else db_
            if b is not None: path.append(b)
        if path: tracked.append((t, path))
    print("\n-- Stop-loss replay (%s) --" % title)
    print("Trades with post-entry polls: %d of %d resolved. Exit = bid of the first poll <= level (gapped price) less sell fee (theta %.2f); else actual outcome." % (len(tracked), len(res), THETA))
    if not tracked: print("   (no tracked trades yet)"); return
    base = sum(t["pnl"] for t, _ in tracked)
    print("No stop on these %d trades: net %s (%d wins / %d losses)" % (len(tracked), money(base), sum(1 for t, _ in tracked if t["won"]), sum(1 for t, _ in tracked if not t["won"])))
    print("%-6s %9s %9s %8s %11s %11s %10s %9s" % ("stop", "net P&L", "vs no stop", "stopped", "winners cut", "losers cut", "avg exit", "avg exit"))
    print("%-6s %9s %9s %8s %11s %11s %10s %9s" % ("level", "", "", "trades", "(would win)", "(would lose)", "(all)", "(winners)"))
    for k in range(0, 9):
        lv = round(0.30 + 0.05 * k, 2); net = 0.0; ex = []; exw = []; wc = lc = 0
        for t, path in tracked:
            hit = next((b for b in path if b <= lv + 1e-9), None)
            if hit is None: net += t["pnl"]; continue
            sh = t["shares"]; net += hit * sh - t["stake"] - t["fee"] - THETA * sh * hit * (1 - hit)
            ex.append(hit)
            if t["won"]: wc += 1; exw.append(hit)
            else: lc += 1
        print("%-6.2f %9s %9s %8d %11d %11d %10s %9s" % (lv, money(net), "%+.2f" % (net - base), len(ex), wc, lc,
              "-" if not ex else "%.3f" % (sum(ex) / len(ex)), "-" if not exw else "%.3f" % (sum(exw) / len(exw))))

def srcline(s, src):
    r = [t for t in s["res"] if t["source"] == src]; pend = sum(1 for t in s["tr"] if t["won"] is None and t["source"] == src)
    return "%d / %s%s" % (len(r), money(sum(t["pnl"] for t in r)), " (+%d pend)" % pend if pend else "")

def section(label, coin_list, show_recent):
    rows_all = [r for r in allrows if r["coin"] in coin_list]
    if not rows_all and len(coin_list) == 1:
        print("\n=============== %s: no markets recorded yet ===============" % label); return
    rows_p = [r for r in rows_all if since_ts is None or r["start_ts"] >= since_ts]
    A = stats(rows_all); P = stats(rows_p) if since_ts is not None else None
    t0 = min((r["start_ts"] for r in rows_all), default=None)
    # coverage: all-time from first recorded market of the coin; period from --since
    sumcov = lambda lst: tuple(sum(x[k] for x in lst) for k in range(3))
    covA = sumcov([coverage([r for r in rows_all if r["coin"] == co], None) for co in coin_list])
    covP = sumcov([coverage([r for r in rows_p if r["coin"] == co], since_ts, min((r["start_ts"] for r in rows_all if r["coin"] == co), default=None)) for co in coin_list]) if since_ts is not None else None
    nacc = len(coin_list)
    bal = lo = hi = 0.0
    for co in coin_list:
        b, l_, h_ = balance_path([r for r in rows_all if r["coin"] == co]); bal += b; lo += l_; hi += h_
    if nacc > 1:    # combined lowest = sum of per-coin lows is a lower bound only; compute properly on merged timeline
        b = lo2 = START_BAL * nacc; hi2 = b
        for t in sorted((t for t in rows_all if t["status"] == "trade" and t["won"] is not None), key=lambda t: t["start_ts"]):
            b += t["pnl"]; lo2 = min(lo2, b); hi2 = max(hi2, b)
        lo, hi = lo2, hi2
    start = START_BAL * nacc
    print("\n=============== %s  (%s) ===============" % (label, "own $%d paper account" % START_BAL if nacc == 1 else "%d accounts, $%d total start" % (nacc, start)))
    if t0: print("Markets recorded: %d  (%s -> %s)" % (len(rows_all), fct(t0), fct(max(r["start_ts"] for r in rows_all))))
    cols = [("All-time", A, covA)] if P is None else [("Since " + since_s + " CT", P, covP), ("All-time", A, covA)]
    def cell(fn): return [fn(s, cv) for _, s, cv in cols]
    lines = [
        ("Account balance (all-time, start $%d)" % start, ["$%.2f" % bal] if P is None else ["$%.2f (%+.2f)" % (bal, P["net"]), "$%.2f" % bal]),
        ("Lowest / highest balance so far (all-time)", ["$%.2f / $%.2f" % (lo, hi)] * len(cols)),
        ("Trades (resolved)", cell(lambda s, cv: "%d" % len(s["res"]) + ("  (+%d pending)" % s["pend"] if s["pend"] else ""))),
        ("Wins / losses", cell(lambda s, cv: "%d / %d" % (s["w"], s["l"]))),
        ("Win rate", cell(lambda s, cv: pct(s["w"] / len(s["res"]) if s["res"] else None))),
        ("  of which Rule A (trades / net)", cell(lambda s, cv: srcline(s, "A"))),
        ("  of which Fallback (trades / net)", cell(lambda s, cv: srcline(s, "F"))),
        ("Total staked", cell(lambda s, cv: "$%.2f" % s["st"])),
        ("Net P&L after app fees", cell(lambda s, cv: money(s["net"]))),
        ("ROI", cell(lambda s, cv: pct(s["roi"]))),
        ("Average entry", cell(lambda s, cv: "n/a" if s["avg"] is None else "%.3f" % s["avg"])),
        ("Breakeven win rate with fees", cell(lambda s, cv: pct(s["be"]))),
        ("No-trade markets", cell(lambda s, cv: "%d" % s["notrade"])),
        ("Markets observed / missed (of windows)", cell(lambda s, cv: "%d / %d of %d" % cv)),
    ]
    # ---- spot filter rows (shadow_trades) ----
    sh_c = [x for x in shadow_all if x["coin"] in coin_list]
    sets = ([[x for x in sh_c if x["start_ts"] >= since_ts]] if P is not None else []) + [sh_c]
    def sk(x): return [y for y in x if not y["passed"]]
    def shline(fn): return [fn(x) for x in sets]
    def f_would(x):
        r_ = [y for y in sk(x) if y["pnl"] is not None]
        if not r_: return "0 / 0  $0.00"
        return "%d / %d  %s" % (sum(1 for y in r_ if y["won"]), sum(1 for y in r_ if not y["won"]), money(sum(y["pnl"] for y in r_)))
    def f_repl(x):
        rep_ = [mk_by_slug[y["slug"]] for y in sk(x) if y["slug"] in mk_by_slug and mk_by_slug[y["slug"]]["status"] == "trade"]
        rr = [m for m in rep_ if m["won"] is not None]
        return "%d / %s" % (len(rep_), money(sum(m["pnl"] for m in rr)))
    def f_move(x_):
        mv = [m["move_bps"] for m in x_ if m.get("move_bps") is not None]
        return "n/a" if not mv else "%.1f bps (n=%d)" % (sum(mv) / len(mv), len(mv))
    thrs = sorted({(y["threshold"] or 0) for y in sh_c})
    thr_s = "/".join("%.1f" % x for x in thrs if x > 0) or "0.0"
    # applied threshold per coin over time (markets.spot_filter_bps, recorded on every polled market since the BTC-only change; on trades only before it)
    def applied(co):
        rs = sorted((m for m in rows_all if m["coin"] == co and m.get("spot_filter_bps") is not None), key=lambda m: m["start_ts"])
        segs = []
        for m in rs:
            v = m["spot_filter_bps"]
            if not segs or segs[-1][0] != v: segs.append([v, m["start_ts"], m["start_ts"]])
            else: segs[-1][2] = m["start_ts"]
        return segs
    notes = []
    for co in coin_list:
        segs = applied(co)
        if not segs: continue
        cur = segs[-1][0]
        txt = "; ".join("%s %s-%s" % (("%.1f bps" % v) if v > 0 else "OFF", datetime.fromtimestamp(a_, CT).strftime("%m-%d %H:%M"), datetime.fromtimestamp(b_, CT).strftime("%H:%M")) for v, a_, b_ in segs)
        notes.append("%s: filter now %s | applied threshold by window start (CT): %s" % (co, ("ON (>= %.1f bps)" % cur) if cur > 0 else "OFF (plain Rule A + fallback)", txt))
    if sh_c:
        lines += [
            ("Spot filter%s: old-rule trades checked" % ((" (>= %s bps)" % thr_s) if thr_s != "0.0" else " (OFF, threshold 0)"), shline(lambda x: "%d" % len(x))),
            ("  skipped by filter (blocked at first trigger)", shline(lambda x: "%d%s" % (len(sk(x)), "  (+%d pend)" % sum(1 for y in sk(x) if y["pnl"] is None) if any(y["pnl"] is None for y in sk(x)) else ""))),
            ("  skipped: would-have W / L  net", shline(f_would)),
            ("  skipped mkts later traded (n / real net)", shline(f_repl)),
            ("  real trades avg move_bps at entry", [f_move([m for m in rows_p if m["status"] == "trade"])] * (1 if P is not None else 0) + [f_move([m for m in rows_all if m["status"] == "trade"])]),
        ]
    else:
        lines.append(("Spot filter (shadow log)", ["none yet"] * len(cols)))
    w0 = max(len(l_[0]) for l_ in lines)
    print("%-*s | %s" % (w0, "", " | ".join("%-24s" % h for h, _, _ in cols)))
    for name, vals in lines: print("%-*s | %s" % (w0, name, " | ".join("%-24s" % v for v in vals)))
    for n_ in notes: print("  " + n_)
    if len(coin_list) > 1 or any(co in ("ETH", "SOL") for co in coin_list):
        print("  (Rule since Dec 15 2026 8:47 AM CT: spot filter applies to BTC ONLY. ETH/SOL were filtered only from 06:08 AM CT to the BTC-only change; before 06:08 and after the change they use plain Rule A + fallback F.)")
    if sh_c: print("(Spot filter active since %s; before that there was no filter. Skipped = the trade the old rules would have taken was blocked at that poll; 'later traded' = filter passed at a later poll, so the real trade replaced it.)" % fct(min(y["ts"] for y in sh_c)))
    S = P if P is not None else A
    print("(Gross P&L %s, fees $%.4f, incomplete markets %d, still watching %d%s)" % (money(S["gross"]), S["fees"], S["incomplete"], S["watching"], "; period shown above" if P is not None else ""))
    res = S["res"]
    if res:
        print("Net P&L under alternative fee coefficients:")
        for name, th, mult in (("no fee", 0, 1), ("API theta 0.0695 (no rebate)", 0.0695, 1), ("API 0.0695 with 70% rebate", 0.0695, 0.3), ("app Tier 1 theta 0.11", 0.11, 1)):
            p = sum(t["pnl_gross"] - th * mult * t["shares"] * t["entry_ask"] * (1 - t["entry_ask"]) for t in res)
            print("      %-30s net %s  ROI %s" % (name, money(p), pct(p / S["st"])))
        print("Trades where size at best ask < $1: %d   avg spread at entry: %s" % (sum(1 for t in S["tr"] if t["fillable_at_best"] == 0),
              "%.3f" % (sum(t["spread"] or 0 for t in S["tr"]) / len(S["tr"]))))

    def table(title, groups):
        print("\n-- %s%s --" % (title, "" if P is None else " (since %s CT)" % since_s))
        print("%-11s %6s %5s %6s %8s %9s %9s %8s" % ("", "trades", "wins", "win%", "avgEntry", "staked", "netP&L", "netROI"))
        for lab, r in groups:
            if not r: print("%-11s %6d" % (lab, 0)); continue
            w = sum(t["won"] for t in r); st = sum(t["stake"] for t in r); p = sum(t["pnl"] for t in r)
            print("%-11s %6d %5d %6s %8.4f %9.2f %+9.4f %8s" % (lab, len(r), w, pct(w / len(r)), sum(t["entry_ask"] for t in r) / len(r), st, p, pct(p / st)))
    table("By side", [(s_, [t for t in res if t["side"] == s_]) for s_ in ("Up", "Down")])
    resA = [t for t in res if t["source"] == "A"]; resF = [t for t in res if t["source"] == "F"]
    table("By source (A = band rule, F = fallback, TOTAL = same account)", [("A", resA), ("F fallback", resF), ("TOTAL", res)])
    bk = [(0.75, 0.78), (0.78, 0.80), (0.80, 0.82), (0.82, 0.8501)]
    table("Rule A by entry-price bucket (best ask)", [("%.2f-%.2f" % (lo_, min(hi_, 0.85)), [t for t in resA if lo_ <= t["entry_ask"] + 1e-9 < hi_]) for lo_, hi_ in bk])
    fb = [("0.80-0.85", [t for t in resF if t["entry_ask"] <= 0.85 + 1e-9]), ("0.85-0.90", [t for t in resF if 0.85 + 1e-9 < t["entry_ask"] <= 0.90 + 1e-9]),
          ("0.90-0.95", [t for t in resF if 0.90 + 1e-9 < t["entry_ask"] <= 0.95 + 1e-9]), ("0.95-0.99", [t for t in resF if t["entry_ask"] > 0.95 + 1e-9]),
          ("  ask=0.99", [t for t in resF if t["entry_ask"] >= 0.99 - 1e-9]), ("  cap<=0.95", [t for t in resF if t["entry_ask"] <= 0.95 + 1e-9]),
          ("  cap<=0.90", [t for t in resF if t["entry_ask"] <= 0.90 + 1e-9])]
    table("FALLBACK by entry-price bucket (0.80-0.85 stays empty: asks <=0.85 trigger Rule A first; the last 3 rows are what-if subsets, not extra trades)", fb)
    print("Fallback trades with size at best ask < $1: %d of %d" % (sum(1 for t in S["tr"] if t["source"] == "F" and t["fillable_at_best"] == 0), sum(1 for t in S["tr"] if t["source"] == "F")))
    if len(coin_list) > 1:
        table("By coin", [(co, [t for t in res if t["coin"] == co]) for co in coin_list])

    # post-entry dips
    if "post_min_bid" in mcols:
        tracked = [t for t in res if t["post_min_bid"] is not None and (t["n_post_polls"] or 0) > 0]
        print("\n-- Post-entry dips (our side's best bid after entry; tracked on %d of %d resolved trades%s) --" % (len(tracked), len(res), "" if P is None else ", period only"))
        tw = [t for t in tracked if t["won"]]; tl = [t for t in tracked if not t["won"]]
        for th in (0.70, 0.60, 0.50):
            print("Wins that dipped below %.0fc before recovering: %d of %d   | losses that were below %.0fc at some point: %d of %d" % (
                th * 100, sum(1 for t in tw if t["post_min_bid"] < th - 1e-9), len(tw), th * 100, sum(1 for t in tl if t["post_min_bid"] < th - 1e-9), len(tl)))
        if show_dips:
            print("%-16s %-4s %-3s %-5s %5s %7s %7s %7s %7s %6s" % ("market (CT)", "coin", "src", "side", "entry", "minBid", "@secsL", "maxBid", "lastBid", "result"))
            for t in sorted(S["tr"], key=lambda t: t["start_ts"]):
                if t["post_min_bid"] is None: continue
                print("%-16s %-4s %-3s %-5s %5.2f %7s %7s %7s %7s %6s" % (datetime.fromtimestamp(t["start_ts"], CT).strftime("%m-%d %H:%M"), t["coin"], t["source"], t["side"], t["entry_ask"],
                      f2(t["post_min_bid"]), "-" if t["post_min_secs_left"] is None else "%.0f" % t["post_min_secs_left"], f2(t["post_max_bid"]), f2(t["post_last_bid"]),
                      "WON" if t["won"] else ("LOST" if t["won"] is not None else "pend")))
    per = " since %s CT" % since_s if P is not None else " all-time"
    stoploss_replay(res, label + per + ", all trades (A + fallback)")
    if resF: stoploss_replay(resF, label + per + ", fallback trades only")
    if show_recent and len(coin_list) == 1:
        print("\n-- Last %d %s markets (CT) --" % (n_recent, coin_list[0]))
        for r in rows_all[-n_recent:]:
            tm = datetime.fromtimestamp(r["start_ts"], CT).strftime("%H:%M")
            if r["status"] == "trade":
                print("%s trade     %-5s ask=%.2f bid=%s size@ask=%.0f left=%.0fs fee=%.4f outcome=%s net=%s" % (tm, r["side"], r["entry_ask"], r["entry_bid"], r["size_at_ask"], r["secs_left_entry"], r["fee"], r["outcome"], "%+.3f" % r["pnl"] if r["pnl"] is not None else "pending"))
            else:
                print("%s %-9s last US up ask=%s down ask=%s outcome=%s" % (tm, r["status"], r["last_up_ask"], r["last_down_ask"], r["outcome"]))

print("=== 5m Up/Down PAPER TRADING on Polymarket US (no real orders) | db=%s | now %s%s ===" % (DB, datetime.now(CT).strftime("%Y-%m-%d %H:%M CT"), "" if not since_s else " | period since " + since_s + " CT"))
have = [co for co in COINS if any(r["coin"] == co for r in allrows)]
if coin_arg in COINS: section(coin_arg, [coin_arg], True)
elif coin_arg == "ALL": section("COMBINED (BTC+ETH+SOL)", have or ["BTC"], False)
else:
    for co in COINS: section(co, [co], True)
    if len(have) > 1: section("COMBINED (%s)" % "+".join(have), have, False)
