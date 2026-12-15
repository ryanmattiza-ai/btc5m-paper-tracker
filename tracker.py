#!/usr/bin/env python3
"""PAPER-TRADING tracker for 'BTC / ETH / SOL Up or Down 5m' markets on **Polymarket US** (primary venue, CFTC-regulated)
with Polymarket.com prices logged alongside as a secondary reference.
NO real orders, NO wallet, NO keys: only public read-only GET requests.

Strategy: in the final ENTRY_WINDOW_SECS before close, poll every POLL_SECS; the first time either side's best ASK
(on Polymarket US) is within [BAND_LOW, BAND_HIGH] -> simulated buy of STAKE_USD at that ask (Rule A, markets.source='A').
FALLBACK (source='F'): if Rule A has not triggered, once < FALLBACK_SECS (60) remain, buy the first side whose best ask is > FALLBACK_MIN (0.80),
no upper cap. One trade per market per coin; both kinds go into the same $100 paper account per coin.
SPOT FILTER (added Dec 15 2026, owner-approved; BTC ONLY since Dec 15 2026 ~8:5x AM CT): before any A or F entry, the coin's spot must have moved >= SPOT_FILTER_BPS basis points past the
window-open spot TOWARD the chosen side (Up: spot above open; Down: spot below open). If not, no trade at that poll; later polls are still checked.
The trade the OLD rules would have taken (first trigger, ignoring the filter) is logged in table shadow_trades (passed=0 if the filter blocked it).
Per-coin threshold SPOT_FILTER_BPS_BY_COIN (BTC 2.0, ETH 0.0, SOL 0.0 = no filter). Disable BTC: set "BTC": 0.0 there (or env SPOT_FILTER_ON=0) and restart.
Otherwise log 'no_trade' with last seen prices. After settlement record outcome, fee and P&L.

Polymarket US model: one market per window, slug cpc-btc-updown-5m-YYYY-MM-DD-HHMMz (UTC window start).
Long ("Yes") = Up, Short ("No") = Down. Book is for the long side:
  Up ask = best long ask; Up bid = best long bid; Down ask = 1 - best long bid; Down bid = 1 - best long ask.
Fee (docs.polymarket.us/fees): fee = THETA * contracts * p * (1-p), p = price paid for the side you receive.
"""
import json, os, sqlite3, time, csv, urllib.request, signal, traceback, threading
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

