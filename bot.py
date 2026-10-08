"""
MoonScout signal bot v2 (alerts only, no trading). Solana + Robinhood Chain.

- Finds candidates on DexScreener (profiles, boosts, name search) + GeckoTerminal (new/trending pools)
- TREND mode (coins with history) and MEME mode (new copies of a viral meme; the strongest copy wins)
- Security checks: RugCheck (Solana: mint/freeze renounced, LP burned/locked, holders, insiders)
                   GoPlus (Robinhood Chain: honeypot, tax, owner powers)
- Alerts show market cap at call. Every call is tracked: ATH, milestones (2x, 3x, 5x, 10x...),
  drop warnings, and /stats shows win rates by 1H / 6H / day / week / month / year.
- Rejected coins are tracked too (/missed) so you can see if a filter is too strict.
"""
import os
import re
import html
import time
import json
import math
import sqlite3
import logging
import threading
from urllib.parse import quote
import requests

VERSION = "2.0"


# ---------- CONFIG (override with environment variables) ----------
def _env(name, default):
    v = os.getenv(name)
    if v is None or str(v).strip() == "":
        return default
    try:
        return float(v)
    except ValueError:
        return default


def _envs(name, default):
    v = os.getenv(name)
    return default if v is None or str(v).strip() == "" else v.strip()


BOT_TOKEN = os.environ["BOT_TOKEN"]
CHAT_ID = os.environ["CHAT_ID"]
DB_PATH = os.getenv("DB_PATH", "signals.db")

SCAN_EVERY_SEC = int(_env("SCAN_EVERY_SEC", 45))
MAX_ALERTS_PER_HOUR = int(_env("MAX_ALERTS_PER_HOUR", 6))
MEME_BONUS = int(_env("MEME_BONUS", 10))
CLUSTER_MIN = int(_env("CLUSTER_MIN", 3))                      # same-name launches that make a meme "viral"
CLUSTER_WINDOW_HOURS = _env("CLUSTER_WINDOW_HOURS", 24)
CLUSTER_LEAD_RATIO = _env("CLUSTER_LEAD_RATIO", 2)             # leader needs this x the strength of the next copy
ELSEWHERE_STRENGTH = _env("ELSEWHERE_STRENGTH", 30000)         # a same-name coin this strong on another chain = viral proof
WIN_X = _env("WIN_X", 2)                                       # a "win" = peak at least this x the call price
DROP_WARNINGS = int(_env("DROP_WARNINGS", 1))
TRACK_MISSED = int(_env("TRACK_MISSED", 1))
SHADOW_MAX = int(_env("SHADOW_MAX", 400))
RH_ALLOW_UNVERIFIED = int(_env("RH_ALLOW_UNVERIFIED", 0))      # Robinhood coin with no GoPlus data: 0 = skip it
TRACK_EVERY_SEC = int(_env("TRACK_EVERY_SEC", 20))
# --- paper (demo) wallet ---
PAPER = int(_env("PAPER", 1))
PAPER_START = _env("PAPER_START", 1000)
PAPER_MIN_CONV = _env("PAPER_MIN_CONV", 75)                    # only calls with conviction >= this get traded
PAPER_MAX_PER_DAY = int(_env("PAPER_MAX_PER_DAY", 8))
PAPER_MAX_OPEN = int(_env("PAPER_MAX_OPEN", 8))
PAPER_MAX_EXPOSURE = _env("PAPER_MAX_EXPOSURE_PCT", 50)        # max % of the wallet in open positions
PAPER_MAX_POOL_PCT = _env("PAPER_MAX_POOL_PCT", 2)             # never buy more than this % of a pool's liquidity
PAPER_FEE_PCT = _env("PAPER_FEE_PCT", 1)
PAPER_LAG_PCT = _env("PAPER_LAG_PCT", 1.5)                     # you never get the exact alert price
PAPER_STALE_H = _env("PAPER_STALE_H", 6)
PAPER_MAX_HOLD_H = _env("PAPER_MAX_HOLD_H", 72)
TIER_A_CONV = _env("TIER_A_CONV", 90)
TIER_B_CONV = _env("TIER_B_CONV", 82)
# tier -> % of wallet per trade, profit targets (x, share of the ORIGINAL position sold), trailing stop %, hard stop %
TIERS = {
    "A": {"size": 8, "targets": [(2, 0.25), (4, 0.25), (8, 0.25)], "trail": 40, "stop": 40},
    "B": {"size": 5, "targets": [(2, 0.40), (4, 0.30)], "trail": 35, "stop": 35},
    "C": {"size": 3, "targets": [(2, 0.60)], "trail": 25, "stop": 30},
}
LIMIT_SCALE = _env("LIMIT_SCALE", 1)                           # tests only
ENABLED_CHAINS = [c.strip() for c in _envs("CHAINS", "solana,robinhood").split(",") if c.strip()]

# name -> (solana default, robinhood default, legacy env name for Solana; Robinhood uses RH_<name>)
_TH_DEFS = [
    ("min_liq", 10000, 3000, "MIN_LIQUIDITY_USD"),
    ("min_vol_h1", 10000, 2500, "MIN_VOLUME_H1_USD"),
    ("min_buys_h1", 40, 12, "MIN_BUYS_H1"),
    ("min_buy_sell", 1.1, 1.1, "MIN_BUY_SELL_RATIO"),
    ("min_age_min", 10, 10, "MIN_AGE_MIN"),
    ("max_age_h", 72, 72, "MAX_AGE_HOURS"),
    ("min_fdv", 100000, 30000, "MIN_FDV_USD"),
    ("max_fdv", 50e6, 20e6, "MAX_FDV_USD"),
    ("max_h1", 250, 400, "MAX_H1_PCT"),
    ("min_m5", -2, -2, "MIN_M5_PCT"),
    ("min_h1", 2, 2, "MIN_H1_PCT"),
    ("min_h6", 0, 0, "MIN_H6_PCT"),
    ("min_h24", -15, -15, "MIN_H24_PCT"),
    ("min_vol_accel", 1.2, 1.2, "MIN_VOL_ACCEL"),
    ("min_score", 50, 50, "MIN_SCORE"),
    ("e_min_liq", 10000, 3000, "EARLY_MIN_LIQ"),
    ("e_min_vol_h1", 8000, 2500, "EARLY_MIN_VOL_H1"),
    ("e_min_buys_h1", 30, 10, "EARLY_MIN_BUYS_H1"),
    ("e_min_buy_sell", 1.2, 1.2, "EARLY_MIN_BUY_SELL"),
    ("e_min_age_min", 10, 10, "EARLY_MIN_AGE_MIN"),
    ("e_max_age_h", 24, 24, "EARLY_MAX_AGE_HOURS"),
    ("e_min_m5", -5, -5, "EARLY_MIN_M5_PCT"),
    ("e_max_m5", 60, 80, "EARLY_MAX_M5_PCT"),
    ("e_max_h1", 300, 500, "EARLY_MAX_H1_PCT"),
    ("e_min_score", 55, 55, "MIN_SCORE_EARLY"),
    ("min_liq_mcap", 0.05, 0.03, "MIN_LIQ_MCAP_RATIO"),    # liquidity must be this fraction of market cap
    ("min_buyers_h1", 25, 6, "MIN_BUYERS_H1"),             # UNIQUE buyers in 1h (GeckoTerminal)
    ("max_drawdown", 30, 35, "MAX_DRAWDOWN_PCT"),          # max fall from the last-2h high
    ("max_top_holder", 20, 20, "MAX_TOP_HOLDER_PCT"),
    ("max_top10", 50, 50, "MAX_TOP10_PCT"),
    ("min_lp_lock", 70, 0, "MIN_LP_LOCK_PCT"),             # Solana: LP burned/locked % (only when an LP token exists)
    ("max_creator", 10, 10, "MAX_CREATOR_PCT"),
    ("max_tax", 15, 15, "MAX_TAX_PCT"),                    # Robinhood: buy/sell tax %
]
TH = {"solana": {}, "robinhood": {}}
for _k, _s, _r, _legacy in _TH_DEFS:
    TH["solana"][_k] = _env(_legacy, _s)
    TH["robinhood"][_k] = _env("RH_" + _legacy, _r)


def th(chain, key):
    return TH.get(chain, TH["solana"])[key]


CHAINS = {
    "solana": {"label": "Solana", "short": "SOL", "gecko": "solana", "goplus": None},
    "robinhood": {"label": "Robinhood Chain", "short": "RH",
                  "gecko": os.getenv("ROBINHOOD_GECKO_NETWORK") or None, "goplus": "4663"},
}
ENABLED_CHAINS = [c for c in ENABLED_CHAINS if c in CHAINS] or ["solana"]

DS = _envs("DS_BASE", "https://api.dexscreener.com")
GECKO = _envs("GECKO_BASE", "https://api.geckoterminal.com/api/v2")
RUGCHECK = _envs("RUGCHECK_BASE", "https://api.rugcheck.xyz/v1")
GOPLUS = _envs("GOPLUS_BASE", "https://api.gopluslabs.io/api/v1")
TG_BASE = _envs("TG_BASE", "https://api.telegram.org")

MILESTONES = [2, 3, 5, 10, 20, 30, 50, 100, 200, 300, 500, 1000]
HZ = [("pk1h", 3600, "1H"), ("pk6h", 21600, "6H"), ("pk24h", 86400, "1D"),
      ("pk7d", 604800, "1W"), ("pk30d", 2592000, "1M"), ("pk1y", 31536000, "1Y")]
REFINE_AT = [600, 3600, 21600, 86400, 604800, 2592000, 31536000]
MAJORS = {"sol", "wsol", "usdc", "usdt", "eth", "weth", "btc", "wbtc", "bnb", "usd", "usd1", "dai", "jup", "bonk"}
SOL_DEAD = "11111111111111111111111111111111"

STARTED = time.time()
LAST_SCAN = {"ts": 0.0, "candidates": 0, "passed": 0, "rejects": {}}
LAST_TRACK = {"ts": 0.0, "n": 0}
STATE_LOCK = threading.Lock()


class _Redact(logging.Filter):
    def filter(self, rec):
        try:
            msg = rec.getMessage()
            if BOT_TOKEN in msg:
                rec.msg = msg.replace(BOT_TOKEN, "<token>")
                rec.args = ()
        except Exception:
            pass
        return True


logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
for _h in logging.getLogger().handlers:
    _h.addFilter(_Redact())
log = logging.getLogger("signalbot")
logging.getLogger("urllib3").setLevel(logging.WARNING)


# ---------- rate limiting + HTTP ----------
class Limiter:
    def __init__(self, per_min):
        self.gap = 60.0 / (per_min * LIMIT_SCALE)
        self.next = 0.0
        self.lock = threading.Lock()

    def wait(self):
        with self.lock:
            now = time.time()
            t = max(now, self.next)
            self.next = t + self.gap
        if t > now:
            time.sleep(t - now)


L_DS = Limiter(150)        # DexScreener allows ~300/min on token endpoints (60/min on profiles; we call those rarely)
L_DS_SLOW = Limiter(40)
L_GECKO = Limiter(14)      # GeckoTerminal public API ~30/min: scanner gets 14/min,
L_GECKO_BG = Limiter(10)   # background chart refinement gets 10/min, so neither starves the other
L_RC = Limiter(30)
L_GP = Limiter(30)

_tl = threading.local()


def sess():
    s = getattr(_tl, "s", None)
    if s is None:
        s = requests.Session()
        s.headers["User-Agent"] = "signal-bot/2.0"
        s.headers["Accept"] = "application/json"
        _tl.s = s
    return s


def get_json(url, timeout=15, lim=None):
    for attempt in (0, 1):
        if lim:
            lim.wait()
        try:
            r = sess().get(url, timeout=timeout)
            if r.status_code == 200:
                return r.json()
            if r.status_code == 429 and attempt == 0:
                try:
                    time.sleep(min(float(r.headers.get("Retry-After", 3)), 10))
                except ValueError:
                    time.sleep(3)
                continue
            log.warning("GET %s -> %s", url.split("?")[0][:120], r.status_code)
            return None
        except Exception as e:
            log.warning("GET %s failed: %s", url.split("?")[0][:120], e)
            return None
    return None


def tg(method, _timeout=20, **params):
    try:
        r = sess().post(f"{TG_BASE}/bot{BOT_TOKEN}/{method}", json=params, timeout=_timeout)
        return r.json()
    except Exception as e:
        log.warning("telegram %s failed: %s", method, str(e).replace(BOT_TOKEN, "<token>"))
        return {}


def _split(text, limit=3900):
    if len(text) <= limit:
        return [text]
    out, cur = [], ""
    for line in text.split("\n"):
        if len(cur) + len(line) + 1 > limit and cur:
            out.append(cur)
            cur = ""
        cur += line + "\n"
    if cur.strip():
        out.append(cur)
    return out


def send(text, reply_to=None, markup=None):
    """Send a message; returns the Telegram message_id of the first part (or None)."""
    mid = None
    for i, chunk in enumerate(_split(text)):
        params = dict(chat_id=CHAT_ID, text=chunk, parse_mode="HTML", disable_web_page_preview=True)
        if reply_to and i == 0:
            params.update(reply_to_message_id=reply_to, allow_sending_without_reply=True)
        if markup and i == 0:
            params["reply_markup"] = markup
        res = tg("sendMessage", **params)
        if res.get("ok") is False and res.get("error_code") == 429:
            time.sleep(min(float((res.get("parameters") or {}).get("retry_after", 5)), 30))
            res = tg("sendMessage", **params)
        if res.get("ok") is False and "parse entities" in str(res.get("description", "")):
            params.pop("parse_mode", None)
            params["text"] = re.sub(r"<[^>]+>", "", html.unescape(chunk))
            res = tg("sendMessage", **params)
        if res.get("ok") is False:
            log.warning("sendMessage failed: %s", res.get("description"))
        if i == 0 and res.get("ok"):
            mid = (res.get("result") or {}).get("message_id")
    return mid


# ---------- DB ----------
def db():
    c = sqlite3.connect(DB_PATH, timeout=30, check_same_thread=False)
    c.row_factory = sqlite3.Row
    try:
        c.execute("PRAGMA busy_timeout=30000")
        c.execute("PRAGMA journal_mode=WAL")       # readers and writers never block each other
    except sqlite3.Error:
        pass
    return c


def db_write(sql, params=()):
    """One short write transaction: open, write, commit, close. Never held across network calls."""
    c = db()
    try:
        c.execute(sql, params)
        c.commit()
    finally:
        c.close()


def db_rows(sql, params=()):
    c = db()
    try:
        return [dict(r) for r in c.execute(sql, params).fetchall()]
    finally:
        c.close()


def kv_get(k, default=None):
    rows = db_rows("SELECT v FROM kv WHERE k=?", (k,))
    return rows[0]["v"] if rows else default


