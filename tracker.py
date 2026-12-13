#!/usr/bin/env python3
"""PAPER-TRADING tracker for 'BTC Up or Down 5m' markets on **Polymarket US** (primary venue, CFTC-regulated)
with Polymarket.com prices logged alongside as a secondary reference.
NO real orders, NO wallet, NO keys: only public read-only GET requests.

Strategy: in the final ENTRY_WINDOW_SECS before close, poll every POLL_SECS; the first time either side's best ASK
(on Polymarket US) is within [BAND_LOW, BAND_HIGH] -> simulated buy of STAKE_USD at that ask. One trade per market.
Otherwise log 'no_trade' with last seen prices. After settlement record outcome, fee and P&L.

Polymarket US model: one market per window, slug cpc-btc-updown-5m-YYYY-MM-DD-HHMMz (UTC window start).
Long ("Yes") = Up, Short ("No") = Down. Book is for the long side:
  Up ask = best long ask; Up bid = best long bid; Down ask = 1 - best long bid; Down bid = 1 - best long ask.
Fee (docs.polymarket.us/fees): fee = THETA * contracts * p * (1-p), p = price paid for the side you receive.
"""
import json, os, sqlite3, time, csv, urllib.request, signal, traceback
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

# ---------------- CONFIG ----------------
STAKE_USD          = 1.00     # paper stake per trade (fee is charged on top)
ENTRY_WINDOW_SECS  = 90       # enter only when fewer than this many seconds remain
STOP_POLL_SECS_LEFT = 1       # stop polling this many secs before close
BAND_LOW, BAND_HIGH = 0.75, 0.85   # best-ask band that triggers entry
BAND_TARGET        = 0.80     # if both sides in band at same poll, take the one closer to this
POLL_SECS          = 2.0
RESOLVE_CHECK_SECS = 10
RESOLVE_GIVEUP_SECS = 6*3600
# Taker fee coefficient (Theta). Polymarket US: 0.11 = app/web Tier 1 (<$10k 30d taker vol; also the market's own
# feeCoefficient), 0.10/0.09 for higher tiers, 0.0695 = API flat (Tier 4) -- and API takers get a 70% rebate
# through 2026-12-31 (effective 0.02085). Set FEE_THETA to model your actual account.
FEE_THETA          = 0.11
WINDOW_SECS        = 300
US   = "https://gateway.polymarket.us"
GAMMA = "https://gamma-api.polymarket.com"   # secondary reference venue (polymarket.com)
CLOB  = "https://clob.polymarket.com"
BASE  = os.path.dirname(os.path.abspath(__file__))
DB    = os.environ.get("BTC5M_DB") or os.path.join(BASE, "data", "btc5m_us.sqlite")
CSV_OUT = os.environ.get("BTC5M_CSV") or os.path.join(BASE, "data", "markets_us.csv")
# Optional: if RUN_UNTIL (unix ts) is set, exit cleanly shortly after the first window close past that time
# (used by the GitHub Actions runner to hand off to the next job between entry windows). Unset/0 = run forever.
RUN_UNTIL          = float(os.environ.get("RUN_UNTIL") or 0)
# Post-entry tracking: after a paper entry keep polling the book until close and record our side's best bid range.
POST_COLS = [("post_min_bid", "REAL"), ("post_min_secs_left", "REAL"), ("post_min_ts", "REAL"),
             ("post_max_bid", "REAL"), ("post_max_secs_left", "REAL"),
             ("post_last_bid", "REAL"), ("post_last_secs_left", "REAL"), ("n_post_polls", "INTEGER")]
HTTP_TIMEOUT = 8
# ----------------------------------------

def now(): return time.time()
def iso(ts): return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ") if ts else None
def log(*a): print(datetime.now().strftime("%Y-%m-%d %H:%M:%S"), *a, flush=True)

def us_slug(start_ts): return "cpc-btc-updown-5m-" + datetime.fromtimestamp(start_ts, timezone.utc).strftime("%Y-%m-%d-%H%Mz")
def com_slug(start_ts): return "btc-updown-5m-%d" % start_ts

def http_json(url, retries=2):
    last = None
    for i in range(retries + 1):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "btc5m-paper/2.0", "Accept": "application/json"})
            with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT) as r:
                return json.loads(r.read().decode())
        except Exception as e:
            last = e
            if getattr(e, "code", None) in (400, 404): break   # not found: don't hammer
            time.sleep(0.3 * (i + 1))
    raise last