# ---------------- CONFIG ----------------
STAKE_USD          = 1.00     # paper stake per trade (fee is charged on top)
ENTRY_WINDOW_SECS  = 90       # enter only when fewer than this many seconds remain
STOP_POLL_SECS_LEFT = 1       # stop polling this many secs before close
BAND_LOW, BAND_HIGH = 0.75, 0.85   # best-ask band that triggers entry
BAND_TARGET        = 0.80     # if both sides in band at same poll, take the one closer to this
# FALLBACK (added Dec 13 2026 8:5x PM CT, per owner): if Rule A has not traded this market, then once fewer than FALLBACK_SECS remain,
# buy the first side whose best ask is > FALLBACK_MIN (no upper cap, but a 1.00 ask has no payoff and is skipped). Same $100 account per coin,
# one trade per market per coin; trades are tagged markets.source = 'A' | 'F'. A has priority at any poll where its band condition holds.
FALLBACK_SECS      = float(os.environ.get("FALLBACK_SECS") or 60)
FALLBACK_MIN       = float(os.environ.get("FALLBACK_MIN") or 0.80)
FALLBACK_ON        = os.environ.get("FALLBACK_ON", "1") not in ("0", "false", "no")
# SPOT FILTER (Dec 15 2026): enter only if move_bps >= SPOT_FILTER_BPS. move_bps = (spot_now - spot_open) / spot_open * 1e4, sign-flipped for Down.
# spot = Coinbase USD spot for the coin (same source as the btc_open/btc_entry columns). Set to 0 (or SPOT_FILTER_ON=0) to DISABLE the filter.
SPOT_FILTER_BPS    = float(os.environ.get("SPOT_FILTER_BPS") or 2.0)   # legacy/default value for BTC (used by the live trader)
# Per-coin threshold (Dec 15 2026 8:47 AM CT: filter applies to BTC ONLY; ETH/SOL = 0.0 = plain Rule A + fallback F).
# To disable BTC: set "BTC": 0.0.  A coin missing from this dict uses 0.0.  Env SPOT_FILTER_BPS, if set, overrides the BTC value.
SPOT_FILTER_BPS_BY_COIN = {"BTC": float(os.environ.get("SPOT_FILTER_BPS") or 2.0), "ETH": 0.0, "SOL": 0.0}
SPOT_FILTER_ON     = os.environ.get("SPOT_FILTER_ON", "1") not in ("0", "false", "no")
OPEN_MAX_LAG_SECS  = 20       # window-open spot is sampled when the market row is created; if later than this after window start use the 1-min candle open instead
POLL_SECS          = 2.0
RESOLVE_CHECK_SECS = 10
RESOLVE_GIVEUP_SECS = 6*3600
# Taker fee coefficient (Theta). Polymarket US: 0.11 = app/web Tier 1 (<$10k 30d taker vol; also the market's own
# feeCoefficient), 0.10/0.09 for higher tiers, 0.0695 = API flat (Tier 4) -- and API takers get a 70% rebate
# through 2026-12-31 (effective 0.02085). Set FEE_THETA to model your actual account.
FEE_THETA          = 0.11
WINDOW_SECS        = 300
# Coins tracked (same strategy for each; each coin is its own $100 paper account in summary.py).
# slug prefix: Polymarket US slug = <prefix>-updown-5m-YYYY-MM-DD-HHMMz (UTC window start).
# com = polymarket.com secondary reference slug prefix (BTC only; None = skip). spot = Coinbase product for the btc_open/close/entry columns
# (columns keep their btc_* names but hold the coin's USD spot).
COINS = {
    "BTC": dict(us="cpc-btc", com="btc", spot="BTC-USD"),
    "ETH": dict(us="cpceth-eth", com=None, spot="ETH-USD"),
    "SOL": dict(us="cpcsol-sol", com=None, spot="SOL-USD"),
}
ENABLED = [x.strip().upper() for x in (os.environ.get("TRACK_COINS") or "BTC,ETH,SOL").split(",") if x.strip()]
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