def kv_set(k, v):
    db_write("INSERT OR REPLACE INTO kv VALUES(?,?)", (k, str(v)))


def db_insert(table, d, ignore=True):
    cols = list(d)
    db_write(f"INSERT OR {'IGNORE' if ignore else 'REPLACE'} INTO {table}(" + ",".join(cols) + ") VALUES("
             + ",".join("?" * len(cols)) + ")", [d[c] for c in cols])


def db_update(table, key_col, key, upd):
    if not upd:
        return
    cols = list(upd)
    db_write(f"UPDATE {table} SET " + ",".join(f"{c}=?" for c in cols) + f" WHERE {key_col}=?",
             [upd[c] for c in cols] + [key])


SIGNAL_COLS = [
    ("chain", "TEXT"), ("name", "TEXT"), ("mc_call", "REAL"), ("msg_id", "INTEGER"), ("age_call", "REAL"),
    ("peak", "REAL"), ("peak_ts", "REAL"), ("last_price", "REAL"), ("last_ts", "REAL"), ("last_mc", "REAL"),
    ("last_liq", "REAL"), ("min_price", "REAL"),
    ("pk1h", "REAL"), ("pk6h", "REAL"), ("pk24h", "REAL"), ("pk7d", "REAL"), ("pk30d", "REAL"), ("pk1y", "REAL"),
    ("milestone", "REAL DEFAULT 0"), ("warn_call", "INTEGER DEFAULT 0"), ("warn_peak", "INTEGER DEFAULT 0"),
    ("next_check", "REAL DEFAULT 0"), ("refine_i", "INTEGER DEFAULT 0"), ("miss", "INTEGER DEFAULT 0"),
    ("done", "INTEGER DEFAULT 0"), ("legacy", "INTEGER DEFAULT 0"), ("tag", "TEXT"),
    ("conv", "REAL"), ("tier", "TEXT"),
]


def init_db():
    c = db()
    c.execute("""CREATE TABLE IF NOT EXISTS signals(
        mint TEXT PRIMARY KEY, symbol TEXT, pair TEXT, ts REAL,
        price REAL, liq REAL, fdv REAL, score INTEGER,
        p1h REAL, p6h REAL, p24h REAL)""")
    c.execute("CREATE TABLE IF NOT EXISTS seen(mint TEXT PRIMARY KEY, ts REAL)")
    c.execute("CREATE TABLE IF NOT EXISTS kv(k TEXT PRIMARY KEY, v TEXT)")
    c.execute("""CREATE TABLE IF NOT EXISTS shadow(
        mint TEXT PRIMARY KEY, chain TEXT, symbol TEXT, pair TEXT, ts REAL, price REAL, mc REAL, liq REAL,
        reason TEXT, peak REAL, last_price REAL, last_ts REAL, next_check REAL DEFAULT 0, done INTEGER DEFAULT 0)""")
    c.execute("""CREATE TABLE IF NOT EXISTS trades(
        id INTEGER PRIMARY KEY AUTOINCREMENT, mint TEXT, chain TEXT, symbol TEXT, pair TEXT, open_ts REAL, entry REAL,
        qty0 REAL, qty REAL, cost REAL, proceeds REAL DEFAULT 0, conv REAL, tier TEXT, auto INTEGER DEFAULT 1,
        manual INTEGER DEFAULT 0, targets_done INTEGER DEFAULT 0, peak REAL, last_price REAL, last_liq REAL, liq0 REAL,
        status TEXT DEFAULT 'open', close_ts REAL, reason TEXT, msg_id INTEGER, miss INTEGER DEFAULT 0)""")
    c.execute("""CREATE TABLE IF NOT EXISTS fills(
        id INTEGER PRIMARY KEY AUTOINCREMENT, trade_id INTEGER, ts REAL, side TEXT, qty REAL, price REAL, usd REAL, reason TEXT)""")
    have = {r[1] for r in c.execute("PRAGMA table_info(signals)")}
    first_v2 = "peak" not in have
    for col, typ in SIGNAL_COLS:
        if col not in have:
            c.execute(f"ALTER TABLE signals ADD COLUMN {col} {typ}")
    c.commit()
    c.close()
    if kv_get("paper_cash") is None:
        kv_set("paper_cash", PAPER_START)
        kv_set("paper_start", PAPER_START)
    migrate_legacy()
    return first_v2


def migrate_legacy():
    """Old (v1) calls: give them a chain, market cap, and the best peak we can know from their old snapshots.
    They are marked legacy (no milestone messages for them) and get a real peak from chart candles shortly after."""
    rows = db_rows("SELECT * FROM signals WHERE peak IS NULL")
    now = time.time()
    c = db()
    try:
        for r in rows:
            p0 = r["price"] or 0
            snaps = [x for x in (p0, r.get("p1h"), r.get("p6h"), r.get("p24h")) if x and x > 0]
            peak = max(snaps) if snaps else p0
            vals = {"chain": r.get("chain") or "solana", "mc_call": r.get("mc_call") or r.get("fdv"),
                    "peak": peak, "peak_ts": r["ts"], "last_price": p0, "last_ts": r["ts"], "min_price": p0,
                    "legacy": 1, "next_check": 0, "refine_i": 0, "done": 1 if now - r["ts"] > 366 * 86400 else 0}
            for col, h, _ in HZ:
                age = now - r["ts"]
                vals[col] = max(p0, max([x for x, hh in ((r.get("p1h"), 3600), (r.get("p6h"), 21600), (r.get("p24h"), 86400))
                                         if x and x > 0 and hh <= h] or [0]))
            lvl = 0
            if p0 and peak:
                lvl = max([m for m in MILESTONES if m <= peak / p0] or [0])
            vals["milestone"] = lvl
            c.execute("UPDATE signals SET " + ",".join(f"{k}=?" for k in vals) + " WHERE mint=?",
                      list(vals.values()) + [r["mint"]])
        c.commit()
    finally:
        c.close()
    # rows from before the chain column existed but with a peak (shouldn't happen) get a default chain
    db_write("UPDATE signals SET chain='solana' WHERE chain IS NULL")


# ---------- small helpers ----------
def fmt_usd(n):
    n = n or 0
    if n >= 1e9:
        return f"${n/1e9:.2f}B"
    if n >= 1e6:
        return f"${n/1e6:.2f}M"
    if n >= 1e3:
        return f"${n/1e3:.1f}K"
    return f"${n:.0f}"


def fmt_x(x):
    if x >= 100:
        return f"{x:.0f}x"
    if x >= 10:
        return f"{x:.1f}x"
    return f"{x:.2f}x"


def fmt_price(p):
    if not p:
        return "?"
    if p >= 1:
        return f"${p:.2f}"
    return f"${p:.{max(2, 2 - int(math.floor(math.log10(p))) + 1)}f}"


def fmt_ago(sec):
    sec = max(0, int(sec))
    if sec < 3600:
        return f"{sec // 60}m"
    if sec < 86400:
        return f"{sec // 3600}h {(sec % 3600) // 60}m"
    return f"{sec // 86400}d {(sec % 86400) // 3600}h"


def norm_addr(chain, a):
    a = str(a or "")
    return a if chain == "solana" else a.lower()


def esc(s):
    return html.escape(str(s if s is not None else ""), quote=False)


def num(x, d=0.0):
    try:
        v = float(x)
        return v if v == v else d
    except (TypeError, ValueError):
        return d