SCHEMA = """
CREATE TABLE IF NOT EXISTS polls (
  slug TEXT, ts REAL, secs_left REAL, up_bid REAL, up_ask REAL, up_ask_size REAL, down_bid REAL, down_ask REAL, down_ask_size REAL,
  com_up_bid REAL, com_up_ask REAL, com_down_bid REAL, com_down_ask REAL, us_state TEXT
);
CREATE INDEX IF NOT EXISTS polls_slug ON polls(slug);
CREATE TABLE IF NOT EXISTS markets (
  slug TEXT PRIMARY KEY,             -- Polymarket US market slug
  com_slug TEXT, start_ts INTEGER, end_ts INTEGER, question TEXT,
  com_up_token TEXT, com_down_token TEXT, fee_theta_market REAL,
  status TEXT,            -- watching | trade | no_trade | incomplete
  n_polls INTEGER DEFAULT 0, last_seen_ts REAL, last_secs_left REAL,
  last_up_bid REAL, last_up_ask REAL, last_down_bid REAL, last_down_ask REAL,   -- Polymarket US (primary)
  com_last_up_bid REAL, com_last_up_ask REAL, com_last_down_bid REAL, com_last_down_ask REAL,  -- polymarket.com (secondary)
  btc_open REAL, btc_close REAL,
  side TEXT, entry_ts REAL, secs_left_entry REAL, entry_ask REAL, entry_bid REAL, spread REAL,
  size_at_ask REAL, fillable_at_best INTEGER, vwap_fill REAL, other_side_ask REAL,
  com_entry_ask REAL, com_entry_bid REAL,        -- polymarket.com quote for the same side at entry
  stake REAL, shares REAL, btc_entry REAL, btc_vs_open_entry REAL,
  fee_theta REAL, fee REAL,
  outcome TEXT,           -- Up | Down | unresolved   (Polymarket US settlement)
  com_outcome TEXT,       -- polymarket.com resolution (for comparison)
  won INTEGER, payout REAL, pnl_gross REAL, pnl REAL,   -- pnl = payout - stake - fee
  resolved_ts REAL
);
"""

def db():
    os.makedirs(os.path.dirname(DB), exist_ok=True)
    c = sqlite3.connect(DB, timeout=30)
    c.row_factory = sqlite3.Row
    c.executescript(SCHEMA)
    have = {r[1] for r in c.execute("PRAGMA table_info(markets)")}
    for col, typ in POST_COLS:
        if col not in have: c.execute("ALTER TABLE markets ADD COLUMN %s %s" % (col, typ))
    c.commit()
    return c

def btc_spot():
    for url, f in (("https://api.coinbase.com/v2/prices/BTC-USD/spot", lambda j: float(j["data"]["amount"])),
                   ("https://api.exchange.coinbase.com/products/BTC-USD/ticker", lambda j: float(j["price"]))):
        try: return f(http_json(url, retries=0))
        except Exception: pass
    return None

# ---- Polymarket US ----
def us_market(slug):
    return http_json("%s/v1/market/slug/%s?_=%d" % (US, slug, time.time() * 1000), retries=1).get("market")

def us_book(slug):
    """Return (up_asks, up_bids, down_asks, down_bids, state) as price-sorted lists of (price, qty)."""
    # NOTE: gateway.polymarket.us sits behind Cloudflare with cache-control max-age=30 -> a plain GET can be up to 30s stale.
    # A unique query param (_=ms) makes each request a cache miss and returns the live book.
    d = http_json("%s/v1/markets/%s/book?_=%d" % (US, slug, time.time() * 1000), retries=1)["marketData"]
    bids = sorted(((float(x["px"]["value"]), float(x["qty"])) for x in d.get("bids") or []), reverse=True)
    asks = sorted(((float(x["px"]["value"]), float(x["qty"])) for x in d.get("offers") or d.get("asks") or []))
    up_asks, up_bids = asks, bids
    down_asks = sorted((round(1 - p, 4), q) for p, q in bids)        # buy Down = sell Up
    down_bids = sorted(((round(1 - p, 4), q) for p, q in asks), reverse=True)
    return up_asks, up_bids, down_asks, down_bids, d.get("state")