def us_slug(coin, start_ts): return COINS[coin]["us"] + "-updown-5m-" + datetime.fromtimestamp(start_ts, timezone.utc).strftime("%Y-%m-%d-%H%Mz")
def com_slug(coin, start_ts): return ("%s-updown-5m-%d" % (COINS[coin]["com"], start_ts)) if COINS[coin]["com"] else None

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
-- shadow_trades: the trade the OLD rules (no spot filter) would have taken in this market (first trigger). passed=0 => the spot filter blocked it at that poll.
CREATE TABLE IF NOT EXISTS shadow_trades (
  slug TEXT PRIMARY KEY, coin TEXT, start_ts INTEGER, end_ts INTEGER, source TEXT, side TEXT, ts REAL, secs_left REAL,
  entry_ask REAL, entry_bid REAL, size_at_ask REAL, stake REAL, shares REAL, fee_theta REAL, fee REAL,
  spot REAL, spot_open REAL, open_src TEXT, move_bps REAL, threshold REAL, passed INTEGER,
  outcome TEXT, won INTEGER, payout REAL, pnl_gross REAL, pnl REAL, resolved_ts REAL
);
"""
FILTER_COLS = [("move_bps", "REAL"), ("open_ts", "REAL"), ("open_src", "TEXT"), ("filter_blocks", "INTEGER"), ("spot_filter_bps", "REAL")]

def db():
    os.makedirs(os.path.dirname(DB), exist_ok=True)
    c = sqlite3.connect(DB, timeout=30)
    c.row_factory = sqlite3.Row
    c.executescript(SCHEMA)
    have = {r[1] for r in c.execute("PRAGMA table_info(markets)")}
    for col, typ in POST_COLS:
        if col not in have: c.execute("ALTER TABLE markets ADD COLUMN %s %s" % (col, typ))
    # multi-coin migration: existing rows are BTC (the DEFAULT applies to rows that predate the column)
    if "coin" not in have: c.execute("ALTER TABLE markets ADD COLUMN coin TEXT DEFAULT 'BTC'")
    # trade source: 'A' = band rule (<90s, 0.75-0.85), 'F' = fallback (<60s, ask > 0.80). Pre-existing trades are Rule A.
    if "source" not in have: c.execute("ALTER TABLE markets ADD COLUMN source TEXT")
    c.execute("UPDATE markets SET source='A' WHERE status='trade' AND source IS NULL")
    for col, typ in FILTER_COLS:       # spot-filter columns (Dec 15 2026); old rows keep NULL
        if col not in have: c.execute("ALTER TABLE markets ADD COLUMN %s %s" % (col, typ))
    if "spot" not in {r[1] for r in c.execute("PRAGMA table_info(polls)")}: c.execute("ALTER TABLE polls ADD COLUMN spot REAL")
    if "coin" not in {r[1] for r in c.execute("PRAGMA table_info(polls)")}: c.execute("ALTER TABLE polls ADD COLUMN coin TEXT DEFAULT 'BTC'")
    c.execute("CREATE INDEX IF NOT EXISTS markets_coin ON markets(coin, start_ts)")
    c.commit()
    return c

def spot_px(coin):
    prod = COINS[coin]["spot"]
    for url, f in (("https://api.coinbase.com/v2/prices/%s/spot" % prod, lambda j: float(j["data"]["amount"])),
                   ("https://api.exchange.coinbase.com/products/%s/ticker" % prod, lambda j: float(j["price"]))):
        try: return f(http_json(url, retries=0))
        except Exception: pass
    return None

def candle_open(coin, start_ts):
    """Open of the Coinbase 1-minute candle that starts at start_ts (= the coin's price at the window start). None if unavailable."""
    prod = COINS[coin]["spot"]
    try:
        j = http_json("https://api.exchange.coinbase.com/products/%s/candles?granularity=60&start=%d&end=%d" % (prod, start_ts, start_ts + 60), retries=0)
        for k in j:
            if int(k[0]) == int(start_ts): return float(k[3])
    except Exception: pass
    return None

def open_px(coin, start_ts):
    """Window-open spot -> (price, src, sampled_ts). Normal case: spot sampled when the market row is created (within OPEN_MAX_LAG_SECS of window start).
    If the row is created later (restart / late market page) use the 1-min candle open (exactly the window start); last resort: late spot."""
    t = now()
    if t - start_ts <= OPEN_MAX_LAG_SECS:
        p = spot_px(coin)
        if p: return p, "spot", t
    p = candle_open(coin, start_ts)
    if p: return p, "candle", t
    return spot_px(coin), "spot_late", now()

def move_bps(side, spot, open_):
    """Signed move toward the chosen side in basis points: Up -> (spot-open)/open*1e4 ; Down -> the negative of that. None if a price is missing."""
    if not spot or not open_: return None
    m = (spot - open_) / open_ * 1e4
    return m if side == "Up" else -m

def filter_bps(coin):
    """Threshold (bps) applied to this coin; 0.0 = filter off for the coin."""
    if not SPOT_FILTER_ON: return 0.0
    return float(SPOT_FILTER_BPS_BY_COIN.get(coin or "BTC", 0.0))

def spot_filter_active(coin="BTC"): return filter_bps(coin) > 0

def spot_filter(side, spot, open_, thr=None):
    """-> (pass, move_bps). Disabled filter (thr 0) always passes. Missing spot/open data FAILS CLOSED (no entry at that poll; later polls retry)."""
    thr = SPOT_FILTER_BPS if thr is None else thr
    mb = move_bps(side, spot, open_)
    if not (SPOT_FILTER_ON and thr > 0): return True, mb
    return (mb is not None and mb >= thr - 1e-9), mb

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

def ensure_market(c, coin, start_ts):
    slug = us_slug(coin, start_ts)
    row = c.execute("SELECT * FROM markets WHERE slug=?", (slug,)).fetchone()
    if row: return row
    try:
        m = us_market(slug)
    except Exception:
        m = None
    if not m: return None            # US market is created at/just after window start; retry next loop
    ct = cu = cd = None
    cs = com_slug(coin, start_ts)
    if cs:
        try: cu, cd = com_tokens(cs)
        except Exception: pass
    op, osrc, ots = open_px(coin, start_ts)
    c.execute("INSERT INTO markets(slug,com_slug,start_ts,end_ts,question,com_up_token,com_down_token,fee_theta_market,status,btc_open,coin,open_ts,open_src) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
              (slug, cs, start_ts, start_ts + WINDOW_SECS, m.get("subtitle") or m.get("question"), cu, cd,
               m.get("feeCoefficient"), "watching", op, coin, ots, osrc))
    c.commit()
    log("WATCH", coin, slug, m.get("subtitle"), "| .com:", cs, "theta_mkt=%s" % m.get("feeCoefficient"))
    return c.execute("SELECT * FROM markets WHERE slug=?", (slug,)).fetchone()

def poll_and_maybe_enter(c, row):
    slug = row["slug"]
    row = c.execute("SELECT * FROM markets WHERE slug=?", (slug,)).fetchone()
    coin = row["coin"] or "BTC"
    pool = ThreadPoolExecutor(max_workers=3)
    f_us = pool.submit(us_book, slug)
    f_sp = pool.submit(spot_px, coin)              # spot for the filter, fetched in parallel with the book
    f_cu = pool.submit(com_top, row["com_up_token"]) if row["com_up_token"] else None
    f_cd = pool.submit(com_top, row["com_down_token"]) if row["com_down_token"] else None
    ua, ub, da, db_, state = f_us.result()       # raises on US failure -> loop logs and retries
    def safe(f):
        try: return f.result() if f else (None, None)
        except Exception: return (None, None)
    cu, cd = safe(f_cu), safe(f_cd)
    try: spot_now = f_sp.result()
    except Exception: spot_now = None
    pool.shutdown(wait=False)
    t = now(); left = row["end_ts"] - t
    side_data = {"Up": (ua, ub, da, cu), "Down": (da, db_, ua, cd)}
    best = lambda lv: lv[0] if lv else (None, None)
    upd = dict(n_polls=(row["n_polls"] or 0) + 1, last_seen_ts=t, last_secs_left=round(left, 2),
               last_up_bid=best(ub)[0], last_up_ask=best(ua)[0], last_down_bid=best(db_)[0], last_down_ask=best(da)[0],
               com_last_up_bid=cu[0], com_last_up_ask=cu[1], com_last_down_bid=cd[0], com_last_down_ask=cd[1])
    c.execute("INSERT INTO polls(slug,ts,secs_left,up_bid,up_ask,up_ask_size,down_bid,down_ask,down_ask_size,com_up_bid,com_up_ask,com_down_bid,com_down_ask,us_state,coin,spot) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
              (slug, t, round(left, 2), best(ub)[0], best(ua)[0], best(ua)[1],
               best(db_)[0], best(da)[0], best(da)[1], cu[0], cu[1], cd[0], cd[1], state, coin, spot_now))
    # ---- candidate generation = the ORIGINAL rules (A band; F fallback only if A has no candidate at this poll and nothing traded yet) ----
    cands = []
    for side, (asks, bids, oasks, com) in side_data.items():
        if asks and BAND_LOW - 1e-9 <= asks[0][0] <= BAND_HIGH + 1e-9:
            cands.append((abs(asks[0][0] - BAND_TARGET), side, asks, bids, oasks, com))
    source = "A"
    if not cands and FALLBACK_ON and row["side"] is None and left < FALLBACK_SECS:     # Rule A did not trigger at this poll (nor earlier: side is None)
        for side, (asks, bids, oasks, com) in side_data.items():
            if asks and FALLBACK_MIN + 1e-9 < asks[0][0] < 1.0 - 1e-9:
                cands.append((-asks[0][0], side, asks, bids, oasks, com))      # both qualify -> higher ask first
        source = "F"
    cands.sort(key=lambda x: x[0])
    open_spot = row["btc_open"]
    thr_c = filter_bps(coin)
    if row["spot_filter_bps"] is None: upd["spot_filter_bps"] = thr_c     # record the threshold applied to this market (every polled market, trade or not)
    # ---- SHADOW: record the trade the old rules would have taken (first trigger, ignoring the filter), once per market ----
    if cands and state in (None, "MARKET_STATE_OPEN") and not c.execute("SELECT 1 FROM shadow_trades WHERE slug=?", (slug,)).fetchone():
        _, s_side, s_asks, s_bids, _o, _c = cands[0]
        s_ok, s_mb = spot_filter(s_side, spot_now, open_spot, thr=thr_c)
        s_ask, s_size = s_asks[0]; s_bid = s_bids[0][0] if s_bids else None; s_sh = STAKE_USD / s_ask
        c.execute("INSERT OR IGNORE INTO shadow_trades(slug,coin,start_ts,end_ts,source,side,ts,secs_left,entry_ask,entry_bid,size_at_ask,stake,shares,fee_theta,fee,spot,spot_open,open_src,move_bps,threshold,passed) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                  (slug, coin, row["start_ts"], row["end_ts"], source, s_side, t, round(left, 2), s_ask, s_bid, s_size, STAKE_USD, s_sh, FEE_THETA, fee_for(s_sh, s_ask),
                   spot_now, open_spot, row["open_src"], s_mb, thr_c, int(s_ok)))
        c.commit()
    # ---- SPOT FILTER on the real entry ----
    if cands and row["side"] is None and state in (None, "MARKET_STATE_OPEN"):
        passing = []
        for cd_ in cands:
            ok_, mb_ = spot_filter(cd_[1], spot_now, open_spot, thr=thr_c)
            if ok_: passing.append((cd_, mb_))
        if not passing:
            nb = (row["filter_blocks"] or 0) + 1
            upd["filter_blocks"] = nb
            if nb == 1:
                log("FILTER_SKIP[%s] %s %s %s ask=%.2f left=%.1fs move_bps=%s (need >= %.1f) spot=%s open=%s" % (source, coin, slug, cands[0][1], cands[0][2][0][0], left,
                    "n/a" if spot_filter(cands[0][1], spot_now, open_spot, thr=thr_c)[1] is None else "%.2f" % spot_filter(cands[0][1], spot_now, open_spot, thr=thr_c)[1], thr_c, spot_now, open_spot))
            cands = []
        else:
            cands = [passing[0][0]]; entry_mb = passing[0][1]
    if cands and row["side"] is None and state in (None, "MARKET_STATE_OPEN"):
        _, side, asks, bids, oasks, com = cands[0]
        ask, size = asks[0]; bid = bids[0][0] if bids else None
        shares = STAKE_USD / ask; fee = fee_for(shares, ask); spot = spot_now if spot_now else spot_px(coin)
        upd.update(status="trade", source=source, side=side, entry_ts=t, secs_left_entry=round(left, 2), entry_ask=ask, entry_bid=bid,
                   spread=round(ask - bid, 4) if bid is not None else None, size_at_ask=size,
                   fillable_at_best=int(size * ask >= STAKE_USD), vwap_fill=vwap_fill(asks, STAKE_USD),
                   other_side_ask=oasks[0][0] if oasks else None, com_entry_ask=com[1], com_entry_bid=com[0],
                   stake=STAKE_USD, shares=shares, btc_entry=spot, fee_theta=FEE_THETA, fee=fee, move_bps=entry_mb, spot_filter_bps=thr_c,
                   btc_vs_open_entry=(spot - row["btc_open"]) if spot and row["btc_open"] else None)
        upd.update(post_min_bid=bid, post_min_secs_left=round(left, 2), post_min_ts=t, post_max_bid=bid,
                   post_max_secs_left=round(left, 2), post_last_bid=bid, post_last_secs_left=round(left, 2), n_post_polls=0)
        update(c, slug, **upd)
        log("TRADE[%s] %s %s %s ask=%.2f bid=%s size@ask=%s left=%.1fs shares=%.4f fee=$%.4f | .com ask=%s | spot=%s open=%s move_bps=%s" % (source, coin, slug, side, ask, bid, size, left, shares, fee, com[1], spot, open_spot, "n/a" if entry_mb is None else "%.2f" % entry_mb))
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
            update(c, r["slug"], status="incomplete"); log("INCOMPLETE (no polls in entry window)", r["coin"], r["slug"])
        else:
            update(c, r["slug"], status="no_trade", btc_close=spot_px(r['coin'] or 'BTC'))
            log("NO_TRADE %s %s last US up bid/ask %s/%s down bid/ask %s/%s (polls=%s)" % (r["coin"], r["slug"], r["last_up_bid"], r["last_up_ask"], r["last_down_bid"], r["last_down_ask"], r["n_polls"]))
    elif r["status"] == "trade":
        update(c, r["slug"], btc_close=spot_px(r['coin'] or 'BTC'))

