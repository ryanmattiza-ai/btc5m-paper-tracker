#!/usr/bin/env python3
"""Backtest of the combined strategy: Rule A (<90s, ask 0.75-0.85) + FALLBACK (if A hasn't triggered: <60s, first side with ask > 0.80, no cap). PAPER only.
usage: backtest_ruleb.py [db]   (default remote/btc5m_us.sqlite)"""
import sqlite3, sys, os, datetime
DB = sys.argv[1] if len(sys.argv) > 1 else os.path.join(os.path.dirname(os.path.abspath(__file__)), "remote", "btc5m_us.sqlite")
TH = 0.11; STAKE = 1.0
c = sqlite3.connect(DB); c.row_factory = sqlite3.Row
mk = {r["slug"]: dict(r) for r in c.execute("SELECT * FROM markets")}
polls = {}
for r in c.execute("SELECT slug, ts, secs_left, up_ask, up_ask_size, down_ask, down_ask_size FROM polls ORDER BY slug, ts"):
    polls.setdefault(r["slug"], []).append(r)
def pnl(ask, won):
    sh = STAKE / ask; fee = TH * sh * ask * (1 - ask); return (sh if won else 0.0) - STAKE - fee
def sides(p): return [(p["up_ask"], "Up", p["up_ask_size"]), (p["down_ask"], "Down", p["down_ask_size"])]
rows = {"BTC": [], "ETH": [], "SOL": []}
for slug, m in mk.items():
    co = m.get("coin") or "BTC"
    if m["outcome"] not in ("Up", "Down") or m["status"] not in ("trade", "no_trade"): continue
    ps = [p for p in polls.get(slug, []) if p["secs_left"] is not None and 0 < p["secs_left"] < 90]
    if not any(p["secs_left"] < 60 for p in ps): continue
    # causal combined simulation from polls
    sim = None
    for p in ps:
        ca = [(abs(a - 0.80), a, s, z) for a, s, z in sides(p) if a is not None and 0.75 - 1e-9 <= a <= 0.85 + 1e-9]
        if ca: _, a, s, z = min(ca); sim = ("A", a, s, z, p["secs_left"]); break
        if p["secs_left"] < 60:
            cf = [(a, s, z) for a, s, z in sides(p) if a is not None and a > 0.80 + 1e-9]
            if cf: a, s, z = max(cf); sim = ("F", a, s, z, p["secs_left"]); break
    rec_a = m["status"] == "trade" and m["won"] is not None
    # literal reading: windows where recorded Rule A did not trade -> first poll <60s with ask > 0.80
    lit = None
    if not rec_a:
        for p in ps:
            if p["secs_left"] < 60:
                cf = [(a, s, z) for a, s, z in sides(p) if a is not None and a > 0.80 + 1e-9]
                if cf: a, s, z = max(cf); lit = (a, s, z, p["secs_left"]); break
    rows[co].append(dict(coin=co, start=m["start_ts"], m=m, rec_a=rec_a, sim=sim, lit=lit))
rows["ALL"] = [r for co in ("BTC", "ETH", "SOL") for r in rows[co]]
def agg(items):   # items: (ask, won, thin)
    if not items: return None
    n = len(items); w = sum(1 for a, wn, t in items if wn); net = sum(pnl(a, wn) for a, wn, t in items)
    avg = sum(a for a, _, _ in items) / n; be = avg + sum(TH * a * (1 - a) for a, _, _ in items) / n
    return dict(n=n, w=w, l=n - w, net=net, avg=avg, be=be, roi=net / n, thin=sum(1 for _, _, t in items if t))
hdr = "%-22s %6s %5s %5s %8s %9s %8s %9s %8s" % ("", "trades", "wins", "loss", "win%", "netP&L", "avgEntry", "breakeven", "ROI")
def line(lab, a):
    if not a: return "%-22s %6d" % (lab, 0)
    return "%-22s %6d %5d %5d %7.1f%% %+9.2f %8.3f %8.1f%% %7.1f%%" % (lab, a["n"], a["w"], a["l"], 100 * a["w"] / a["n"], a["net"], a["avg"], 100 * a["be"], 100 * a["roi"])