# ---- Polymarket.com (secondary) ----
def com_tokens(slug):
    d = http_json("%s/markets?slug=%s" % (GAMMA, slug), retries=1)
    if not d: return None, None
    outs = json.loads(d[0]["outcomes"]); toks = json.loads(d[0]["clobTokenIds"])
    mp = {o.lower(): t for o, t in zip(outs, toks)}
    return mp.get("up"), mp.get("down")

def com_top(token):
    b = http_json("%s/book?token_id=%s" % (CLOB, token), retries=0)
    bids = [float(x["price"]) for x in b.get("bids", [])]; asks = [float(x["price"]) for x in b.get("asks", [])]
    return (max(bids) if bids else None, min(asks) if asks else None)

def vwap_fill(levels, usd):
    left, shares = usd, 0.0
    for p, s in levels:
        take = min(left, p * s); shares += take / p; left -= take
        if left <= 1e-9: break
    if left > 1e-6 or shares == 0: return None
    return usd / shares

def fee_for(shares, p, theta=None):
    return (FEE_THETA if theta is None else theta) * shares * p * (1 - p)

def update(c, slug, **kw):
    cols = ", ".join("%s=?" % k for k in kw)
    c.execute("UPDATE markets SET %s WHERE slug=?" % cols, list(kw.values()) + [slug]); c.commit()

def ensure_market(c, start_ts):
    slug = us_slug(start_ts)
    row = c.execute("SELECT * FROM markets WHERE slug=?", (slug,)).fetchone()
    if row: return row
    try:
        m = us_market(slug)
    except Exception:
        m = None
    if not m: return None            # US market is created at/just after window start; retry next loop
    ct = cu = cd = None
    try: cu, cd = com_tokens(com_slug(start_ts))
    except Exception: pass
    c.execute("INSERT INTO markets(slug,com_slug,start_ts,end_ts,question,com_up_token,com_down_token,fee_theta_market,status,btc_open) VALUES(?,?,?,?,?,?,?,?,?,?)",
              (slug, com_slug(start_ts), start_ts, start_ts + WINDOW_SECS, m.get("subtitle") or m.get("question"), cu, cd,
               m.get("feeCoefficient"), "watching", btc_spot()))
    c.commit()
    log("WATCH", slug, m.get("subtitle"), "| .com:", com_slug(start_ts), "theta_mkt=%s" % m.get("feeCoefficient"))
    return c.execute("SELECT * FROM markets WHERE slug=?", (slug,)).fetchone()