def com_outcome(slug):
    try:
        d = http_json("%s/markets?slug=%s&closed=true" % (GAMMA, slug), retries=0)
        if d and d[0].get("closed"):
            for o, p in zip(json.loads(d[0]["outcomes"]), json.loads(d[0]["outcomePrices"])):
                if float(p) >= 0.99: return o
    except Exception: pass
    return None

def resolve_pending(c, coin):
    # backfill the secondary-venue (.com) outcome, which can lag the US settlement (BTC only)
    for r in c.execute("SELECT slug, com_slug FROM markets WHERE coin=? AND com_slug IS NOT NULL AND outcome IN ('Up','Down') AND com_outcome IS NULL AND end_ts < ? AND end_ts > ?", (coin, now() - 60, now() - 6*3600)).fetchall():
        co = com_outcome(r["com_slug"])
        if co: update(c, r["slug"], com_outcome=co)
    rows = c.execute("SELECT * FROM markets WHERE coin=? AND outcome IS NULL AND status IN ('trade','no_trade') AND end_ts < ?", (coin, now())).fetchall()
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
            kw = dict(outcome=win, resolved_ts=now(), com_outcome=com_outcome(r["com_slug"]) if r["com_slug"] else None)
            if r["status"] == "trade":
                won = int(r["side"] == win); payout = r["shares"] if won else 0.0
                kw.update(won=won, payout=payout, pnl_gross=payout - r["stake"], pnl=payout - r["stake"] - r["fee"])
            update(c, r["slug"], **kw)
            if r["status"] == "trade":
                log("RESOLVED %s %s side=%s outcome=%s %s gross=%+.4f fee=%.4f net=%+.4f (.com outcome=%s)" % (coin, r["slug"], r["side"], win, "WON" if kw["won"] else "LOST", kw["pnl_gross"], r["fee"], kw["pnl"], kw["com_outcome"]))
            else:
                log("RESOLVED (no trade) %s %s outcome=%s (.com=%s)" % (coin, r["slug"], win, kw["com_outcome"]))
            export_csv(c)
        except Exception as e:
            log("resolve error", r["slug"], repr(e))
    # shadow trades (old-rule trade ignoring the spot filter): settle with the market outcome, same P&L formula as real trades
    try:
        for r in c.execute("SELECT s.slug, s.side, s.shares, s.stake, s.fee, m.outcome AS mo FROM shadow_trades s JOIN markets m ON m.slug=s.slug WHERE s.coin=? AND s.outcome IS NULL AND m.outcome IN ('Up','Down','unresolved')", (coin,)).fetchall():
            if r["mo"] == "unresolved": c.execute("UPDATE shadow_trades SET outcome='unresolved', resolved_ts=? WHERE slug=?", (now(), r["slug"])); continue
            won = int(r["side"] == r["mo"]); payout = r["shares"] if won else 0.0
            c.execute("UPDATE shadow_trades SET outcome=?, won=?, payout=?, pnl_gross=?, pnl=?, resolved_ts=? WHERE slug=?",
                      (r["mo"], won, payout, payout - r["stake"], payout - r["stake"] - r["fee"], now(), r["slug"]))
        c.commit()
    except Exception as e:
        log("shadow resolve error", repr(e))