def median(xs):
    xs = sorted(xs)
    if not xs:
        return 0
    n = len(xs)
    return xs[n // 2] if n % 2 else (xs[n // 2 - 1] + xs[n // 2]) / 2


# ---------- Data providers ----------
_gnet = {}          # chain -> (network id or None, checked_at)


def gecko_net(chain):
    """GeckoTerminal network id for a chain. Solana is fixed; Robinhood is auto-detected (env override)."""
    c = CHAINS[chain]
    if c["gecko"]:
        return c["gecko"]
    hit = _gnet.get(chain)
    if hit and (hit[0] or time.time() - hit[1] < 3600):
        return hit[0]
    found = None
    for page in range(1, 8):
        data = get_json(f"{GECKO}/networks?page={page}", lim=L_GECKO)
        items = (data or {}).get("data") or []
        for it in items:
            blob = (str(it.get("id", "")) + " " + str((it.get("attributes") or {}).get("name", ""))).lower()
            if "robinhood" in blob:
                found = it.get("id")
                break
        if found or not items:
            break
    _gnet[chain] = (found, time.time())
    if found:
        log.info("GeckoTerminal network for %s = %s", chain, found)
    return found


def fetch_pairs(chain, addrs):
    """Best (highest liquidity) pair per token address. DexScreener allows 30 addresses per call."""
    best = {}
    for i in range(0, len(addrs), 30):
        chunk = addrs[i:i + 30]
        data = get_json(f"{DS}/tokens/v1/{chain}/{','.join(chunk)}", lim=L_DS)
        if not isinstance(data, list):
            continue
        for p in data:
            if p.get("chainId") != chain:
                continue
            a = norm_addr(chain, (p.get("baseToken") or {}).get("address"))
            liq = num((p.get("liquidity") or {}).get("usd"))
            if a and (a not in best or liq > num((best[a].get("liquidity") or {}).get("usd"))):
                best[a] = p
    return best


_search_cache = {}


def search_pairs(q, ttl=300):
    """DexScreener name search; returns pairs on enabled chains (cached)."""
    q = q.strip().lower()
    hit = _search_cache.get(q)
    if hit and time.time() - hit[0] < ttl:
        return hit[1]
    data = get_json(f"{DS}/latest/dex/search?q={quote(q)}", lim=L_DS)
    pairs = [p for p in ((data or {}).get("pairs") or []) if p.get("chainId") in ENABLED_CHAINS]
    if data is not None:
        _search_cache[q] = (time.time(), pairs)
        if len(_search_cache) > 400:
            for k in sorted(_search_cache, key=lambda k: _search_cache[k][0])[:100]:
                _search_cache.pop(k, None)
    return pairs


def candidate_tokens():
    """(chain, address) pairs from DexScreener profiles/boosts and GeckoTerminal new/trending pools."""
    out = set()
    for path in ("/token-profiles/latest/v1", "/token-boosts/latest/v1", "/token-boosts/top/v1"):
        data = get_json(DS + path, lim=L_DS_SLOW)
        if isinstance(data, list):
            for t in data:
                if t.get("chainId") in ENABLED_CHAINS and t.get("tokenAddress"):
                    out.add((t["chainId"], norm_addr(t["chainId"], t["tokenAddress"])))
    for chain in ENABLED_CHAINS:
        net = gecko_net(chain)
        if not net:
            continue
        for path in ("/new_pools?page=1", "/trending_pools"):
            data = get_json(f"{GECKO}/networks/{net}{path}", lim=L_GECKO)
            for item in (data or {}).get("data") or []:
                tid = (((item.get("relationships") or {}).get("base_token") or {}).get("data") or {}).get("id", "")
                if tid.startswith(net + "_"):
                    out.add((chain, norm_addr(chain, tid.split("_", 1)[1])))
    return out


def gecko_buyers(chain, pair_addrs):
    """Unique buyers/sellers in the last hour per pair (GeckoTerminal). Missing = not in result."""
    net = gecko_net(chain)
    res = {}
    if not net:
        return res
    for i in range(0, len(pair_addrs), 30):
        chunk = pair_addrs[i:i + 30]
        data = get_json(f"{GECKO}/networks/{net}/pools/multi/{','.join(chunk)}", lim=L_GECKO)
        for it in (data or {}).get("data") or []:
            at = it.get("attributes") or {}
            h1 = (at.get("transactions") or {}).get("h1") or {}
            addr = str(at.get("address") or str(it.get("id", "")).split("_", 1)[-1])
            if h1.get("buyers") is not None:
                res[norm_addr(chain, addr)] = {"buyers": num(h1.get("buyers")), "sellers": num(h1.get("sellers")),
                                               "buys": num(h1.get("buys")), "sells": num(h1.get("sells"))}
    return res


def ohlcv(chain, pair, tf="minute", agg=5, limit=24, lim=None):
    """Candles newest-first: [ts, open, high, low, close, volume] in USD per base token."""
    net = gecko_net(chain)
    if not net:
        return None
    data = get_json(f"{GECKO}/networks/{net}/pools/{pair}/ohlcv/{tf}?aggregate={agg}&limit={limit}"
                    f"&currency=usd&token=base", lim=lim or L_GECKO)
    if not data:
        return None
    lst = (((data.get("data") or {}).get("attributes") or {}).get("ohlcv_list"))
    if not isinstance(lst, list):
        return None
    return [c for c in lst if isinstance(c, list) and len(c) >= 6]


# ---------- Security checks ----------
def rug_check(mint):
    """Solana (RugCheck). Returns (ok, notes, reason). Soft-passes with a note when RugCheck has no data."""
    data = get_json(f"{RUGCHECK}/tokens/{mint}/report", lim=L_RC)
    if not data:
        return True, ["⚪ RugCheck unavailable"], None
    notes, bad = [], None
    if data.get("rugged"):
        return False, ["🔴 RugCheck says RUGGED"], "rugged"
    for r in data.get("risks") or []:
        lvl = (r.get("level") or "").lower()
        if lvl == "danger" and not bad:
            bad = "rugcheck danger: " + str(r.get("name", ""))[:40]
        notes.append(f"{'🔴' if lvl == 'danger' else '🟡'} {esc(r.get('name', ''))}")
    notes = notes[:5]

    # mint / freeze authority must be renounced
    if data.get("mintAuthority"):
        bad = bad or "mint authority not renounced"
        notes.append("🔴 Mint authority NOT renounced")
    if data.get("freezeAuthority"):
        bad = bad or "freeze authority not renounced"
        notes.append("🔴 Freeze authority NOT renounced")
    if not data.get("mintAuthority") and not data.get("freezeAuthority"):
        notes.append("✅ Mint + freeze renounced")

    # LP burned/locked: only judge when the pool actually has an LP token (curve pools / Orca have none)
    pool_addrs, locks = set(), []
    for m in data.get("markets") or []:
        for k in ("pubkey", "liquidityA", "liquidityB", "mintLP"):
            if m.get(k):
                pool_addrs.add(m[k])
        lp = m.get("lp") or {}
        for k in ("lpLockedAddr", "lpMint"):
            if lp.get(k):
                pool_addrs.add(lp[k])
        if lp.get("lpMint") and lp.get("lpMint") != SOL_DEAD:
            locks.append(num(lp.get("lpLockedPct")))
    if locks:
        best = max(locks)
        need = th("solana", "min_lp_lock")
        if best < need:
            bad = bad or f"LP not burned/locked ({best:.0f}%)"
            notes.append(f"🔴 LP only {best:.0f}% burned/locked")
        else:
            notes.append(f"✅ LP {best:.0f}% burned/locked")
    else:
        notes.append("⚪ LP lock n/a (no LP token on this pool)")

    holders = data.get("topHolders") or []
    if not holders:
        notes.append("⚪ holder data unavailable")
        return bad is None, notes, bad
    real = [h for h in holders if h.get("address") not in pool_addrs and h.get("owner") not in pool_addrs]
    pcts = sorted((num(h.get("pct")) for h in real), reverse=True)
    top1, top10 = (pcts[0] if pcts else 0), sum(pcts[:10])
    notes.append(f"👥 Top holder {top1:.1f}% | Top10 {top10:.1f}%")
    if top1 > th("solana", "max_top_holder") or top10 > th("solana", "max_top10"):
        bad = bad or "holders too concentrated"
        notes.append("🔴 holders too concentrated")
    creator = data.get("creator")
    if creator:
        cp = sum(num(h.get("pct")) for h in holders if h.get("owner") == creator or h.get("address") == creator)
        if cp > th("solana", "max_creator"):
            bad = bad or f"creator holds {cp:.0f}%"
            notes.append(f"🔴 Creator holds {cp:.1f}%")
    ins = data.get("graphInsidersDetected")
    if ins:
        notes.append(f"🟡 {int(num(ins))} insider-linked wallets detected")
    return bad is None, notes, bad


def goplus_check(chain, addr):
    """EVM (GoPlus). Returns (ok, notes, reason). Fails closed when there is no data (unless RH_ALLOW_UNVERIFIED=1)."""
    cid = CHAINS[chain]["goplus"]
    data = get_json(f"{GOPLUS}/token_security/{cid}?contract_addresses={addr}", lim=L_GP)
    res = ((data or {}).get("result") or {})
    d = res.get(addr.lower()) or res.get(addr) or (next(iter(res.values())) if len(res) == 1 else None)
    if not data or (data.get("code") not in (1, "1")) or not d:
        if RH_ALLOW_UNVERIFIED:
            return True, ["⚪ GoPlus has no data on this token (UNVERIFIED)"], None
        return False, ["⚪ no security data"], "no security data (GoPlus)"
    notes, bad = [], None

    def flag(k):
        return str(d.get(k, "0")) == "1"

    checks = [("is_honeypot", "honeypot"), ("cannot_sell_all", "cannot sell all"), ("transfer_pausable", "transfers can be paused"),
              ("hidden_owner", "hidden owner"), ("can_take_back_ownership", "owner can reclaim"),
              ("slippage_modifiable", "tax can be changed"), ("is_blacklisted", "blacklist function"),
              ("is_mintable", "mintable")]
    for k, label in checks:
        if flag(k):
            bad = bad or label
            notes.append(f"🔴 {label}")
    mx = th(chain, "max_tax") / 100.0
    for k, label in (("buy_tax", "buy"), ("sell_tax", "sell")):
        v = d.get(k)
        if v not in (None, ""):
            t = num(v)
            if t > mx:
                bad = bad or f"{label} tax {t*100:.0f}%"
                notes.append(f"🔴 {label} tax {t*100:.0f}%")
    if not bad:
        notes.append("✅ GoPlus: no honeypot / tax / owner-power flags")
    if d.get("is_open_source") is not None and not flag("is_open_source"):
        notes.append("🟡 contract not verified")
    if flag("is_proxy"):
        notes.append("🟡 upgradeable proxy contract")
    notes.append("🟡 LP is usually unlocked on this chain, so size small")
    return bad is None, notes[:7], bad


def security_check(chain, addr):
    if chain == "solana":
        return rug_check(addr)
    return goplus_check(chain, addr)


# ---------- Features ----------
def feats(p):
    """Normalise a DexScreener pair into the numbers the filters use."""
    chain = p.get("chainId")
    b = p.get("baseToken") or {}
    addr = norm_addr(chain, b.get("address"))
    vol = p.get("volume") or {}
    tx = p.get("txns") or {}
    h1, m5 = tx.get("h1") or {}, tx.get("m5") or {}
    pc = p.get("priceChange") or {}
    created = p.get("pairCreatedAt")
    price = num(p.get("priceUsd"))
    fdv = num(p.get("fdv"))
    mc = num(p.get("marketCap")) or fdv
    sym = str(b.get("symbol") or "")
    return {
        "chain": chain, "addr": addr, "key": (chain, addr), "p": p, "sym": sym, "name": str(b.get("name") or ""),
        "nsym": re.sub(r"[^a-z0-9]", "", sym.lower()), "pair": p.get("pairAddress"), "price": price,
        "liq": num((p.get("liquidity") or {}).get("usd")), "fdv": fdv, "mc": mc,
        "vol1": num(vol.get("h1")), "vol6": num(vol.get("h6")), "vol24": num(vol.get("h24")),
        "buys": num(h1.get("buys")), "sells": num(h1.get("sells")),
        "b5": num(m5.get("buys")), "s5": num(m5.get("sells")),
        "m5": pc.get("m5"), "h1": pc.get("h1"), "h6": pc.get("h6"), "h24": pc.get("h24"),
        "created": created, "age_min": ((time.time() * 1000 - created) / 60000) if created else None,
        "socials": bool((p.get("info") or {}).get("socials")), "boosted": bool((p.get("boosts") or {}).get("active")),
    }


def strength(f):
    """How real a coin's market looks: liquidity-aware, so huge volume on tiny liquidity (wash) doesn't win."""
    liq = f["liq"]
    if liq <= 0:
        return 0.0
    v = max(f["vol24"], f["vol6"], f["vol1"])
    return math.sqrt(liq * min(v, 20 * liq))


def common_gates(f):
    """Rules for every coin. Returns a reason string or None."""
    ch = f["chain"]
    if f["nsym"] in MAJORS or not f["nsym"]:
        return "major/blank symbol"
    if f["price"] <= 0:
        return "no price"
    if f["age_min"] is None:
        return "no age"
    if f["mc"] and f["liq"] / f["mc"] < th(ch, "min_liq_mcap"):
        return f"liq/mcap {f['liq']/f['mc']*100:.1f}% too thin"
    return None


def eval_trend(f):
    """History-based filters. Returns (ok, score, reason)."""
    ch = f["chain"]
    g = common_gates(f)
    if g:
        return False, 0, g
    liq, vol1, buys, sells, fdv = f["liq"], f["vol1"], f["buys"], f["sells"], f["fdv"]
    age = f["age_min"]
    h1 = f["h1"] or 0
    if liq < th(ch, "min_liq"):
        return False, 0, "low liq"
    if vol1 < th(ch, "min_vol_h1"):
        return False, 0, "low volume"
    if age < th(ch, "min_age_min") or age > th(ch, "max_age_h") * 60:
        return False, 0, "age out of range"
    if buys < th(ch, "min_buys_h1"):
        return False, 0, "few buys"
    if sells and buys / sells < th(ch, "min_buy_sell"):
        return False, 0, "sell pressure"
    if fdv and fdv > th(ch, "max_fdv"):
        return False, 0, "fdv too high"
    if fdv and fdv < th(ch, "min_fdv"):
        return False, 0, "fdv too low"
    if h1 > th(ch, "max_h1"):
        return False, 0, "already pumped"
    if liq and vol1 / liq > 60:
        return False, 0, "wash-like volume (1h vol > 60x liquidity)"
    if (f["m5"] or 0) > 25 and h1 > 120:
        return False, 0, "vertical pump (chasing)"
    m5, h6, h24 = f["m5"], f["h6"], f["h24"]
    if m5 is not None and m5 < th(ch, "min_m5"):
        return False, 0, "dumping now (5m)"
    if f["h1"] is None or h1 < th(ch, "min_h1"):
        return False, 0, "not up on 1h"
    if h6 is not None and h6 < th(ch, "min_h6"):
        return False, 0, "down on 6h"
    if h24 is not None and h24 < th(ch, "min_h24"):
        return False, 0, "bled on 24h"
    if f["s5"] > f["b5"]:
        return False, 0, "more sells than buys (5m)"
    vol_accel = 1.0
    if age >= 120 and f["vol6"] > 0:
        avg_hr = f["vol6"] / min(6.0, age / 60)
        vol_accel = vol1 / avg_hr if avg_hr else 1.0
        if vol_accel < th(ch, "min_vol_accel"):
            return False, 0, "volume fading"
    s = min(25, int(vol1 / max(liq, 1) * 8))
    s += min(20, int((buys / max(sells, 1)) * 6))
    s += 10 if liq >= 25000 else 5
    s += 10 if liq >= 100000 else 0
    s += 10 if 5 <= h1 <= 100 else 0
    s += 10 if (m5 or 0) > 0 else 0
    s += 10 if vol_accel >= 1.5 else 0
    s += 5 if f["socials"] else 0
    s += 5 if f["boosted"] else 0
    return True, min(s, 100), None


def eval_early(f):
    """Lighter filters for coins flagged as a viral meme (new coins have no history). Caller adds the bonus."""
    ch = f["chain"]
    g = common_gates(f)
    if g:
        return False, 0, g
    liq, vol1, buys, sells, fdv = f["liq"], f["vol1"], f["buys"], f["sells"], f["fdv"]
    age, m5, h1 = f["age_min"], f["m5"], f["h1"] or 0
    if liq < th(ch, "e_min_liq"):
        return False, 0, "low liq"
    if vol1 < th(ch, "e_min_vol_h1"):
        return False, 0, "low volume"
    if age < th(ch, "e_min_age_min") or age > th(ch, "e_max_age_h") * 60:
        return False, 0, "age out of range"
    if buys < th(ch, "e_min_buys_h1"):
        return False, 0, "few buys"
    if sells and buys / sells < th(ch, "e_min_buy_sell"):
        return False, 0, "sell pressure"
    if fdv and fdv > th(ch, "max_fdv"):
        return False, 0, "fdv too high"
    if h1 > th(ch, "e_max_h1"):
        return False, 0, "already pumped"
    if liq and vol1 / liq > 80:
        return False, 0, "wash-like volume (1h vol > 80x liquidity)"
    if m5 is not None and m5 > th(ch, "e_max_m5"):
        return False, 0, "vertical 5m candle (chasing)"
    if m5 is not None and m5 < th(ch, "e_min_m5"):
        return False, 0, "dumping now (5m)"
    if f["s5"] > f["b5"] * 1.5 and f["s5"] >= 5:
        return False, 0, "heavy selling (5m)"
    s = min(25, int(vol1 / max(liq, 1) * 8))
    s += min(20, int((buys / max(sells, 1)) * 6))
    s += 10 if liq >= 15000 else 5
    s += 10 if (m5 or 0) > 0 else 0
    s += 5 if f["socials"] else 0
    s += 5 if f["boosted"] else 0
    return True, min(s, 75), None


def drawdown_pct(candles, price):
    """% the price is below the highest high in the candles (newest-first). None when no data."""
    highs = [num(c[2]) for c in candles or [] if num(c[2]) > 0]
    if not highs or price <= 0:
        return None
    return max(0.0, (1 - price / max(highs)) * 100)


# ---------- Name groups: the copycat / viral-meme logic ----------
def watch_words():
    try:
        return json.loads(kv_get("watch", "[]"))
    except Exception:
        return []


def set_watch(words):
    kv_set("watch", json.dumps(words))


def watch_match(f, words):
    toks = re.findall(r"[a-z0-9]+", f"{f['name']} {f['sym']}".lower())
    blob = f"{f['name']} {f['sym']}".lower()
    for w in words:
        w = w.lower().lstrip("$")
        if w and (f["nsym"] == w or w in toks or (len(w) >= 4 and w in blob)):
            return w
    return None


def name_context(f, index):
    """index: {nsym: {key: feats}}. Decide whether f's name is viral, and whether f is the strongest copy.
    Returns dict(viral, leader, copycat_of, n_fresh, elsewhere, ratio)."""
    members = index.get(f["nsym"], {})
    win = CLUSTER_WINDOW_HOURS * 60
    fresh = [m for m in members.values() if m["age_min"] is not None and m["age_min"] <= win]
    mine = strength(f)
    same_others = [m for k, m in members.items() if k != f["key"] and m["chain"] == f["chain"]]
    best_other = max(same_others, key=strength, default=None)
    bo = strength(best_other) if best_other else 0
    ratio = (mine / bo) if bo > 0 else 99.0
    leader = (best_other is None) or ratio >= CLUSTER_LEAD_RATIO
    elsewhere = [m for k, m in members.items() if m["chain"] != f["chain"] and strength(m) >= ELSEWHERE_STRENGTH]
    return {"viral": len(fresh) >= CLUSTER_MIN or bool(elsewhere), "leader": leader, "ratio": ratio,
            "copycat_of": best_other, "n_fresh": len(fresh), "elsewhere": elsewhere}


# ---------- Conviction: how good is this call? (0-100, then tier A/B/C) ----------
def history_adjust(score, mode, chain):
    """Once there are enough finished calls, nudge conviction toward what similar calls really did (max +/-6)."""
    rows = db_rows("SELECT price, peak, score, tag, chain FROM signals WHERE legacy=0 AND price>0 AND ts<? AND peak IS NOT NULL",
                   (time.time() - 24 * 3600,))
    if len(rows) < 30:
        return 0.0
    win = lambda r: (r["peak"] or r["price"]) / r["price"] >= WIN_X
    overall = sum(1 for r in rows if win(r)) / len(rows)
    sim = [r for r in rows if abs((r["score"] or 0) - score) <= 8 and (r["tag"] == "meme") == (mode == "meme")
           and (r["chain"] or "solana") == chain]
    if len(sim) < 12:
        return 0.0
    rate = sum(1 for r in sim if win(r)) / len(sim)
    return max(-6.0, min(6.0, (rate - overall) * 30))


def tier_for(conv):
    return "A" if conv >= TIER_A_CONV else "B" if conv >= TIER_B_CONV else "C"


def conviction(f, score, mode, ctx, b, notes, dd):
    """Combine everything we know into one 0-100 number. It is NOT a calibrated probability: /stats shows how
    each tier really performed, which is the only honest measure."""
    ch = f["chain"]
    c = 0.45 * score
    if b:
        c += min(10.0, max(0.0, (b["buyers"] / max(th(ch, "min_buyers_h1"), 1) - 1) * 5))
        ratio = b["buyers"] / max(b["sellers"], 1)
        c += 6 if ratio >= 2.5 else 3 if ratio >= 1.5 else 0
        per = f["buys"] / max(b["buyers"], 1)
        c -= 8 if per > 8 else 4 if per > 5 else 0            # few wallets doing many buys = bots / wash
    else:
        c -= 4
    txt = " ".join(notes)
    if "✅ Mint + freeze" in txt:
        c += 5
    if "✅ LP" in txt:
        c += 6
    if "✅ GoPlus" in txt:
        c += 8
    if "unavailable" in txt or "UNVERIFIED" in txt:
        c -= 8
    warn = sum(1 for n in notes if n.startswith("🟡") and "usually unlocked" not in n)
    c -= min(8, 2 * warn)
    lm = f["liq"] / f["mc"] if f["mc"] else 0
    c += 6 if lm >= 0.10 else 3 if lm >= 0.06 else 0
    lx = f["liq"] / max(th(ch, "min_liq"), 1)
    c += 8 if lx >= 10 else 5 if lx >= 5 else 2 if lx >= 2.5 else 0
    h1 = f["h1"] or 0
    c += 5 if 10 <= h1 <= 100 else 2 if 3 <= h1 < 10 else -5 if h1 > 200 else 0
    c += 3 if (f["m5"] or 0) > 0 else 0
    if dd is not None:
        c += 4 if dd <= 8 else 2 if dd <= 15 else -3 if dd > 22 else 0
    if mode == "meme":
        c += 4
        if ctx and ctx.get("elsewhere"):
            c += 8
        elif ctx and ctx.get("n_fresh", 0) >= CLUSTER_MIN and ctx.get("ratio", 0) >= 3:
            c += 5
    mc = f["mc"]
    if mc:
        c += -8 if mc < 60000 else 4 if 150000 <= mc <= 3000000 else -3 if mc > 15000000 else 0
    c += history_adjust(score, mode, ch)
    return int(max(0, min(100, round(c))))


# ---------- Alerts ----------
def links_for(f):
    chain, addr, pair = f["chain"], f["addr"], f["pair"]
    sym_q = quote("$" + f["sym"])
    out = [f"<a href='https://dexscreener.com/{chain}/{pair}'>DexScreener</a>"]
    if chain == "solana":
        out += [f"<a href='https://rugcheck.xyz/tokens/{addr}'>RugCheck</a>",
                f"<a href='https://birdeye.so/token/{addr}?chain=solana'>Birdeye</a>",
                f"<a href='https://jup.ag/swap/SOL-{addr}'>Jupiter</a>"]
    else:
        out += [f"<a href='https://gopluslabs.io/token-security/{CHAINS[chain]['goplus']}/{addr}'>GoPlus</a>"]
    x = (f"🔎 Really viral? <a href='https://x.com/search?q={sym_q}&amp;f=live'>X: ${esc(f['sym'])}</a> | "
         f"<a href='https://x.com/search?q={addr}&amp;f=live'>X: contract</a>")
    return " | ".join(out), x


def build_alert(f, score, notes, tag, buyers=None, conv=None):
    chain = f["chain"]
    pc = f["p"].get("priceChange") or {}
    age = f["age_min"]
    age_s = f"{age:.0f}m" if age < 120 else f"{age/60:.1f}h"
    lk, xl = links_for(f)
    bline = ""
    if buyers:
        bline = f"👤 Unique buyers 1h: {int(buyers['buyers'])} (sellers {int(buyers['sellers'])})\n"
    liqmc = f" ({f['liq']/f['mc']*100:.0f}% of MC)" if f["mc"] else ""
    return (
        f"{'🔥' if tag else '🚨'} <b>${esc(f['sym'])}</b> — {esc(f['name'])}  <i>[{CHAINS[chain]['label']}]</i>\n"
        f"Score: <b>{score}/100</b>  |  Conviction: <b>{conv}/100</b> ({('tier ' + tier_for(conv)) if conv >= PAPER_MIN_CONV else 'watch only'})  |  Age: {age_s}\n"
        + (f"{tag}\n" if tag else "") + "\n"
        f"💰 <b>Market cap at call: {fmt_usd(f['mc'])}</b>\n"
        f"💧 Liq: {fmt_usd(f['liq'])}{liqmc}\n"
        f"📈 Vol 1h: {fmt_usd(f['vol1'])}\n"
        f"🔁 1h txns: {int(f['buys'])} buys / {int(f['sells'])} sells\n"
        + bline +
        f"⏱ Change: 5m {pc.get('m5', 0)}% | 1h {pc.get('h1', 0)}% | 6h {pc.get('h6', 0)}%\n\n"
        + ("\n".join(notes) + "\n\n" if notes else "")
        + f"<code>{f['addr']}</code>\n\n{lk}\n{xl}\n"
        f"📡 I'll message you under this alert as it hits 2x, 3x, 5x, 10x…\n"
        f"⚠️ Signal only. DYOR."
    )


def alerts_last_hour():
    return db_rows("SELECT COUNT(*) AS n FROM signals WHERE ts > ?", (time.time() - 3600,))[0]["n"]


def shadow_add(f, reason):
    """Remember a coin we rejected so we can later see if the rejection was a mistake."""
    if not TRACK_MISSED or not f.get("price"):
        return
    ch = f["chain"]
    if f["liq"] < th(ch, "min_liq") or f["vol1"] < th(ch, "min_vol_h1") * 0.5:
        return
    if reason in ("major/blank symbol", "no price", "no age"):
        return
    n = db_rows("SELECT COUNT(*) AS n FROM shadow WHERE done=0")[0]["n"]
    if n >= SHADOW_MAX:
        return
    db_write("INSERT OR IGNORE INTO shadow(mint,chain,symbol,pair,ts,price,mc,liq,reason,peak,last_price,last_ts,next_check,done)"
             " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,0)",
             (f["addr"], ch, f["sym"], f["pair"], time.time(), f["price"], f["mc"], f["liq"], reason[:60],
              f["price"], f["price"], time.time(), time.time() + 120))


def hot_names():
    rows = db_rows("SELECT symbol FROM signals WHERE ts>? AND peak>=2*price AND price>0 "
                   "ORDER BY peak/price DESC LIMIT 5", (time.time() - 72 * 3600,))
    return [r["symbol"] for r in rows if r["symbol"]]


def _add_pair(store, p):
    chain = p.get("chainId")
    if chain not in ENABLED_CHAINS:
        return
    a = norm_addr(chain, (p.get("baseToken") or {}).get("address"))
    if not a:
        return
    k = (chain, a)
    if k not in store or num((p.get("liquidity") or {}).get("usd")) > num((store[k].get("liquidity") or {}).get("usd")):
        store[k] = p


COOLDOWN = {}      # (chain, addr) -> time before which we don't re-check (soft rejects)


def _bump(rej, reason):
    rej[reason] = rej.get(reason, 0) + 1


def scan_once():
    words = watch_words()
    cands = candidate_tokens()                         # network only, no DB held
    now = time.time()
    db_write("DELETE FROM seen WHERE ts < ?", (now - 6 * 3600,))
    seen = {r["mint"] for r in db_rows("SELECT mint FROM seen")}
    sent = {(r["chain"] or "solana", r["mint"]) for r in db_rows("SELECT chain, mint FROM signals")}

    by_chain = {}
    for chain, a in cands:
        if (chain, a) not in sent:
            by_chain.setdefault(chain, []).append(a)
    store = {}
    for chain, addrs in by_chain.items():
        for a, p in fetch_pairs(chain, addrs).items():
            store[(chain, a)] = p
    radar = list(dict.fromkeys(words + hot_names()))[:15]
    for w in radar:                                    # watch words + names of coins that already ran
        for p in search_pairs(w):
            _add_pair(store, p)

    allf = {k: feats(p) for k, p in store.items()}
    index = {}
    for k, f in allf.items():
        index.setdefault(f["nsym"], {})[k] = f

    # find clones of the strongest-looking new coins (same name, any chain) so the copycat logic has real data
    probe = sorted((f for k, f in allf.items() if k not in sent and f["nsym"] and f["nsym"] not in MAJORS
                    and f["liq"] >= th(f["chain"], "e_min_liq")), key=strength, reverse=True)[:15]
    for f in probe:
        for p in search_pairs(f["sym"]):
            _add_pair(store, p)
            g = feats(p)
            if g["nsym"] == f["nsym"] and g["addr"]:
                index.setdefault(g["nsym"], {})[g["key"]] = g

    rej, good = {}, []
    for k, f in allf.items():
        if k in sent or f["addr"] in seen or COOLDOWN.get(k, 0) > now:
            continue
        ch = f["chain"]
        ctx = name_context(f, index)
        if not ctx["leader"] and ctx["copycat_of"] is not None:
            r = f"copycat of a stronger ${ctx['copycat_of']['sym']}"
            _bump(rej, "copycat")
            shadow_add(f, r)
            continue
        w = watch_match(f, words)
        tag, score, min_score, mode = None, 0, th(ch, "min_score"), "trend"
        if w:
            tag = f"🔥 MEME MATCH: matches your watch word “{esc(w)}”"
        elif ctx["viral"]:
            parts = []
            if ctx["n_fresh"] >= CLUSTER_MIN:
                parts.append(f"{ctx['n_fresh']} coins named ${esc(f['sym'].upper())} launched in the last "
                             f"{CLUSTER_WINDOW_HOURS:g}h; this is the strongest ({min(ctx['ratio'], 99):.1f}x the next copy here)")
            if ctx["elsewhere"]:
                e = max(ctx["elsewhere"], key=strength)
                parts.append(f"same name is already big on {CHAINS[e['chain']]['label']} "
                             f"(liq {fmt_usd(e['liq'])}, vol24 {fmt_usd(e['vol24'])})")
            tag = "🔥 VIRAL MEME: " + "; ".join(parts) + ". Copycats are common: confirm the original on X."
        ok = False
        if tag:
            ok, score, why = eval_early(f)
            if ok:
                score = min(100, score + MEME_BONUS)
                min_score, mode = th(ch, "e_min_score"), "meme"
            else:
                tag = None
        if not tag:
            ok, score, why = eval_trend(f)
            min_score, mode = th(ch, "min_score"), "trend"
        if not ok:
            _bump(rej, why)
            shadow_add(f, why)
            continue
        if score < min_score:
            _bump(rej, "score too low")
            shadow_add(f, "score too low")
            continue
        good.append((score, f, tag, mode))
    good.sort(key=lambda x: x[0], reverse=True)
    LAST_SCAN.update(ts=time.time(), candidates=len(allf), passed=len(good), rejects=rej)

    # ---- phase 2: unique buyers, no-dump check, security; then alert (best first, hourly cap) ----
    buyers = {}
    for chain in ENABLED_CHAINS:
        prs = [f["pair"] for s, f, t, m in good if f["chain"] == chain and f["pair"]][:30]
        if prs:
            buyers.update({(chain, a): v for a, v in gecko_buyers(chain, prs).items()})
    for score, f, tag, mode in good:
        if alerts_last_hour() >= MAX_ALERTS_PER_HOUR:
            log.info("hourly alert cap reached (%s); %s waiting", MAX_ALERTS_PER_HOUR, len(good))
            break
        ch, key = f["chain"], f["key"]
        b = buyers.get((ch, norm_addr(ch, f["pair"])))
        if b is not None and b["buyers"] < th(ch, "min_buyers_h1"):
            COOLDOWN[key] = time.time() + 600
            shadow_add(f, "few unique buyers")
            log.info("%s rejected: only %s unique buyers", f["sym"], b["buyers"])
            continue
        if b is not None and b["buyers"] > 0 and f["buys"] / b["buyers"] > 12:
            COOLDOWN[key] = time.time() + 600
            shadow_add(f, "bot churn (few wallets)")
            log.info("%s rejected: %.0f buys per unique buyer", f["sym"], f["buys"] / b["buyers"])
            continue
        candles = ohlcv(ch, f["pair"], "minute", 5, 24)
        dd = drawdown_pct(candles, f["price"])
        if dd is not None and dd > th(ch, "max_drawdown"):
            COOLDOWN[key] = time.time() + 600
            shadow_add(f, "dumped from recent high")
            log.info("%s rejected: %.0f%% below 2h high", f["sym"], dd)
            continue
        sec_ok, notes, why = security_check(ch, f["addr"])
        db_write("INSERT OR REPLACE INTO seen VALUES(?,?)", (f["addr"], time.time()))
        if not sec_ok:
            shadow_add(f, why or "security")
            log.info("%s rejected by security: %s", f["sym"], why)
            continue
        if dd is not None and dd > th(ch, "max_drawdown") * 0.7:
            notes = notes + [f"🟡 {dd:.0f}% below its 2h high"]
        conv = conviction(f, score, mode, name_context(f, index), b, notes, dd)
        tier = tier_for(conv)
        t0 = time.time()
        pr = f["price"]
        row = dict(mint=f["addr"], symbol=f["sym"], pair=f["pair"], ts=t0, price=pr, liq=f["liq"], fdv=f["fdv"],
                   score=score, tag=mode, chain=ch, name=f["name"], mc_call=f["mc"], age_call=f["age_min"],
                   peak=pr, peak_ts=t0, last_price=pr, last_ts=t0, last_mc=f["mc"], last_liq=f["liq"], min_price=pr,
                   pk1h=pr, pk6h=pr, pk24h=pr, pk7d=pr, pk30d=pr, pk1y=pr, milestone=0, next_check=t0 + 60,
                   refine_i=0, legacy=0, done=0, conv=conv, tier=tier)
        db_insert("signals", row)
        mid = send(build_alert(f, score, notes, tag, b, conv), None)
        if mid:
            db_write("UPDATE signals SET msg_id=? WHERE mint=?", (mid, f["addr"]))
        log.info("signal sent: %s [%s] score=%s conv=%s mode=%s mc=%s", f["sym"], ch, score, conv, mode, fmt_usd(f["mc"]))
        if PAPER:
            try:
                tid, why = paper_open(dict(mint=f["addr"], symbol=f["sym"], pair=f["pair"], chain=ch), conv, tier,
                                      f["price"], f["liq"], reply_to=mid)
                if not tid:
                    log.info("paper: not trading %s (%s)", f["sym"], why)
            except Exception:
                log.exception("paper trade failed")


# ---------- Call tracking: ATH, milestones, warnings ----------
def next_gap(age):
    if age < 7200:
        return 60
    if age < 86400:
        return 300
    if age < 7 * 86400:
        return 1800
    if age < 30 * 86400:
        return 10800
    return 43200


def apply_tick(r, price, mc, liq, now):
    """Pure function. r = signal row (dict), price = live price. Returns (updates, events).
    events: (kind, data). Milestones fire on the CURRENT price crossing 2x/3x/5x/10x...; a jump from 2x to 6x
    sends one message for the highest level crossed (5x)."""
    upd, ev = {}, []
    p0 = r["price"]
    if not price or price <= 0 or not p0:
        return upd, ev
    age = now - r["ts"]
    if liq is not None and liq < 1000 and price > (r.get("last_price") or p0):
        return {"last_liq": liq, "last_ts": now}, []          # a price "rise" on near-zero liquidity is noise, not a pump
    last = r.get("last_price") or p0
    if price > 8 * last and liq is not None and (liq < 5000 or liq < 0.5 * (r.get("liq") or 0)):
        return {"last_liq": liq, "last_ts": now}, []          # sudden 8x jump on thin liquidity = bad print / junk pair
    peak = max(r.get("peak") or p0, p0)
    if price > peak:
        peak = price
        upd["peak"], upd["peak_ts"] = price, now
    for col, h, _ in HZ:
        if age <= h and price > (r.get(col) or 0):
            upd[col] = price
    upd["last_price"], upd["last_ts"] = price, now
    if mc:
        upd["last_mc"] = mc
    if liq is not None:
        upd["last_liq"] = liq
    mn = r.get("min_price")
    if mn is None or price < mn:
        upd["min_price"] = price
    upd["miss"] = 0
    now_x, peak_x = price / p0, peak / p0
    if r.get("legacy"):
        return upd, ev                                    # old calls: update numbers silently, no messages
    lvl = r.get("milestone") or 0
    hit = [m for m in MILESTONES if m <= now_x and m > lvl]
    if hit:
        upd["milestone"] = hit[-1]
        ev.append(("milestone", {"level": hit[-1], "now_x": now_x, "peak_x": peak_x}))
    if DROP_WARNINGS and age <= 7 * 86400:
        wp, wc = r.get("warn_peak") or 0, r.get("warn_call") or 0
        if peak_x >= 2 and price <= 0.25 * peak and wp < 2:
            upd["warn_peak"] = 2
            ev.append(("giveback", {"pct": 75, "now_x": now_x, "peak_x": peak_x}))
        elif peak_x >= 2 and price <= 0.5 * peak and wp < 1:
            upd["warn_peak"] = 1
            ev.append(("giveback", {"pct": 50, "now_x": now_x, "peak_x": peak_x}))
        elif peak_x < 2 and now_x <= 0.2 and wc < 2:
            upd["warn_call"] = 2
            ev.append(("drop", {"pct": 80, "now_x": now_x, "peak_x": peak_x}))
        elif peak_x < 2 and now_x <= 0.5 and wc < 1:
            upd["warn_call"] = 1
            ev.append(("drop", {"pct": 50, "now_x": now_x, "peak_x": peak_x}))
    return upd, ev


def event_text(r, kind, d, price, mc_now, now):
    p0, mc0 = r["price"], r.get("mc_call") or 0
    sym = esc(r["symbol"])
    chain = CHAINS.get(r.get("chain") or "solana", CHAINS["solana"])
    mc_of = (lambda pr: mc0 * pr / p0) if mc0 else (lambda pr: 0)
    mc_now = mc_now or mc_of(price)
    held = fmt_ago(now - r["ts"])
    link = f"<a href='https://dexscreener.com/{r.get('chain') or 'solana'}/{r['pair']}'>DexScreener</a>"
    if kind == "milestone":
        peak_mc = mc_of(d["peak_x"] * p0)
        return (f"🚀 <b>${sym} is up {fmt_x(d['now_x'])} since I called it</b>  <i>[{chain['label']}]</i>\n"
                f"Market cap: {fmt_usd(mc0)} → <b>{fmt_usd(mc_now)}</b>\n"
                f"Price: {fmt_price(p0)} → {fmt_price(price)}\n"
                f"ATH so far: {fmt_x(d['peak_x'])} ({fmt_usd(peak_mc)})  |  called {held} ago\n{link}")
    if kind == "giveback":
        peak_mc = mc_of(d["peak_x"] * p0)
        return (f"⚠️ <b>${sym} gave back {d['pct']}% from its peak</b>  <i>[{chain['label']}]</i>\n"
                f"Peak {fmt_x(d['peak_x'])} ({fmt_usd(peak_mc)}) → now {fmt_x(d['now_x'])} ({fmt_usd(mc_now)})\n"
                f"Called {held} ago. If you took profit, good. If still holding, watch it.\n{link}")
    return (f"📉 <b>${sym} is down {d['pct']}% since I called it</b>  <i>[{chain['label']}]</i>\n"
            f"Market cap: {fmt_usd(mc0)} → {fmt_usd(mc_now)}  ({fmt_x(d['now_x'])} of call price)\n"
            f"Called {held} ago.\n{link}")


def pair_numbers(p):
    f = feats(p)
    return f["price"], f["mc"], f["liq"]


def track_once(now=None):
    """Check every call that is due. Network first (no DB held), then one short write per call."""
    now = now or time.time()
    rows = db_rows("SELECT * FROM signals WHERE done=0 AND next_check<=? ORDER BY next_check LIMIT 150", (now,))
    otr = {t["mint"]: t for t in open_trades()}      # coins we hold in the paper wallet get checked every minute
    n = 0
    for chain in {r["chain"] or "solana" for r in rows}:
        mine = [r for r in rows if (r["chain"] or "solana") == chain]
        pairs = fetch_pairs(chain, [r["mint"] for r in mine])
        for r in mine:
            age = now - r["ts"]
            p = pairs.get(norm_addr(chain, r["mint"]))
            upd, events, price, mc, liq = {}, [], 0, 0, None
            if p:
                price, mc, liq = pair_numbers(p)
                if price > 0:
                    upd, events = apply_tick(r, price, mc, liq, now)
            else:
                upd["miss"] = (r.get("miss") or 0) + 1
                if r["mint"] in otr:
                    try:
                        paper_miss(otr[r["mint"]]["id"], now)
                    except Exception:
                        log.exception("paper miss handling failed")
            upd["next_check"] = now + (60 if r["mint"] in otr else next_gap(age))
            if age > 366 * 86400:
                upd["done"] = 1
            try:
                db_update("signals", "mint", r["mint"], upd)
            except Exception:
                log.exception("tracker write failed for %s", r["mint"])
                continue
            n += 1
            if r["mint"] in otr and price > 0:
                try:
                    paper_tick(otr[r["mint"]]["id"], price, liq, now)
                except Exception:
                    log.exception("paper tick failed")
            for kind, d in events:
                try:
                    send(event_text(r, kind, d, price, mc, now), reply_to=r.get("msg_id"))
                    log.info("update sent: %s %s %s", r["symbol"], kind, d.get("level", d.get("pct")))
                except Exception:
                    log.exception("update send failed")
    LAST_TRACK.update(ts=time.time(), n=n)
    return n


def sane_candles(candles, p0, call_ts):
    """Chart data is only trusted if it matches the price we saw at the call (same token side, same units),
    and a single wick can't invent a pump: a candle's high is capped at 1.5x its body (open/close)."""
    cs = sorted((c for c in candles if num(c[2]) > 0), key=lambda c: c[0])
    if not cs or not p0:
        return []
    before = [c for c in cs if c[0] <= call_ts]
    after = [c for c in cs if c[0] > call_ts]
    refs = []
    if before:
        refs.append(num(before[-1][4]))
    if after:
        refs.append(num(after[0][1]))
    if not any(v > 0 and p0 / 5 <= v <= p0 * 5 for v in refs):
        return []                                   # wrong orientation / wrong units / unrelated pool: ignore all of it
    out = []
    for c in cs:
        ts, o, h, lo, cl = num(c[0]), num(c[1]), num(c[2]), num(c[3]), num(c[4])
        body = max(o, cl)
        eff = min(h, body * 1.5) if body > 0 else 0
        out.append([ts, o, max(eff, body), lo, cl, c[5] if len(c) > 5 else 0])
    return out


def apply_candles(r, candles, now):
    """Fold chart candles (highs/lows after the call) into peak / horizon peaks / min price. Silent (no messages)."""
    upd = {}
    p0 = r["price"]
    candles = sane_candles(candles, p0, r["ts"])
    peak, pk_ts = r.get("peak") or p0, r.get("peak_ts") or r["ts"]
    mn = r.get("min_price") or p0
    hz = {col: (r.get(col) or p0) for col, _, _ in HZ}
    for c in candles:
        ts, hi, lo = num(c[0]), num(c[2]), num(c[3])
        if ts <= r["ts"] or hi <= 0:
            continue
        rel = ts - r["ts"]
        if hi > peak:
            peak, pk_ts = hi, ts
        if lo > 0 and lo < mn:
            mn = lo
        for col, h, _ in HZ:
            if rel < h and hi > hz[col]:
                hz[col] = hi
    if peak > (r.get("peak") or 0):
        upd["peak"], upd["peak_ts"] = peak, pk_ts
    if mn < (r.get("min_price") or p0):
        upd["min_price"] = mn
    for col, v in hz.items():
        if v > (r.get(col) or 0):
            upd[col] = v
    return upd


def recalc_peaks():
    """Reset every call's peak to what we can PROVE (tick-confirmed milestones / old snapshots / last price),
    then queue a fresh chart refinement under the sanity rules. Heals peaks polluted by bad chart data."""
    rows = db_rows("SELECT * FROM signals")
    now = time.time()
    for r in rows:
        p0 = r["price"] or 0
        if p0 <= 0:
            continue
        snaps = [x for x in (p0, r.get("last_price"), r.get("p1h"), r.get("p6h"), r.get("p24h")) if x and x > 0]
        base = max(snaps)
        if not r.get("legacy"):
            base = max(base, p0 * (r.get("milestone") or 0))
        pk_ts = r.get("peak_ts") or r["ts"]
        upd = {"peak": base, "peak_ts": pk_ts, "refine_i": 0, "min_price": min(r.get("min_price") or p0, p0)}
        for col, h, _ in HZ:
            upd[col] = base if (pk_ts - r["ts"]) < h else p0
        if r.get("legacy"):
            upd["milestone"] = max([m for m in MILESTONES if m <= base / p0] or [0])
        db_update("signals", "mint", r["mint"], upd)
    log.info("recalculated peaks for %s calls", len(rows))
    return len(rows)


def refine_one(r, now):
    """Pull real chart candles so spikes between our checks are not missed (and old calls get their true ATH)."""
    age = now - r["ts"]
    ch = r.get("chain") or "solana"
    cand = []
    if age <= 3.2 * 86400:
        c = ohlcv(ch, r["pair"], "minute", 5, 1000, lim=L_GECKO_BG)
        if c:
            cand += c
    if age <= 41 * 86400:
        c = ohlcv(ch, r["pair"], "hour", 1, 1000, lim=L_GECKO_BG)
        if c:
            cand += c
    else:
        c = ohlcv(ch, r["pair"], "day", 1, 400, lim=L_GECKO_BG)
        if c:
            cand += c
    return apply_candles(r, cand, now), bool(cand)


def refine_once(now=None, max_rows=3):
    now = now or time.time()
    rows = db_rows("SELECT * FROM signals WHERE done=0 ORDER BY refine_i, ts LIMIT 400")
    done = 0
    for r in rows:
        if done >= max_rows:
            break
        age = now - r["ts"]
        k = sum(1 for x in REFINE_AT if x <= age)
        if k <= (r.get("refine_i") or 0):
            continue
        try:
            upd, got = refine_one(r, now)
        except Exception:
            log.exception("refine failed for %s", r["symbol"])
            upd, got = {}, False
        upd["refine_i"] = k
        if r.get("legacy") and "peak" in upd:
            p0 = r["price"]
            upd["milestone"] = max([m for m in MILESTONES if m <= upd["peak"] / p0] or [0])
        db_update("signals", "mint", r["mint"], upd)
        done += 1
        if got and upd.get("peak"):
            log.info("refined %s: peak now %s", r["symbol"], fmt_x(upd["peak"] / r["price"]))
    return done


def track_shadow(now=None):
    now = now or time.time()
    rows = db_rows("SELECT * FROM shadow WHERE done=0 AND next_check<=? ORDER BY next_check LIMIT 120", (now,))
    for chain in {r["chain"] for r in rows}:
        mine = [r for r in rows if r["chain"] == chain]
        pairs = fetch_pairs(chain, [r["mint"] for r in mine])
        for r in mine:
            age = now - r["ts"]
            upd = {"next_check": now + (120 if age < 7200 else 600)}
            p = pairs.get(norm_addr(chain, r["mint"]))
            if p:
                price, _, _ = pair_numbers(p)
                if price > 0:
                    upd["last_price"], upd["last_ts"] = price, now
                    if price > (r["peak"] or 0):
                        upd["peak"] = price
            if age > 86400:
                upd["done"] = 1
            db_update("shadow", "mint", r["mint"], upd)


def tracker_loop():
    while True:
        try:
            track_once()
            refine_once()
            if TRACK_MISSED:
                track_shadow()
        except Exception:
            log.exception("tracker error")
        time.sleep(TRACK_EVERY_SEC)


# ---------- Paper (demo) wallet: virtual money, real prices ----------
PAPER_LOCK = threading.RLock()


def fmt_money(v):
    return f"{'+' if v >= 0 else '-'}${abs(v):,.2f}"


def db_insert_id(table, d):
    cols = list(d)
    c = db()
    try:
        cur = c.execute(f"INSERT INTO {table}(" + ",".join(cols) + ") VALUES(" + ",".join("?" * len(cols)) + ")",
                        [d[k] for k in cols])
        c.commit()
        return cur.lastrowid
    finally:
        c.close()


def p_cash():
    return num(kv_get("paper_cash", PAPER_START), PAPER_START)


def p_set_cash(v):
    kv_set("paper_cash", round(v, 6))


def pslip(usd, liq):
    """Fee + you-are-never-first lag + price impact (selling X into a pool of depth L moves price about 2X/L)."""
    return min(0.9, (PAPER_FEE_PCT + PAPER_LAG_PCT) / 100.0 + 2.0 * usd / max(liq or 1.0, 1.0))


def open_trades():
    return db_rows("SELECT * FROM trades WHERE status='open' ORDER BY open_ts")


def pos_value(t):
    return t["qty"] * (t.get("last_price") or t["entry"])


def equity():
    with PAPER_LOCK:
        return p_cash() + sum(pos_value(t) for t in open_trades())


def plan_text(tier):
    p = TIERS[tier]
    steps = ", ".join(f"{int(s * 100)}% at {x:g}x" for x, s in p["targets"])
    runner = int(round((1 - sum(s for _, s in p["targets"])) * 100))
    return f"sell {steps}; the last {runner}% rides a {p['trail']}% trailing stop. Stop-loss -{p['stop']}%"


def trade_buttons(tid, auto=True):
    return {"inline_keyboard": [
        [{"text": "Close 100%", "callback_data": f"c:{tid}:100"}, {"text": "Close 50%", "callback_data": f"c:{tid}:50"}],
        [{"text": "Auto-exit: ON ✅" if auto else "Auto-exit: OFF ⛔", "callback_data": f"a:{tid}:{0 if auto else 1}"}]]}


def paper_open(sig, conv, tier, price, liq, usd=None, manual=False, reply_to=None, now=None):
    """Open a virtual position. Returns (trade_id or None, message). Auto trades obey every gate; manual only the safety ones."""
    now = now or time.time()
    with PAPER_LOCK:
        if not manual:
            if not PAPER:
                return None, "paper trading is off"
            if conv < PAPER_MIN_CONV:
                return None, f"conviction {conv:.0f} below {PAPER_MIN_CONV:g}"
            n_day = db_rows("SELECT COUNT(*) AS n FROM trades WHERE open_ts>? AND manual=0", (now - 86400,))[0]["n"]
            if n_day >= PAPER_MAX_PER_DAY:
                return None, "daily trade limit reached"
        ot = open_trades()
        if any(t["mint"] == sig["mint"] for t in ot):
            return None, "already holding it"
        if not manual and len(ot) >= PAPER_MAX_OPEN:
            return None, "max open positions reached"
        if not price or price <= 0:
            return None, "no live price"
        eq = equity()
        cash = p_cash()
        if usd is None:
            usd = eq * TIERS[tier]["size"] / 100.0
        exp = sum(pos_value(t) for t in ot)
        room = eq * PAPER_MAX_EXPOSURE / 100.0 - exp
        usd = min(usd, cash, room if not manual else cash, (liq or 0) * PAPER_MAX_POOL_PCT / 100.0 if liq else usd)
        if usd < 5:
            return None, "position would be under $5 (not enough cash, room, or pool liquidity)"
        fp = price * (1 + pslip(usd, liq))
        qty = usd / fp
        p_set_cash(cash - usd)
        tid = db_insert_id("trades", dict(mint=sig["mint"], chain=sig.get("chain") or "solana", symbol=sig["symbol"], pair=sig["pair"],
                                          open_ts=now, entry=fp, qty0=qty, qty=qty, cost=usd, proceeds=0, conv=conv, tier=tier,
                                          auto=1, manual=1 if manual else 0, targets_done=0, peak=price, last_price=price,
                                          last_liq=liq, liq0=liq, status="open"))
        db_insert("fills", dict(trade_id=tid, ts=now, side="buy", qty=qty, price=fp, usd=usd, reason="manual" if manual else "signal"), ignore=False)
    eq_pct = usd / eq * 100 if eq else 0
    txt = (f"📝 <b>PAPER BUY ${esc(sig['symbol'])}</b>  <i>[{CHAINS[sig.get('chain') or 'solana']['label']}]</i>\n"
           f"Tier <b>{tier}</b> | conviction {conv:.0f} | {'manual' if manual else 'auto'}\n"
           f"Size: <b>${usd:,.2f}</b> ({eq_pct:.1f}% of wallet) at {fmt_price(fp)}  "
           f"(includes {pslip(usd, liq)*100:.1f}% fees/slippage)\n"
           f"Plan: {plan_text(tier)}.\n"
           f"Trade #{tid}. Use the buttons or /close {esc(sig['symbol'].lower())} to exit by hand.")
    mid = send(txt, reply_to=reply_to, markup=trade_buttons(tid, True))
    if mid:
        db_write("UPDATE trades SET msg_id=? WHERE id=?", (mid, tid))
    return tid, txt


def _sell(t, qty, price, liq, reason, now):
    """Execute one virtual sell on dict t (mutates qty/proceeds). Returns (proceeds, line)."""
    qty = min(qty, t["qty"])
    gross = qty * price
    fp = price * (1 - pslip(gross, liq if liq is not None else t.get("last_liq")))
    proceeds = qty * fp
    p_set_cash(p_cash() + proceeds)
    t["qty"] -= qty
    t["proceeds"] = (t.get("proceeds") or 0) + proceeds
    db_insert("fills", dict(trade_id=t["id"], ts=now, side="sell", qty=qty, price=fp, usd=proceeds, reason=reason), ignore=False)
    frac = qty / t["qty0"] * 100
    cost_part = t["cost"] * qty / t["qty0"]
    return proceeds, (f"{frac:.0f}% of the position at {fmt_x(price / t['entry'])} ({reason}): "
                      f"{fmt_money(proceeds - cost_part)} on that part")


def _finish(t, reason, now):
    pnl = (t.get("proceeds") or 0) - t["cost"]
    return pnl, (f"🏁 <b>PAPER CLOSED ${esc(t['symbol'])}</b> ({esc(reason)})\n"
                 f"Total result: <b>{fmt_money(pnl)}</b> ({pnl / t['cost'] * 100:+.0f}%) on ${t['cost']:,.2f} in, "
                 f"held {fmt_ago(now - t['open_ts'])}. Wallet now ${equity():,.2f}.")


def _persist(t, upd_extra, closing, reason, now):
    upd = {"qty": t["qty"], "proceeds": t["proceeds"]}
    upd.update(upd_extra)
    if closing:
        upd.update(status="closed", close_ts=now, reason=reason)
    db_update("trades", "id", t["id"], upd)


def paper_tick(tid, price, liq, now):
    """Apply the exit plan to one open position at the current price. Sends messages for any sells."""
    if not price or price <= 0:
        return
    with PAPER_LOCK:
        rows = db_rows("SELECT * FROM trades WHERE id=? AND status='open'", (tid,))
        if not rows:
            return
        t = rows[0]
        last = t.get("last_price") or price
        if price > 8 * last and liq is not None and (liq < 5000 or liq < 0.5 * (t.get("liq0") or 0)):
            db_update("trades", "id", tid, {"last_liq": liq})
            return                                           # bad print / junk pair: ignore this tick
        plan = TIERS.get(t["tier"], TIERS["C"])
        entry = t["entry"]
        peak = max(t.get("peak") or price, price)
        x, px = price / entry, peak / entry
        age_h = (now - t["open_ts"]) / 3600
        done = t["targets_done"]
        extra = {"last_price": price, "last_liq": liq if liq is not None else t.get("last_liq"), "peak": peak, "miss": 0}
        sells = []
        left = t["qty"]
        rug = liq is not None and (liq < 1000 or liq < 0.35 * (t.get("liq0") or 0))
        if rug:
            sells.append((left, "liquidity pulled"))
            left = 0
        elif t["auto"]:
            tg_ = plan["targets"]
            while done < len(tg_) and x >= tg_[done][0] and left > 1e-12:
                q = min(left, tg_[done][1] * t["qty0"])
                sells.append((q, f"target {tg_[done][0]:g}x"))
                left -= q
                done += 1
            if left > 1e-12:
                if done == 0:
                    stop = entry * (1 - plan["stop"] / 100.0)
                    if px >= 1.5:
                        stop = max(stop, entry)
                    label = "stop-loss" if stop < entry else "breakeven stop"
                else:
                    stop = max(peak * (1 - plan["trail"] / 100.0), entry)
                    label = "trailing stop"
                if price <= stop:
                    sells.append((left, label))
                    left = 0
                elif age_h >= PAPER_STALE_H and px < 1.25 and x < 1.1:
                    sells.append((left, "stale: no momentum"))
                    left = 0
                elif age_h >= PAPER_MAX_HOLD_H:
                    sells.append((left, "time limit"))
                    left = 0
        extra["targets_done"] = done
        if not sells:
            db_update("trades", "id", tid, extra)
            return
        lines, last_reason = [], ""
        for q, why in sells:
            _, line = _sell(t, q, price, liq, why, now)
            lines.append(line)
            last_reason = why
        closing = left <= 1e-12 or t["qty"] <= 1e-12
        _persist(t, extra, closing, last_reason, now)
        text = f"💰 <b>PAPER SELL ${esc(t['symbol'])}</b>\n" + "\n".join(lines)
        if closing:
            _, fin = _finish(t, last_reason, now)
            text += "\n" + fin
    send(text, reply_to=t.get("msg_id"))


def paper_miss(tid, now):
    """The pair vanished from DexScreener for ~10 minutes: assume the worst and close at 10% of the last price."""
    with PAPER_LOCK:
        rows = db_rows("SELECT * FROM trades WHERE id=? AND status='open'", (tid,))
        if not rows:
            return
        t = rows[0]
        m = (t.get("miss") or 0) + 1
        if m < 10:
            db_update("trades", "id", tid, {"miss": m})
            return
        _, line = _sell(t, t["qty"], (t.get("last_price") or t["entry"]) * 0.1, 1.0, "pair disappeared (assumed rug)", now)
        _persist(t, {}, True, "pair disappeared", now)
        _, fin = _finish(t, "pair disappeared (assumed rug)", now)
    send(f"💰 <b>PAPER SELL ${esc(t['symbol'])}</b>\n{line}\n{fin}", reply_to=t.get("msg_id"))


def live_price(chain, mint):
    p = fetch_pairs(chain, [mint]).get(norm_addr(chain, mint))
    if not p:
        return None, None
    f = feats(p)
    return f["price"], f["liq"]


def paper_close_manual(tid, pct, now=None):
    now = now or time.time()
    rows = db_rows("SELECT * FROM trades WHERE id=? AND status='open'", (tid,))
    if not rows:
        return "That position is already closed."
    t = rows[0]
    price, liq = live_price(t["chain"], t["mint"])
    note = ""
    if not price:
        price, liq = t.get("last_price") or t["entry"], t.get("last_liq")
        note = "\n⚠️ Couldn't fetch a live price, used the last known price."
    with PAPER_LOCK:
        rows = db_rows("SELECT * FROM trades WHERE id=? AND status='open'", (tid,))
        if not rows:
            return "That position is already closed."
        t = rows[0]
        q = t["qty"] if pct >= 99 else t["qty"] * pct / 100.0
        _, line = _sell(t, q, price, liq, "manual", now)
        closing = t["qty"] <= 1e-12
        _persist(t, {"last_price": price, "last_liq": liq, "peak": max(t.get("peak") or price, price)}, closing, "manual close", now)
        out = f"✋ <b>MANUAL SELL ${esc(t['symbol'])}</b>\n{line}"
        if closing:
            out += "\n" + _finish(t, "manual close", now)[1]
        else:
            out += f"\nStill holding {t['qty'] / t['qty0'] * 100:.0f}% of the original position."
    return out + note


def find_trade(arg):
    """arg = trade id, or a symbol. Returns an open trade dict or None."""
    arg = (arg or "").strip().lower().lstrip("$#")
    ot = open_trades()
    if arg.isdigit():
        return next((t for t in ot if t["id"] == int(arg)), None)
    m = [t for t in ot if t["symbol"].lower() == arg]
    return m[-1] if m else None


def wallet_text():
    with PAPER_LOCK:
        cash = p_cash()
        ot = open_trades()
        start = num(kv_get("paper_start", PAPER_START), PAPER_START)
    val = sum(pos_value(t) for t in ot)
    eq = cash + val
    closed = db_rows("SELECT * FROM trades WHERE status='closed'")
    real = sum((t["proceeds"] or 0) - t["cost"] for t in closed)
    wins = sum(1 for t in closed if (t["proceeds"] or 0) > t["cost"])
    L = ["👛 <b>Paper wallet</b> (virtual money, real prices)",
         f"Total value: <b>${eq:,.2f}</b>  ({fmt_money(eq - start)}, {(eq / start - 1) * 100:+.1f}% vs ${start:,.0f} start)",
         f"Cash: ${cash:,.2f} | Open positions: ${val:,.2f} ({len(ot)})",
         f"Closed trades: {len(closed)} | wins {wins} ({wins / len(closed) * 100:.0f}%) | realized {fmt_money(real)}" if closed
         else "Closed trades: none yet",
         f"\nAuto-trading: {'ON' if PAPER else 'OFF'} — only calls with conviction {PAPER_MIN_CONV:g}+ "
         f"(max {PAPER_MAX_PER_DAY}/day, {PAPER_MAX_OPEN} open, {PAPER_MAX_EXPOSURE:g}% of wallet at risk)",
         "Size by tier: " + ", ".join(f"{k} {v['size']}%" for k, v in TIERS.items()),
         "Commands: /positions /close /buy /auto /pnl /trades /resetwallet"]
    return "\n".join(L)


def positions_text():
    ot = open_trades()
    if not ot:
        return "No open paper positions."
    L = [f"📂 <b>Open paper positions</b> ({len(ot)})\n"]
    for t in ot:
        last = t.get("last_price") or t["entry"]
        x = last / t["entry"]
        val = pos_value(t)
        got = (t["proceeds"] or 0)
        L.append(f"#{t['id']} <b>${esc(t['symbol'])}</b> [{t['tier']} {t['conv']:.0f}] {fmt_x(x)} now | "
                 f"peak {fmt_x((t.get('peak') or last) / t['entry'])} | worth ${val:,.2f}"
                 + (f" + ${got:,.2f} banked" if got else "") + f" | {fmt_ago(time.time() - t['open_ts'])}"
                 f"{'' if t['auto'] else ' | AUTO OFF'}\n   close: /close {esc(t['symbol'].lower())}  or  /close {t['id']} 50")
    return "\n".join(L)


def trades_text(n=10):
    rows = db_rows("SELECT * FROM trades WHERE status='closed' ORDER BY close_ts DESC LIMIT ?", (n,))
    if not rows:
        return "No closed paper trades yet."
    L = [f"🧾 <b>Last {len(rows)} closed trades</b>\n"]
    for t in rows:
        pnl = (t["proceeds"] or 0) - t["cost"]
        L.append(f"{'✅' if pnl > 0 else '❌'} <b>${esc(t['symbol'])}</b> [{t['tier']}] {fmt_money(pnl)} ({pnl / t['cost'] * 100:+.0f}%) "
                 f"in {fmt_ago(t['close_ts'] - t['open_ts'])} — {esc(t['reason'] or '')}")
    return "\n".join(L)


def pnl_text(now=None):
    now = now or time.time()
    closed = db_rows("SELECT * FROM trades WHERE status='closed'")
    ot = open_trades()
    L = ["📈 <b>Paper P/L</b> (closed trades)\n"]
    for lab, h in (("Last 24h", 86400), ("Last 7d", 604800), ("Last 30d", 2592000), ("All time", 1e12)):
        rs = [t for t in closed if now - (t["close_ts"] or 0) <= h]
        if not rs:
            L.append(f"{lab}: no closed trades")
            continue
        pn = [(t["proceeds"] or 0) - t["cost"] for t in rs]
        w = sum(1 for p in pn if p > 0)
        L.append(f"{lab}: {len(rs)} trades | {w} won ({w / len(rs) * 100:.0f}%) | total <b>{fmt_money(sum(pn))}</b> | "
                 f"avg {fmt_money(sum(pn) / len(pn))} | best {fmt_money(max(pn))} | worst {fmt_money(min(pn))}")
    for tier in ("A", "B", "C"):
        rs = [t for t in closed if t["tier"] == tier]
        if rs:
            pn = [(t["proceeds"] or 0) - t["cost"] for t in rs]
            L.append(f"Tier {tier}: {len(rs)} trades, {sum(1 for p in pn if p > 0) / len(rs) * 100:.0f}% won, {fmt_money(sum(pn))}")
    if ot:
        unreal = sum(pos_value(t) + (t["proceeds"] or 0) - t["cost"] for t in ot)
        L.append(f"\nOpen now ({len(ot)}): {fmt_money(unreal)} unrealized (incl. banked profits)")
    L.append("\nPaper results are always better than real ones (others buy before you, sells can fail). Trust it only if it stays profitable over 50+ trades.")
    return "\n".join(L)


def paper_buy_manual(arg, usd=None):
    """/buy SYMBOL [usd]: open a position in a coin the bot has called."""
    arg = (arg or "").strip().lower().lstrip("$")
    rows = db_rows("SELECT * FROM signals WHERE lower(symbol)=? AND price>0 ORDER BY ts DESC LIMIT 1", (arg,))
    if not rows:
        return "I can only buy coins I've called. Check /calls for the symbol."
    s = rows[0]
    price, liq = live_price(s.get("chain") or "solana", s["mint"])
    if not price:
        return "Couldn't get a live price for it right now."
    conv = s.get("conv") or 60
    tier = s.get("tier") or "C"
    tid, msg = paper_open(s, conv, tier, price, liq, usd=usd, manual=True)
    return None if tid else f"Not opened: {msg}"


def paper_reset(amount):
    with PAPER_LOCK:
        db_write("DELETE FROM trades")
        db_write("DELETE FROM fills")
        p_set_cash(amount)
        kv_set("paper_start", amount)


# ---------- Stats ----------
PERIODS = {"1h": 3600, "6h": 21600, "1d": 86400, "24h": 86400, "day": 86400, "7d": 604800, "1w": 604800,
           "week": 604800, "30d": 2592000, "1m": 2592000, "month": 2592000, "1y": 31536000, "year": 31536000}
PERIOD_LABEL = {3600: "1H", 21600: "6H", 86400: "1D", 604800: "1W", 2592000: "1M", 31536000: "1Y"}


def parse_args(parts):
    a = {"chain": None, "mode": None, "period": None, "n": None}
    for w in parts:
        w = w.strip().lower()
        if w in ("sol", "solana"):
            a["chain"] = "solana"
        elif w in ("rh", "robinhood", "robin"):
            a["chain"] = "robinhood"
        elif w in ("meme", "trend"):
            a["mode"] = w
        elif w in PERIODS:
            a["period"] = PERIODS[w]
        elif w.isdigit():
            a["n"] = int(w)
    return a


def load_calls(a=None, now=None):
    now = now or time.time()
    a = a or {}
    rows = db_rows("SELECT * FROM signals WHERE price>0 ORDER BY ts DESC")
    out = []
    for r in rows:
        r["chain"] = r.get("chain") or "solana"
        if a.get("chain") and r["chain"] != a["chain"]:
            continue
        if a.get("mode") and (r.get("tag") == "meme") != (a["mode"] == "meme"):
            continue
        if a.get("period") and now - r["ts"] > a["period"]:
            continue
        r["x"] = max(r.get("peak") or r["price"], r["price"]) / r["price"]
        lp = r.get("last_price") or r["price"]
        r["now_x"] = lp / r["price"]
        out.append(r)
    return out


def summarize(rows):
    n = len(rows)
    if not n:
        return {"n": 0, "wins": 0, "pct": 0, "med": 0, "best": 0}
    w = sum(1 for r in rows if r["x"] >= WIN_X)
    return {"n": n, "wins": w, "pct": w / n * 100, "med": median([r["x"] for r in rows]),
            "best": max(r["x"] for r in rows)}


def pct_line(label, s):
    if not s["n"]:
        return f"<b>{label}</b>: no calls"
    return (f"<b>{label}</b>: {s['wins']}/{s['n']} = <b>{s['pct']:.0f}%</b> won | median peak {fmt_x(s['med'])} | "
            f"best {fmt_x(s['best'])}")


def stats_text(a=None, now=None):
    now = now or time.time()
    a = a or {}
    rows = load_calls({k: v for k, v in a.items() if k != "period"}, now)
    if not rows:
        return "No calls yet for that filter."
    title = "📊 <b>Call performance</b>"
    if a.get("chain"):
        title += f" — {CHAINS[a['chain']]['label']}"
    if a.get("mode"):
        title += f" — {a['mode']} mode"
    L = [title, f"A call WINS if it hit {WIN_X:g}x or more at ANY point after I called it (ATH, not a single snapshot).", ""]
    s = summarize(rows)
    L.append(f"Total: {s['n']} calls | {s['wins']} won = <b>{s['pct']:.0f}%</b> | median peak {fmt_x(s['med'])} | "
             f"best {fmt_x(s['best'])}")
    L.append("\n<b>⏱ Win rate by speed</b> (hit the target within X of the call; only calls at least that old)")
    for col, h, lab in HZ:
        mature = [r for r in rows if now - r["ts"] >= h]
        if not mature:
            L.append(f"{lab}: not enough time has passed yet")
            continue
        w = sum(1 for r in mature if max(r.get(col) or r["price"], r["price"]) / r["price"] >= WIN_X)
        L.append(f"{lab}: {w}/{len(mature)} = <b>{w/len(mature)*100:.0f}%</b>")
    L.append("\n<b>📅 Win rate by when I called</b> (peak so far; newest calls are still maturing)")
    for h in (3600, 21600, 86400, 604800, 2592000, 31536000):
        L.append(pct_line("Last " + PERIOD_LABEL[h], summarize([r for r in rows if now - r["ts"] <= h])))
    L.append("\n<b>🚀 How far calls ran</b> (ever reached)")
    parts = []
    for m in (1.5, 2, 3, 5, 10, 20):
        c = sum(1 for r in rows if r["x"] >= m)
        parts.append(f"{m:g}x: {c/len(rows)*100:.0f}%")
    L.append(" | ".join(parts))
    above = sum(1 for r in rows if r["now_x"] >= 1)
    rugged = sum(1 for r in rows if r["now_x"] <= 0.2 or ((r.get("last_liq") or 1e9) < 1000 and now - r["ts"] > 3600))
    L.append(f"\nRight now: {above/len(rows)*100:.0f}% are above their call price | {rugged/len(rows)*100:.0f}% are down 80%+ or dead")
    L.append("\n<b>By conviction tier</b> (does a higher conviction really win more?)")
    for lab, lo, hi in (("A (90+)", TIER_A_CONV, 101), ("B (82-89)", TIER_B_CONV, TIER_A_CONV), ("C (75-81)", PAPER_MIN_CONV, TIER_B_CONV),
                        ("under 75", -1, PAPER_MIN_CONV)):
        sub = [r for r in rows if r.get("conv") is not None and lo <= r["conv"] < hi]
        if sub:
            L.append(pct_line(lab, summarize(sub)))
    if not any(r.get("conv") is not None for r in rows):
        L.append("no scored calls yet (older calls have no conviction)")
    if not a.get("chain"):
        L.append("\n<b>By chain</b>")
        for ch in ENABLED_CHAINS:
            sub = [r for r in rows if r["chain"] == ch]
            if sub:
                L.append(pct_line(CHAINS[ch]["label"], summarize(sub)))
    if not a.get("mode"):
        L.append("\n<b>By mode</b>")
        for lab, sub in (("🔥 Meme", [r for r in rows if r.get("tag") == "meme"]),
                         ("📈 Trend", [r for r in rows if r.get("tag") != "meme"])):
            if sub:
                L.append(pct_line(lab, summarize(sub)))
    L.append("\nTip: /stats sol, /stats rh, /stats meme, /stats 7d. Peaks are chart highs, so real exits are lower. "
             "Judge by the win rate AND the median.")
    return "\n".join(L)


def calls_text(a=None, now=None):
    now = now or time.time()
    a = a or {}
    rows = load_calls(a, now)[: a.get("n") or 12]
    if not rows:
        return "No calls yet."
    L = [f"🕒 <b>Last {len(rows)} calls</b> (market cap at call → ATH)\n"]
    for r in rows:
        mc0 = r.get("mc_call") or 0
        L.append(f"{'🔥' if r.get('tag') == 'meme' else '📈'} <b>${esc(r['symbol'])}</b> "
                 f"[{CHAINS[r['chain']]['short']}]{(' ' + (r.get('tier') or '') + str(int(r['conv']))) if r.get('conv') is not None else ''} "
                 f"{fmt_ago(now - r['ts'])} ago\n"
                 f"   MC {fmt_usd(mc0)} → ATH {fmt_usd(mc0 * r['x'])} (<b>{fmt_x(r['x'])}</b>) | now {fmt_x(r['now_x'])}")
    return "\n".join(L)


def best_text(a=None, now=None):
    now = now or time.time()
    rows = sorted(load_calls(a or {}, now), key=lambda r: r["x"], reverse=True)[:10]
    if not rows:
        return "No calls yet."
    L = ["🏆 <b>Best calls</b> (by ATH)\n"]
    for i, r in enumerate(rows, 1):
        mc0 = r.get("mc_call") or 0
        L.append(f"{i}. <b>${esc(r['symbol'])}</b> [{CHAINS[r['chain']]['short']}] {fmt_x(r['x'])}  "
                 f"MC {fmt_usd(mc0)} → {fmt_usd(mc0 * r['x'])}  ({fmt_ago(now - r['ts'])} ago)")
    return "\n".join(L)


def insights_text(a=None, now=None):
    rows = load_calls(a or {}, now)
    if len(rows) < 5:
        return "Not enough calls yet for insights (need at least 5)."
    L = ["🧠 <b>What works</b> (win = {:g}x or more at any point; buckets with 3+ calls)\n".format(WIN_X)]

    def bucket(title, fn, order):
        groups = {}
        for r in rows:
            k = fn(r)
            if k is not None:
                groups.setdefault(k, []).append(r)
        lines = []
        for k in order:
            g = groups.get(k)
            if g and len(g) >= 3:
                s = summarize(g)
                lines.append(f"  {k}: {s['wins']}/{s['n']} = {s['pct']:.0f}% | median {fmt_x(s['med'])}")
        if lines:
            L.append(f"<b>{title}</b>")
            L.extend(lines)

    bucket("Score", lambda r: "under 60" if (r["score"] or 0) < 60 else "60-69" if r["score"] < 70 else "70-79" if r["score"] < 80 else "80+",
           ["under 60", "60-69", "70-79", "80+"])
    bucket("Liquidity at call", lambda r: "under $20K" if (r["liq"] or 0) < 2e4 else "$20-50K" if r["liq"] < 5e4
           else "$50-150K" if r["liq"] < 1.5e5 else "$150K+", ["under $20K", "$20-50K", "$50-150K", "$150K+"])
    bucket("Market cap at call", lambda r: None if not r.get("mc_call") else "under $100K" if r["mc_call"] < 1e5
           else "$100-500K" if r["mc_call"] < 5e5 else "$0.5-2M" if r["mc_call"] < 2e6 else "$2M+",
           ["under $100K", "$100-500K", "$0.5-2M", "$2M+"])
    bucket("Coin age at call", lambda r: None if r.get("age_call") is None else "under 30m" if r["age_call"] < 30
           else "30m-2h" if r["age_call"] < 120 else "2-12h" if r["age_call"] < 720 else "12h+",
           ["under 30m", "30m-2h", "2-12h", "12h+"])
    bucket("Conviction", lambda r: None if r.get("conv") is None else "under 60" if r["conv"] < 60 else "60-69" if r["conv"] < 70
           else "70-79" if r["conv"] < 80 else "80-89" if r["conv"] < 90 else "90+", ["under 60", "60-69", "70-79", "80-89", "90+"])
    bucket("Mode", lambda r: "meme" if r.get("tag") == "meme" else "trend", ["meme", "trend"])
    bucket("Chain", lambda r: CHAINS[r["chain"]]["label"], [CHAINS[c]["label"] for c in CHAINS])
    if len(L) == 1:
        return "Not enough calls per bucket yet (need 3+). Check back after more calls."
    L.append("\nUnder ~30 calls these are hints, not proof. Use them to tighten MIN_SCORE / liquidity.")
    return "\n".join(L)


def missed_text(now=None):
    now = now or time.time()
    rows = db_rows("SELECT * FROM shadow WHERE price>0")
    called = {(r["chain"] or "solana", r["mint"]) for r in db_rows("SELECT chain, mint FROM signals")}
    rows = [r for r in rows if (r["chain"], r["mint"]) not in called]
    if not rows:
        return "No rejected coins tracked yet (this fills in as the bot rejects coins)."
    for r in rows:
        r["x"] = max(r["peak"] or r["price"], r["price"]) / r["price"]
    L = [f"🔍 <b>Missed runners</b> — coins the bot REJECTED, tracked for 24h ({len(rows)} so far)\n"]
    by = {}
    for r in rows:
        by.setdefault(r["reason"], []).append(r)
    L.append("<b>By rejection reason</b> (a high % means that filter may be too strict)")
    for reason, g in sorted(by.items(), key=lambda kv: -len(kv[1]))[:10]:
        w = sum(1 for r in g if r["x"] >= WIN_X)
        L.append(f"  {esc(reason)}: {len(g)} rejected, {w} hit {WIN_X:g}x ({w/len(g)*100:.0f}%)")
    top = sorted((r for r in rows if r["x"] >= 3), key=lambda r: r["x"], reverse=True)[:8]
    if top:
        L.append("\n<b>Biggest ones I skipped</b>")
        for r in top:
            L.append(f"  ${esc(r['symbol'])} [{CHAINS[r['chain']]['short']}] {fmt_x(r['x'])} — skipped for: {esc(r['reason'])} "
                     f"(MC {fmt_usd(r['mc'])})")
    else:
        L.append("\nNo skipped coin has reached 3x yet.")
    called_rows = load_calls({}, now)
    if called_rows:
        s = summarize(called_rows)
        L.append(f"\nFor comparison, my actual calls: {s['pct']:.0f}% reached {WIN_X:g}x.")
    return "\n".join(L)


def status_text():
    now = time.time()
    up = (now - STARTED) / 3600
    ago = now - LAST_SCAN["ts"] if LAST_SCAN["ts"] else None
    act = db_rows("SELECT COUNT(*) AS n FROM signals WHERE done=0")[0]["n"]
    tot = db_rows("SELECT COUNT(*) AS n FROM signals")[0]["n"]
    sh = db_rows("SELECT COUNT(*) AS n FROM shadow WHERE done=0")[0]["n"] if TRACK_MISSED else 0
    rej = sorted(LAST_SCAN["rejects"].items(), key=lambda kv: -kv[1])[:5]
    tr = now - LAST_TRACK["ts"] if LAST_TRACK["ts"] else None
    gn = {c: (CHAINS[c]["gecko"] or _gnet.get(c, (None,))[0]) for c in ENABLED_CHAINS}
    gtxt = ", ".join(c + "=" + str(v or "?") for c, v in gn.items())
    return ("🟢 Bot v" + VERSION + " is running\n"
            f"Uptime: {up:.1f}h | Chains: {', '.join(CHAINS[c]['label'] for c in ENABLED_CHAINS)}\n"
            f"Last scan: {f'{ago:.0f}s ago' if ago is not None else 'not yet'} "
            f"({LAST_SCAN['candidates']} coins looked at, {LAST_SCAN['passed']} passed filters)\n"
            f"Top rejection reasons: {', '.join(f'{esc(k)} {v}' for k, v in rej) or 'n/a'}\n"
            f"Tracker: {f'{tr:.0f}s ago' if tr is not None else 'not yet'} | calls total {tot}, still tracked {act}"
            + (f" | missed-coin tracking {sh}" if TRACK_MISSED else "") + "\n"
            f"GeckoTerminal networks: {gtxt}\n"
            f"Paper wallet: {'ON' if PAPER else 'OFF'}, ${equity():,.0f}, {len(open_trades())} open (min conviction {PAPER_MIN_CONV:g})\n"
            f"Alerts in last hour: {alerts_last_hour()}/{MAX_ALERTS_PER_HOUR}\n"
            f"Watching: {', '.join(watch_words()) or 'nothing'}")


def config_text():
    keys = ["min_liq", "min_vol_h1", "min_buys_h1", "min_buyers_h1", "min_liq_mcap", "max_drawdown", "min_fdv", "max_fdv",
            "e_min_liq", "e_max_age_h", "min_score", "e_min_score", "min_lp_lock", "max_tax"]
    L = ["⚙️ <b>Current settings</b> (change with Railway variables)\n"]
    for c in ENABLED_CHAINS:
        L.append(f"<b>{CHAINS[c]['label']}</b>: " + ", ".join(f"{k}={th(c, k):g}" for k in keys))
    L.append(f"\nCLUSTER_MIN={CLUSTER_MIN}, CLUSTER_WINDOW_HOURS={CLUSTER_WINDOW_HOURS:g}, ELSEWHERE_STRENGTH={ELSEWHERE_STRENGTH:g}, "
             f"WIN_X={WIN_X:g}, MAX_ALERTS_PER_HOUR={MAX_ALERTS_PER_HOUR}, DROP_WARNINGS={DROP_WARNINGS}, "
             f"TRACK_MISSED={TRACK_MISSED}, RH_ALLOW_UNVERIFIED={RH_ALLOW_UNVERIFIED}")
    return "\n".join(L)


def selftest_text():
    R = []

    def step(name, fn):
        try:
            ok, detail = fn()
        except Exception as e:
            ok, detail = False, f"error: {e}"
        R.append(f"{'✅' if ok else '❌'} {name}: {esc(detail)}")
        return ok

    def t_db():
        db_write("INSERT OR REPLACE INTO kv VALUES('selftest',?)", (str(time.time()),))
        return kv_get("selftest") is not None, "read/write ok"

    def t_ds_sol():
        pairs = fetch_pairs("solana", ["So11111111111111111111111111111111111111112"])
        return bool(pairs), f"{len(pairs)} pair(s)"

    rh = {}

    def t_ds_rh():
        ps = [p for p in search_pairs("robinhood", ttl=0) if p.get("chainId") == "robinhood"]
        if "robinhood" in ENABLED_CHAINS and ps:
            rh["p"] = max(ps, key=lambda p: num((p.get("liquidity") or {}).get("usd")))
        return bool(ps), f"{len(ps)} Robinhood pair(s) found via search"

    def t_gecko_sol():
        d = get_json(f"{GECKO}/networks/solana/trending_pools", lim=L_GECKO)
        return bool(d and d.get("data")), f"{len((d or {}).get('data') or [])} trending pools"

    def t_gecko_rh():
        net = gecko_net("robinhood")
        if not net:
            return False, "Robinhood network id not found (unique-buyer + chart checks are skipped for it; set ROBINHOOD_GECKO_NETWORK if you know it)"
        d = get_json(f"{GECKO}/networks/{net}/new_pools", lim=L_GECKO)
        return bool(d and d.get("data")), f"network id '{net}', {len((d or {}).get('data') or [])} new pools"

    def t_rc():
        d = get_json(f"{RUGCHECK}/tokens/So11111111111111111111111111111111111111112/report", lim=L_RC)
        return bool(d), "report received" if d else "no response (soft-pass: alerts still work)"

    def t_gp():
        p = rh.get("p")
        if not p:
            return False, "no Robinhood token to test with"
        addr = norm_addr("robinhood", p["baseToken"]["address"])
        d = get_json(f"{GOPLUS}/token_security/{CHAINS['robinhood']['goplus']}?contract_addresses={addr}", lim=L_GP)
        res = (d or {}).get("result") or {}
        ok = bool(d and d.get("code") in (1, "1") and res)
        return ok, ("GoPlus has data for " + str(p['baseToken'].get('symbol'))) if ok else \
            "GoPlus returned no data. Robinhood coins will be SKIPPED (fail-closed) unless RH_ALLOW_UNVERIFIED=1"

    def t_ohlcv():
        p = rh.get("p")
        ch = "robinhood" if p else "solana"
        pair = p["pairAddress"] if p else None
        if not pair:
            ps = fetch_pairs("solana", ["So11111111111111111111111111111111111111112"])
            pair = next(iter(ps.values()))["pairAddress"] if ps else None
        c = ohlcv(ch, pair, "hour", 1, 5) if pair else None
        return bool(c), f"{len(c or [])} candles ({ch})"

    step("Database", t_db)
    step("DexScreener (Solana)", t_ds_sol)
    if "robinhood" in ENABLED_CHAINS:
        step("DexScreener (Robinhood)", t_ds_rh)
    step("GeckoTerminal (Solana)", t_gecko_sol)
    if "robinhood" in ENABLED_CHAINS:
        step("GeckoTerminal (Robinhood)", t_gecko_rh)
    step("RugCheck", t_rc)
    if "robinhood" in ENABLED_CHAINS:
        step("GoPlus (Robinhood)", t_gp)
    step("Chart candles", t_ohlcv)
    return "🧪 <b>Self-test</b>\n" + "\n".join(R)


# ---------- Telegram commands ----------
HELP = ("Commands:\n/status — health, last scan, why coins were rejected\n"
        "/stats — win rate by 1H/6H/day/week/month/year (add: sol, rh, meme, trend, 7d)\n"
        "/calls — recent calls with market cap at call and ATH (e.g. /calls 20)\n"
        "/best — top calls by ATH\n/insights — which score/liquidity/market cap works best\n"
        "/missed — coins I rejected that went on to run\n/recent — same as /calls\n"
        "/watch word — catch new coins named after a hot meme (e.g. /watch cat)\n/unwatch word\n/watchlist\n"
        "/config — current filter settings\n/selftest — check every data source\n\n"
        "Paper wallet (virtual trading):\n/wallet — balance and P/L\n/positions — open trades\n"
        "/close SYMBOL [50] — sell by hand (or /close all)\n/buy SYMBOL [usd] — buy a called coin by hand\n"
        "/auto SYMBOL off|on — turn auto-exit off/on for one trade\n/pnl — profit by day/week/month\n"
        "/trades — last closed trades\n/resetwallet confirm [amount]\n/recalc — rebuild peaks safely")


def handle_command(t):
    parts = t.split()
    if not parts:
        return
    cmd = parts[0].split("@")[0]
    args = parse_args(parts[1:])
    if cmd == "/stats":
        send(stats_text(args))
    elif cmd in ("/calls", "/recent"):
        send(calls_text(args))
    elif cmd == "/best":
        send(best_text(args))
    elif cmd == "/insights":
        send(insights_text(args))
    elif cmd == "/missed":
        send(missed_text())
    elif cmd == "/status":
        send(status_text())
    elif cmd == "/wallet":
        send(wallet_text())
    elif cmd == "/positions":
        send(positions_text())
    elif cmd == "/trades":
        send(trades_text(args.get("n") or 10))
    elif cmd == "/pnl":
        send(pnl_text())
    elif cmd == "/close":
        if len(parts) < 2:
            send("Usage: /close SYMBOL  (or /close SYMBOL 50 to sell half, /close all)")
        elif parts[1] == "all":
            ot = open_trades()
            if not ot:
                send("No open positions.")
            for t in ot:
                send(paper_close_manual(t["id"], 100))
        else:
            t = find_trade(parts[1])
            pct = int(parts[2]) if len(parts) > 2 and parts[2].isdigit() else 100
            if not t:
                send("No open position with that symbol/id. See /positions")
            elif not 1 <= pct <= 100:
                send("Percent must be 1-100.")
            else:
                send(paper_close_manual(t["id"], pct), reply_to=t.get("msg_id"))
    elif cmd == "/buy":
        if len(parts) < 2:
            send("Usage: /buy SYMBOL [usd]   (only coins I have called)")
        else:
            usd = float(parts[2]) if len(parts) > 2 and re.fullmatch(r"\d+(\.\d+)?", parts[2]) else None
            msg = paper_buy_manual(parts[1], usd)
            if msg:
                send(msg)
    elif cmd == "/auto":
        t = find_trade(parts[1]) if len(parts) > 1 else None
        if not t or len(parts) < 3 or parts[2] not in ("on", "off"):
            send("Usage: /auto SYMBOL off   (or on). See /positions")
        else:
            db_update("trades", "id", t["id"], {"auto": 1 if parts[2] == "on" else 0})
            send(f"Auto-exit for ${esc(t['symbol'])} is now {parts[2].upper()}."
                 + (" I will not sell it unless liquidity is pulled; close it yourself." if parts[2] == "off" else ""))
    elif cmd == "/resetwallet":
        if len(parts) < 2 or parts[1] != "confirm":
            send(f"This deletes all paper trades. To confirm: /resetwallet confirm  (or /resetwallet confirm 5000 for a new balance). "
                 f"Current start: ${num(kv_get('paper_start', PAPER_START)):,.0f}")
        else:
            amt = float(parts[2]) if len(parts) > 2 and re.fullmatch(r"\d+(\.\d+)?", parts[2]) else PAPER_START
            paper_reset(amt)
            send(f"♻️ Paper wallet reset to ${amt:,.0f}.")
    elif cmd == "/recalc":
        n = recalc_peaks()
        send(f"🔧 Reset the peaks of {n} calls to what can be proven and queued a fresh, sanity-checked chart rebuild. "
             "Check /stats again in about 30 minutes.")
    elif cmd == "/config":
        send(config_text())
    elif cmd == "/selftest":
        send("🧪 Running self-test, about 30 seconds…")
        threading.Thread(target=lambda: send(selftest_text()), daemon=True).start()
    elif cmd == "/watchlist":
        w = watch_words()
        send("👀 Watching: " + (", ".join(w) if w else "nothing yet. Add one with /watch cat"))
    elif cmd == "/watch":
        word = parts[1].strip().lstrip("$") if len(parts) > 1 else ""
        w = watch_words()
        if not re.fullmatch(r"[a-z0-9_]{2,20}", word):
            send("Usage: /watch cat  (2-20 letters/numbers, one word)")
        elif word in w:
            send(f"Already watching “{esc(word)}”.")
        elif len(w) >= 10:
            send("Watchlist is full (10). Remove one with /unwatch word")
        else:
            set_watch(w + [word])
            send(f"👀 Now watching “{esc(word)}”. New coins with that name (on any chain) get meme-mode checks.")
    elif cmd == "/unwatch":
        word = parts[1].strip().lstrip("$") if len(parts) > 1 else ""
        w = watch_words()
        if word in w:
            set_watch([x for x in w if x != word])
            send(f"Removed “{esc(word)}”.")
        else:
            send("Not on the list. See /watchlist")
    elif cmd in ("/start", "/help"):
        send(HELP)


def handle_callback(cq):
    """Inline buttons under paper trades: close 100% / 50%, auto-exit on/off."""
    msg = cq.get("message") or {}
    if str((msg.get("chat") or {}).get("id")) != str(CHAT_ID):
        return
    parts = (cq.get("data") or "").split(":")
    answer = "Done"
    try:
        kind, tid, arg = parts[0], int(parts[1]), int(parts[2])
        if kind == "c":
            out = paper_close_manual(tid, arg)
            send(out, reply_to=msg.get("message_id"))
            answer = "Closing…" if "Already closed" not in out and "already closed" not in out else "Already closed"
        elif kind == "a":
            db_update("trades", "id", tid, {"auto": arg})
            answer = "Auto-exit ON" if arg else "Auto-exit OFF"
            tr = db_rows("SELECT auto FROM trades WHERE id=?", (tid,))
            if tr:
                tg("editMessageReplyMarkup", chat_id=CHAT_ID, message_id=msg.get("message_id"),
                   reply_markup=trade_buttons(tid, bool(arg)))
    except Exception:
        log.exception("callback failed")
        answer = "Something went wrong"
    tg("answerCallbackQuery", callback_query_id=cq.get("id"), text=answer)


def commands_loop():
    """Never lets one bad message or DB hiccup kill the listener."""
    offset = int(kv_get("offset", 0) or 0)
    while True:
        try:
            res = tg("getUpdates", _timeout=40, offset=offset, timeout=25)
            if res and res.get("ok") is False:
                log.warning("getUpdates error: %s", res.get("description"))
                time.sleep(5)       # 409 Conflict = a second copy of the bot is also running
                continue
            changed = False
            for u in res.get("result", []) or []:
                offset = u["update_id"] + 1
                changed = True
                try:
                    if u.get("callback_query"):
                        handle_callback(u["callback_query"])
                        continue
                    msg = u.get("message") or {}
                    if str((msg.get("chat") or {}).get("id")) != str(CHAT_ID):
                        continue
                    handle_command((msg.get("text") or "").strip().lower())
                except Exception:
                    log.exception("command failed")
            if changed:
                kv_set("offset", offset)
        except Exception:
            log.exception("command loop error")
            time.sleep(3)
        time.sleep(1)


def supervised(fn, name):
    def run():
        while True:
            try:
                fn()
            except Exception:
                log.exception("%s crashed, restarting in 5s", name)
                time.sleep(5)
    return run


def main():
    first_v2 = init_db()
    if kv_get("recalc_v3") != "1":                 # one-time: heal peaks that were polluted by bad chart data
        recalc_peaks()
        kv_set("recalc_v3", "1")
    threading.Thread(target=supervised(commands_loop, "command listener"), daemon=True).start()
    threading.Thread(target=supervised(tracker_loop, "tracker"), daemon=True).start()
    legacy = db_rows("SELECT COUNT(*) AS n FROM signals WHERE legacy=1")[0]["n"]
    send(f"✅ Signal bot v{VERSION} online ({', '.join(CHAINS[c]['label'] for c in ENABLED_CHAINS)}).\n"
         + (f"Upgraded your history: {legacy} old calls are being re-measured with their real ATH.\n" if legacy else "")
         + "Send /selftest to check every data source, /status for health, /help for commands.")
    while True:
        try:
            scan_once()
        except Exception:
            log.exception("scan error")
        time.sleep(SCAN_EVERY_SEC)


if __name__ == "__main__":
    main()