def poll_and_maybe_enter(c, row):
    slug = row["slug"]
    row = c.execute("SELECT * FROM markets WHERE slug=?", (slug,)).fetchone()
    pool = ThreadPoolExecutor(max_workers=3)
    f_us = pool.submit(us_book, slug)
    f_cu = pool.submit(com_top, row["com_up_token"]) if row["com_up_token"] else None
    f_cd = pool.submit(com_top, row["com_down_token"]) if row["com_down_token"] else None
    ua, ub, da, db_, state = f_us.result()       # raises on US failure -> loop logs and retries
    def safe(f):
        try: return f.result() if f else (None, None)
        except Exception: return (None, None)
    cu, cd = safe(f_cu), safe(f_cd)
    pool.shutdown(wait=False)
    t = now(); left = row["end_ts"] - t
    side_data = {"Up": (ua, ub, da, cu), "Down": (da, db_, ua, cd)}
    best = lambda lv: lv[0] if lv else (None, None)
    upd = dict(n_polls=(row["n_polls"] or 0) + 1, last_seen_ts=t, last_secs_left=round(left, 2),
               last_up_bid=best(ub)[0], last_up_ask=best(ua)[0], last_down_bid=best(db_)[0], last_down_ask=best(da)[0],
               com_last_up_bid=cu[0], com_last_up_ask=cu[1], com_last_down_bid=cd[0], com_last_down_ask=cd[1])
    c.execute("INSERT INTO polls VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)", (slug, t, round(left, 2), best(ub)[0], best(ua)[0], best(ua)[1],
              best(db_)[0], best(da)[0], best(da)[1], cu[0], cu[1], cd[0], cd[1], state))
    cands = []
    for side, (asks, bids, oasks, com) in side_data.items():
        if asks and BAND_LOW - 1e-9 <= asks[0][0] <= BAND_HIGH + 1e-9:
            cands.append((abs(asks[0][0] - BAND_TARGET), side, asks, bids, oasks, com))
    if cands and row["side"] is None and state in (None, "MARKET_STATE_OPEN"):
        _, side, asks, bids, oasks, com = sorted(cands, key=lambda x: x[0])[0]
        ask, size = asks[0]; bid = bids[0][0] if bids else None
        shares = STAKE_USD / ask; fee = fee_for(shares, ask); spot = btc_spot()
        upd.update(status="trade", side=side, entry_ts=t, secs_left_entry=round(left, 2), entry_ask=ask, entry_bid=bid,
                   spread=round(ask - bid, 4) if bid is not None else None, size_at_ask=size,
                   fillable_at_best=int(size * ask >= STAKE_USD), vwap_fill=vwap_fill(asks, STAKE_USD),
                   other_side_ask=oasks[0][0] if oasks else None, com_entry_ask=com[1], com_entry_bid=com[0],
                   stake=STAKE_USD, shares=shares, btc_entry=spot, fee_theta=FEE_THETA, fee=fee,
                   btc_vs_open_entry=(spot - row["btc_open"]) if spot and row["btc_open"] else None)
        upd.update(post_min_bid=bid, post_min_secs_left=round(left, 2), post_min_ts=t, post_max_bid=bid,
                   post_max_secs_left=round(left, 2), post_last_bid=bid, post_last_secs_left=round(left, 2), n_post_polls=0)
        update(c, slug, **upd)
        log("TRADE %s %s ask=%.2f bid=%s size@ask=%s left=%.1fs shares=%.4f fee=$%.4f | .com ask=%s | btc=%s" % (slug, side, ask, bid, size, left, shares, fee, com[1], spot))
        return
    if row["side"] is not None:      # post-entry: track our side's best bid until close (entry logic unchanged)
        bid = best(ub)[0] if row["side"] == "Up" else best(db_)[0]
        upd.update(n_post_polls=(row["n_post_polls"] or 0) + 1, post_last_bid=bid, post_last_secs_left=round(left, 2))
        if bid is not None:
            if row["post_min_bid"] is None or bid < row["post_min_bid"]:
                upd.update(post_min_bid=bid, post_min_secs_left=round(left, 2), post_min_ts=t)
            if row["post_max_bid"] is None or bid > row["post_max_bid"]:
                upd.update(post_max_bid=bid, post_max_secs_left=round(left, 2))
    update(c, slug, **upd)

def finalize_window(c, row):
    r = c.execute("SELECT * FROM markets WHERE slug=?", (row["slug"],)).fetchone()
    if r["status"] == "watching":
        if (r["n_polls"] or 0) == 0:
            update(c, r["slug"], status="incomplete"); log("INCOMPLETE (no polls in entry window)", r["slug"])
        else:
            update(c, r["slug"], status="no_trade", btc_close=btc_spot())
            log("NO_TRADE %s last US up bid/ask %s/%s down bid/ask %s/%s (polls=%s)" % (r["slug"], r["last_up_bid"], r["last_up_ask"], r["last_down_bid"], r["last_down_ask"], r["n_polls"]))
    elif r["status"] == "trade":
        update(c, r["slug"], btc_close=btc_spot())

def com_outcome(slug):
    try:
        d = http_json("%s/markets?slug=%s&closed=true" % (GAMMA, slug), retries=0)
        if d and d[0].get("closed"):
            for o, p in zip(json.loads(d[0]["outcomes"]), json.loads(d[0]["outcomePrices"])):
                if float(p) >= 0.99: return o
    except Exception: pass
    return None