def items_lit(rs): return [(r["lit"][0], r["lit"][1] == r["m"]["outcome"], (r["lit"][2] or 0) * r["lit"][0] < STAKE) for r in rs if r["lit"]]
print("=== COMBINED STRATEGY backtest = Rule A (<90s, 0.75-0.85) + FALLBACK (A not triggered; <60s; first side ask > 0.80, no cap); $1, theta 0.11 | db=%s ===" % DB)
print("Part 1 = FALLBACK on windows where Rule A did not trade (recorded no_trade). Part 2 = causal poll-by-poll simulation of the whole combined rule.")
for co in ("BTC", "ETH", "SOL", "ALL"):
    R = rows[co]; n = len(R); A = [r for r in R if r["rec_a"]]; N = [r for r in R if not r["rec_a"]]
    Ai = [(r["m"]["entry_ask"], bool(r["m"]["won"]), r["m"]["fillable_at_best"] == 0) for r in A]
    Fi = items_lit(N)
    print("\n######## %s: windows covered %d | Rule A traded %d | A no-trade windows %d | fallback would trade %d (%.1f%% of the A no-trade windows, %.1f%% of all windows) ########" % (co, n, len(A), len(N), len(Fi), 100 * len(Fi) / len(N) if N else 0, 100 * len(Fi) / n if n else 0))
    print("PART 1 -- fallback on A-no-trade windows"); print(hdr)
    print(line("Rule A recorded (ref)", agg(Ai)))
    print(line("FALLBACK all", agg(Fi)))
    for lo, hi, lab in ((0.80, 0.85, "0.80-0.85"), (0.85, 0.90, "0.85-0.90"), (0.90, 0.95, "0.90-0.95"), (0.95, 1.001, "0.95-0.99")):
        print(line("  fallback " + lab, agg([i for i in Fi if lo - 1e-9 <= i[0] < hi - 1e-9]) if lab != "0.80-0.85" else agg([i for i in Fi if 0.80 < i[0] <= 0.85 + 1e-9])))
    print(line("  fallback ask=0.99", agg([i for i in Fi if abs(i[0] - 0.99) < 1e-9])))
    print(line("  fallback cap<=0.95", agg([i for i in Fi if i[0] <= 0.95 + 1e-9])))
    print(line("  fallback cap<=0.90", agg([i for i in Fi if i[0] <= 0.90 + 1e-9])))
    print("  fallback thin-book entries (size*ask<$1): %d of %d" % (sum(1 for i in Fi if i[2]), len(Fi)))
    print(line("COMBINED A+fallback", agg(Ai + Fi)))
    a_net = sum(i for i in [sum(pnl(a, w) for a, w, t in Ai)]); f_net = sum(pnl(a, w) for a, w, t in Fi)
    print("  combined net %+.2f = A %+.2f (recorded) + fallback %+.2f | trades %d -> %d (windows traded %.1f%% -> %.1f%%)" % (a_net + f_net, a_net, f_net, len(Ai), len(Ai) + len(Fi), 100 * len(Ai) / n if n else 0, 100 * (len(Ai) + len(Fi)) / n if n else 0))
    # Part 2
    S = [r for r in R if r["sim"]]; SA = [r for r in S if r["sim"][0] == "A"]; SF = [r for r in S if r["sim"][0] == "F"]
    W = lambda r, x: r["m"]["outcome"] == x[2]
    mk_i = lambda rs: [(r["sim"][1], W(r, r["sim"]), (r["sim"][3] or 0) * r["sim"][1] < STAKE) for r in rs]
    pre = [r for r in SF if r["rec_a"]]      # fallback would have fired before A's recorded trade -> pre-empts A
    print("PART 2 -- causal simulation from polls: A-first-then-fallback"); print(hdr)
    print(line("sim A part", agg(mk_i(SA)))); print(line("sim fallback part", agg(mk_i(SF)))); print(line("sim COMBINED", agg(mk_i(S))))
    print("  fallback fires in %d windows where recorded Rule A later traded (pre-empts A in the causal rule): fallback net there %+.2f vs recorded A net there %+.2f" % (len(pre), sum(pnl(r['sim'][1], W(r, r['sim'])) for r in pre), sum(r["m"]["pnl"] for r in pre)))
    if R: print("  period: %s -> %s CT" % (datetime.datetime.utcfromtimestamp(min(r["start"] for r in R) - 6*3600).strftime("%m-%d %H:%M"), datetime.datetime.utcfromtimestamp(max(r["start"] for r in R) - 6*3600).strftime("%m-%d %H:%M")))