CSV_LOCK = threading.Lock()
def export_csv(c):
    with CSV_LOCK:
        rows = c.execute("SELECT * FROM markets ORDER BY start_ts, coin").fetchall()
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

def run_coin(coin):
    """One loop per coin (own thread + own sqlite connection) so every coin gets its own ~2s poll cadence in the final 90s."""
    c = db()
    for r in c.execute("SELECT * FROM markets WHERE coin=? AND status='watching' AND end_ts < ?", (coin, now())).fetchall():
        finalize_window(c, r)
    last_resolve = 0; cur_start = None; row = None; done = False; last_err = 0
    while not STOP:
        try:
            t = now(); start = int(t // WINDOW_SECS * WINDOW_SECS)
            if start != cur_start:
                if row is not None: finalize_window(c, row)
                cur_start, row, done = start, None, False
            if row is None:
                row = ensure_market(c, coin, start)
                done = False     # keep polling after entry (post-entry bid tracking) until close
            left = start + WINDOW_SECS - t
            if RUN_UNTIL and t > RUN_UNTIL and 3 < (t - start) < 60:
                resolve_pending(c, coin); export_csv(c)
                log("RUN_UNTIL reached, clean handoff exit (%s) at %.0fs into window" % (coin, t - start)); break
            if row is not None and not done and STOP_POLL_SECS_LEFT < left < ENTRY_WINDOW_SECS:
                try:
                    poll_and_maybe_enter(c, row)
                except Exception as e:
                    if now() - last_err > 10: log("poll error", coin, repr(e)); last_err = now()
                time.sleep(POLL_SECS)
            else:
                time.sleep(1.0 if left > ENTRY_WINDOW_SECS + 2 else 0.25)
            if t - last_resolve > RESOLVE_CHECK_SECS:
                last_resolve = t; resolve_pending(c, coin)
        except Exception as e:
            log("loop error", coin, repr(e)); traceback.print_exc(); time.sleep(3)

def main():
    db().close()    # create/migrate schema once before the coin threads start
    log("START paper tracker (Polymarket US primary) pid=%d coins=%s stake=$%.2f band=[%.2f,%.2f] window<%ds fallback=%s(<%ds, ask>%.2f) spot_filter=%s poll=%.1fs theta=%.4f db=%s run_until=%s" % (os.getpid(), ",".join(ENABLED), STAKE_USD, BAND_LOW, BAND_HIGH, ENTRY_WINDOW_SECS, "on" if FALLBACK_ON else "off", FALLBACK_SECS, FALLBACK_MIN, ",".join("%s=%s" % (co, ("%.1fbps" % filter_bps(co)) if spot_filter_active(co) else "OFF") for co in ENABLED), POLL_SECS, FEE_THETA, DB, iso(RUN_UNTIL) if RUN_UNTIL else "forever"))
    ths = [threading.Thread(target=run_coin, args=(co,), name=co, daemon=True) for co in ENABLED if co in COINS]
    for th in ths: th.start()
    while any(th.is_alive() for th in ths) and not STOP: time.sleep(0.5)
    if STOP:
        for th in ths: th.join(timeout=5)
    log("STOP signal received, exiting" if STOP else "all coin loops finished (handoff), exiting")

if __name__ == "__main__":
    main()