def resolve_pending(c):
    # backfill the secondary-venue (.com) outcome, which can lag the US settlement
    for r in c.execute("SELECT slug, com_slug FROM markets WHERE outcome IN ('Up','Down') AND com_outcome IS NULL AND end_ts < ? AND end_ts > ?", (now() - 60, now() - 6*3600)).fetchall():
        co = com_outcome(r["com_slug"])
        if co: update(c, r["slug"], com_outcome=co)
    rows = c.execute("SELECT * FROM markets WHERE outcome IS NULL AND status IN ('trade','no_trade') AND end_ts < ?", (now(),)).fetchall()
    for r in rows:
        try:
            m = us_market(r["slug"])
            win = None
            if m and m.get("status") == "MARKET_STATUS_RESOLVED":
                ps = [float(x) for x in json.loads(m["outcomePrices"])]    # [Yes(=Up), No(=Down)]
                win = "Up" if ps[0] >= 0.99 else ("Down" if ps[1] >= 0.99 else None)
            if win is None:
                if now() - r["end_ts"] > RESOLVE_GIVEUP_SECS:
                    update(c, r["slug"], outcome="unresolved"); log("UNRESOLVED giveup", r["slug"])
                continue
            kw = dict(outcome=win, resolved_ts=now(), com_outcome=com_outcome(r["com_slug"]))
            if r["status"] == "trade":
                won = int(r["side"] == win); payout = r["shares"] if won else 0.0
                kw.update(won=won, payout=payout, pnl_gross=payout - r["stake"], pnl=payout - r["stake"] - r["fee"])
            update(c, r["slug"], **kw)
            if r["status"] == "trade":
                log("RESOLVED %s side=%s outcome=%s %s gross=%+.4f fee=%.4f net=%+.4f (.com outcome=%s)" % (r["slug"], r["side"], win, "WON" if kw["won"] else "LOST", kw["pnl_gross"], r["fee"], kw["pnl"], kw["com_outcome"]))
            else:
                log("RESOLVED (no trade) %s outcome=%s (.com=%s)" % (r["slug"], win, kw["com_outcome"]))
            export_csv(c)
        except Exception as e:
            log("resolve error", r["slug"], repr(e))

def export_csv(c):
    rows = c.execute("SELECT * FROM markets ORDER BY start_ts").fetchall()
    if not rows: return
    tmp = CSV_OUT + ".tmp"
    with open(tmp, "w", newline="") as f:
        w = csv.writer(f); w.writerow(rows[0].keys())
        for r in rows:
            w.writerow([iso(r[k]) if k in ("start_ts", "end_ts", "entry_ts", "resolved_ts", "last_seen_ts") and r[k] else r[k] for k in r.keys()])
    os.replace(tmp, CSV_OUT)

STOP = False
def _sig(*a):
    global STOP; STOP = True
signal.signal(signal.SIGTERM, _sig); signal.signal(signal.SIGINT, _sig)

def main():
    c = db()
    log("START paper tracker (Polymarket US primary) pid=%d stake=$%.2f band=[%.2f,%.2f] window<%ds poll=%.1fs theta=%.4f db=%s run_until=%s" % (os.getpid(), STAKE_USD, BAND_LOW, BAND_HIGH, ENTRY_WINDOW_SECS, POLL_SECS, FEE_THETA, DB, iso(RUN_UNTIL) if RUN_UNTIL else "forever"))
    for r in c.execute("SELECT * FROM markets WHERE status='watching' AND end_ts < ?", (now(),)).fetchall():
        finalize_window(c, r)
    last_resolve = 0; cur_start = None; row = None; done = False; last_err = 0
    while not STOP:
        try:
            t = now(); start = int(t // WINDOW_SECS * WINDOW_SECS)
            if start != cur_start:
                if row is not None: finalize_window(c, row)
                cur_start, row, done = start, None, False
            if row is None:
                row = ensure_market(c, start)
                done = False     # keep polling after entry (post-entry bid tracking) until close
            left = start + WINDOW_SECS - t
            if RUN_UNTIL and t > RUN_UNTIL and 3 < (t - start) < 60:
                resolve_pending(c); export_csv(c)
                log("RUN_UNTIL reached, clean handoff exit at %.0fs into window" % (t - start)); break
            if row is not None and not done and STOP_POLL_SECS_LEFT < left < ENTRY_WINDOW_SECS:
                try:
                    poll_and_maybe_enter(c, row)
                except Exception as e:
                    if now() - last_err > 10: log("poll error", repr(e)); last_err = now()
                time.sleep(POLL_SECS)
            else:
                time.sleep(1.0 if left > ENTRY_WINDOW_SECS + 2 else 0.25)
            if t - last_resolve > RESOLVE_CHECK_SECS:
                last_resolve = t; resolve_pending(c)
        except Exception as e:
            log("loop error", repr(e)); traceback.print_exc(); time.sleep(3)
    log("STOP signal received, exiting")

if __name__ == "__main__":
    main()
