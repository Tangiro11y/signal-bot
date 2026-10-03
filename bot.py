"""
Solana memecoin SIGNAL bot (no trading, alerts only).

- Scans DexScreener (profiles, boosts) + GeckoTerminal (new & trending pools)
- TREND mode: liquidity, volume, buys/sells, anti-dump trend filters
- MEME mode: catches brand-new copies of a hot meme early, using
    * your /watch keywords (searched on DexScreener every scan)
    * copycat clusters (many tokens with the same name launched recently)
  and applies lighter filters, since new coins have no history yet
- Checks RugCheck for red flags and holder concentration
- Sends a Telegram alert with links
- Logs every signal and tracks price after 1h / 6h / 24h so you can
  measure whether the signals actually make money (/stats)
"""
import os
import re
import html
import time
import json
import sqlite3
import logging
import threading
import requests

# ---------- CONFIG (override with environment variables) ----------
BOT_TOKEN = os.environ["BOT_TOKEN"]
CHAT_ID = os.environ["CHAT_ID"]

SCAN_EVERY_SEC = int(os.getenv("SCAN_EVERY_SEC", "45"))
MIN_LIQUIDITY_USD = float(os.getenv("MIN_LIQUIDITY_USD", "8000"))
MIN_VOLUME_H1_USD = float(os.getenv("MIN_VOLUME_H1_USD", "10000"))
MIN_AGE_MIN = float(os.getenv("MIN_AGE_MIN", "10"))
MAX_AGE_HOURS = float(os.getenv("MAX_AGE_HOURS", "72"))
MIN_BUYS_H1 = int(os.getenv("MIN_BUYS_H1", "40"))
MIN_BUY_SELL_RATIO = float(os.getenv("MIN_BUY_SELL_RATIO", "1.1"))
MIN_FDV_USD = float(os.getenv("MIN_FDV_USD", "100000"))
MAX_FDV_USD = float(os.getenv("MAX_FDV_USD", "50000000"))
MAX_H1_PCT = float(os.getenv("MAX_H1_PCT", "250"))  # skip tokens already pumped too hard
# --- anti-dump trend filters (price change %, from DexScreener) ---
MIN_M5_PCT = float(os.getenv("MIN_M5_PCT", "-2"))      # not dumping right now
MIN_H1_PCT = float(os.getenv("MIN_H1_PCT", "2"))       # up over the last hour
MIN_H6_PCT = float(os.getenv("MIN_H6_PCT", "0"))       # up over the last 6h
MIN_H24_PCT = float(os.getenv("MIN_H24_PCT", "-15"))   # not already bled out over 24h
MIN_VOL_ACCEL = float(os.getenv("MIN_VOL_ACCEL", "1.2"))  # 1h volume vs recent hourly average
MAX_TOP_HOLDER_PCT = float(os.getenv("MAX_TOP_HOLDER_PCT", "20"))   # biggest single wallet (pools excluded)
MAX_TOP10_PCT = float(os.getenv("MAX_TOP10_PCT", "50"))             # top 10 wallets combined (pools excluded)
MIN_SCORE = int(os.getenv("MIN_SCORE", "50"))                       # only alert at or above this score
# --- MEME mode (only used for tokens flagged as a hot meme; lighter filters) ---
EARLY_MIN_LIQ = float(os.getenv("EARLY_MIN_LIQ", "5000"))
EARLY_MIN_VOL_H1 = float(os.getenv("EARLY_MIN_VOL_H1", "5000"))
EARLY_MIN_BUYS_H1 = int(os.getenv("EARLY_MIN_BUYS_H1", "20"))
EARLY_MIN_BUY_SELL = float(os.getenv("EARLY_MIN_BUY_SELL", "1.2"))
EARLY_MIN_AGE_MIN = float(os.getenv("EARLY_MIN_AGE_MIN", "3"))
EARLY_MAX_AGE_HOURS = float(os.getenv("EARLY_MAX_AGE_HOURS", "12"))
EARLY_MIN_M5_PCT = float(os.getenv("EARLY_MIN_M5_PCT", "-5"))
EARLY_MAX_H1_PCT = float(os.getenv("EARLY_MAX_H1_PCT", "1000"))
MIN_SCORE_EARLY = int(os.getenv("MIN_SCORE_EARLY", "40"))
CLUSTER_MIN = int(os.getenv("CLUSTER_MIN", "3"))                    # same-name launches needed to call it viral
CLUSTER_WINDOW_HOURS = float(os.getenv("CLUSTER_WINDOW_HOURS", "6"))
DB_PATH = os.getenv("DB_PATH", "signals.db")

DS = "https://api.dexscreener.com"
GECKO = "https://api.geckoterminal.com/api/v2/networks/solana"
RUGCHECK = "https://api.rugcheck.xyz/v1/tokens/{}/report"

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("signalbot")
session = requests.Session()
session.headers["User-Agent"] = "signal-bot/1.0"


# ---------- DB ----------
def db():
    c = sqlite3.connect(DB_PATH, check_same_thread=False)
    c.row_factory = sqlite3.Row
    return c


def init_db():
    c = db()
    c.execute("""CREATE TABLE IF NOT EXISTS signals(
        mint TEXT PRIMARY KEY, symbol TEXT, pair TEXT, ts REAL,
        price REAL, liq REAL, fdv REAL, score INTEGER,
        p1h REAL, p6h REAL, p24h REAL)""")
    c.execute("CREATE TABLE IF NOT EXISTS seen(mint TEXT PRIMARY KEY, ts REAL)")
    c.execute("CREATE TABLE IF NOT EXISTS kv(k TEXT PRIMARY KEY, v TEXT)")
    try:
        c.execute("ALTER TABLE signals ADD COLUMN tag TEXT")   # 'meme' or 'trend'
    except sqlite3.OperationalError:
        pass
    c.commit()
    c.close()


# ---------- HTTP helpers ----------
def get_json(url, timeout=15):
    try:
        r = session.get(url, timeout=timeout)
        if r.status_code == 200:
            return r.json()
        log.warning("GET %s -> %s", url, r.status_code)
    except Exception as e:
        log.warning("GET %s failed: %s", url, e)
    return None


def tg(method, **params):
    try:
        r = session.post(f"https://api.telegram.org/bot{BOT_TOKEN}/{method}", json=params, timeout=20)
        return r.json()
    except Exception as e:
        log.warning("telegram %s failed: %s", method, e)
        return {}


def send(text):
    tg("sendMessage", chat_id=CHAT_ID, text=text, parse_mode="HTML",
       disable_web_page_preview=True)


# ---------- Candidate discovery ----------
def candidate_mints():
    mints = set()
    for path in ("/token-profiles/latest/v1", "/token-boosts/latest/v1", "/token-boosts/top/v1"):
        data = get_json(DS + path)
        if isinstance(data, list):
            for t in data:
                if t.get("chainId") == "solana" and t.get("tokenAddress"):
                    mints.add(t["tokenAddress"])
    mints |= gecko_mints()
    return list(mints)


def fetch_pairs(mints):
    """Return best (highest liquidity) Solana pair per mint. API allows 30 per call."""
    best = {}
    for i in range(0, len(mints), 30):
        chunk = mints[i:i + 30]
        data = get_json(f"{DS}/tokens/v1/solana/{','.join(chunk)}")
        if not isinstance(data, list):
            continue
        for p in data:
            m = p.get("baseToken", {}).get("address")
            liq = (p.get("liquidity") or {}).get("usd") or 0
            if m and (m not in best or liq > ((best[m].get("liquidity") or {}).get("usd") or 0)):
                best[m] = p
    return best


# ---------- Meme detection ----------
def gecko_mints():
    """Newest + trending Solana pools from GeckoTerminal (catches launches DexScreener hasn't listed)."""
    mints = set()
    for path in ("/new_pools?page=1", "/new_pools?page=2", "/trending_pools"):
        data = get_json(GECKO + path)
        for item in (data or {}).get("data", []) or []:
            tid = (((item.get("relationships") or {}).get("base_token") or {}).get("data") or {}).get("id", "")
            if tid.startswith("solana_"):
                mints.add(tid.split("_", 1)[1])
    return mints


def get_watch():
    c = db()
    row = c.execute("SELECT v FROM kv WHERE k='watch'").fetchone()
    c.close()
    try:
        return json.loads(row["v"]) if row else []
    except Exception:
        return []


def set_watch(words):
    c = db()
    c.execute("INSERT OR REPLACE INTO kv VALUES('watch',?)", (json.dumps(words),))
    c.commit()
    c.close()


def watch_pairs(words):
    """Search DexScreener for each watch word; returns best Solana pair per mint."""
    best = {}
    for w in words[:10]:
        data = get_json(f"{DS}/latest/dex/search?q={requests.utils.quote(w)}")
        for p in (data or {}).get("pairs", []) or []:
            if p.get("chainId") != "solana":
                continue
            m = (p.get("baseToken") or {}).get("address")
            liq = (p.get("liquidity") or {}).get("usd") or 0
            if m and (m not in best or liq > ((best[m].get("liquidity") or {}).get("usd") or 0)):
                best[m] = p
    return best


def watch_match(p, words):
    """Return the watch word this token's name/symbol matches, else None."""
    b = p.get("baseToken") or {}
    sym = (b.get("symbol") or "").lower().lstrip("$")
    blob = f"{b.get('name', '')} {b.get('symbol', '')}".lower()
    toks = re.findall(r"[a-z0-9]+", blob)
    for w in words:
        w = w.lower().lstrip("$")
        if w and (sym == w or w in toks or (len(w) >= 4 and w in blob)):
            return w
    return None


def cluster_leaders(pairs):
    """A name launched many times in a short window = a viral meme being copied.
    Returns {mint: (cluster_size, symbol)} for the highest-volume token of each cluster."""
    now = time.time() * 1000
    groups = {}
    for m, p in pairs.items():
        created = p.get("pairCreatedAt")
        if not created or (now - created) / 3600000 > CLUSTER_WINDOW_HOURS:
            continue
        sym = ((p.get("baseToken") or {}).get("symbol") or "").lower().lstrip("$")
        if len(sym) < 2:
            continue
        groups.setdefault(sym, []).append((m, p))
    leaders = {}
    for sym, items in groups.items():
        if len(items) >= CLUSTER_MIN:
            m, _ = max(items, key=lambda x: (x[1].get("volume") or {}).get("h1") or 0)
            leaders[m] = (len(items), sym)
    return leaders


# ---------- Filtering & scoring ----------
def check_pair(p):
    """Returns (ok, score, reasons)."""
    liq = (p.get("liquidity") or {}).get("usd") or 0
    vol1 = (p.get("volume") or {}).get("h1") or 0
    tx = (p.get("txns") or {}).get("h1") or {}
    buys, sells = tx.get("buys", 0), tx.get("sells", 0)
    fdv = p.get("fdv") or 0
    pc = p.get("priceChange") or {}
    h1 = pc.get("h1") or 0
    created = p.get("pairCreatedAt")
    if not created:
        return False, 0, ["no age"]
    age_min = (time.time() * 1000 - created) / 60000

    if liq < MIN_LIQUIDITY_USD:
        return False, 0, ["low liq"]
    if vol1 < MIN_VOLUME_H1_USD:
        return False, 0, ["low volume"]
    if age_min < MIN_AGE_MIN or age_min > MAX_AGE_HOURS * 60:
        return False, 0, ["age out of range"]
    if buys < MIN_BUYS_H1:
        return False, 0, ["few buys"]
    if sells and buys / sells < MIN_BUY_SELL_RATIO:
        return False, 0, ["sell pressure"]
    if fdv and fdv > MAX_FDV_USD:
        return False, 0, ["fdv too high"]
    if fdv and fdv < MIN_FDV_USD:
        return False, 0, ["fdv too low"]
    if h1 > MAX_H1_PCT:
        return False, 0, ["already pumped"]

    # ---- anti-dump: only coins that are alive and trending up RIGHT NOW ----
    m5, h6, h24 = pc.get("m5"), pc.get("h6"), pc.get("h24")
    if m5 is not None and m5 < MIN_M5_PCT:
        return False, 0, ["dumping now (5m)"]
    if pc.get("h1") is None or h1 < MIN_H1_PCT:
        return False, 0, ["not up on 1h"]
    if h6 is not None and h6 < MIN_H6_PCT:
        return False, 0, ["down on 6h"]
    if h24 is not None and h24 < MIN_H24_PCT:
        return False, 0, ["bled on 24h"]
    tx5 = (p.get("txns") or {}).get("m5") or {}
    if tx5.get("sells", 0) > tx5.get("buys", 0):
        return False, 0, ["more sells than buys (5m)"]

    # rising volume: last hour should beat the recent hourly average (tokens older than 2h)
    vol6 = (p.get("volume") or {}).get("h6") or 0
    vol_accel = 1.0
    if age_min >= 120 and vol6 > 0:
        avg_hr = vol6 / min(6.0, age_min / 60)
        vol_accel = vol1 / avg_hr if avg_hr else 1.0
        if vol_accel < MIN_VOL_ACCEL:
            return False, 0, ["volume fading"]

    score = 0
    score += min(25, int(vol1 / max(liq, 1) * 8))          # volume vs liquidity
    score += min(20, int((buys / max(sells, 1)) * 6))      # buy pressure (1h)
    score += 10 if liq >= 25000 else 5
    score += 10 if liq >= 100000 else 0                    # deeper liquidity = harder to rug/dump
    score += 10 if 5 <= h1 <= 100 else 0                   # healthy momentum, not parabolic
    score += 10 if (m5 or 0) > 0 else 0                    # still pushing up now
    score += 10 if vol_accel >= 1.5 else 0                 # volume accelerating
    score += 5 if (p.get("info") or {}).get("socials") else 0
    score += 5 if (p.get("boosts") or {}).get("active") else 0
    return True, min(score, 100), []


def check_early(p):
    """Lighter filters for tokens already flagged as a hot meme (new coins have no history).
    Returns (ok, score, reasons). Caller adds the meme bonus."""
    liq = (p.get("liquidity") or {}).get("usd") or 0
    vol1 = (p.get("volume") or {}).get("h1") or 0
    tx = (p.get("txns") or {}).get("h1") or {}
    buys, sells = tx.get("buys", 0), tx.get("sells", 0)
    fdv = p.get("fdv") or 0
    pc = p.get("priceChange") or {}
    m5, h1 = pc.get("m5"), pc.get("h1") or 0
    created = p.get("pairCreatedAt")
    if not created:
        return False, 0, ["no age"]
    age_min = (time.time() * 1000 - created) / 60000

    if liq < EARLY_MIN_LIQ:
        return False, 0, ["low liq"]
    if vol1 < EARLY_MIN_VOL_H1:
        return False, 0, ["low volume"]
    if age_min < EARLY_MIN_AGE_MIN or age_min > EARLY_MAX_AGE_HOURS * 60:
        return False, 0, ["age out of range"]
    if buys < EARLY_MIN_BUYS_H1:
        return False, 0, ["few buys"]
    if sells and buys / sells < EARLY_MIN_BUY_SELL:
        return False, 0, ["sell pressure"]
    if fdv and fdv > MAX_FDV_USD:
        return False, 0, ["fdv too high"]
    if h1 > EARLY_MAX_H1_PCT:
        return False, 0, ["already pumped"]
    if m5 is not None and m5 < EARLY_MIN_M5_PCT:
        return False, 0, ["dumping now (5m)"]
    tx5 = (p.get("txns") or {}).get("m5") or {}
    if tx5.get("sells", 0) > tx5.get("buys", 0) * 1.5 and tx5.get("sells", 0) >= 5:
        return False, 0, ["heavy selling (5m)"]

    score = 0
    score += min(25, int(vol1 / max(liq, 1) * 8))
    score += min(20, int((buys / max(sells, 1)) * 6))
    score += 10 if liq >= 15000 else 5
    score += 10 if (m5 or 0) > 0 else 0
    score += 5 if (p.get("info") or {}).get("socials") else 0
    score += 5 if (p.get("boosts") or {}).get("active") else 0
    return True, min(score, 75), []


def rug_check(mint):
    """Returns (ok, notes). Rejects danger-level risks and concentrated holders.
    Soft-passes (with a note) when RugCheck data is missing."""
    data = get_json(RUGCHECK.format(mint))
    if not data:
        return True, ["⚪ rugcheck unavailable"]
    notes, ok = [], True
    for r in data.get("risks") or []:
        lvl = (r.get("level") or "").lower()
        name = r.get("name", "")
        if lvl == "danger":
            ok = False
        notes.append(f"{'🔴' if lvl == 'danger' else '🟡'} {name}")
    notes = notes[:6]

    # --- holder concentration (exclude liquidity pool / vault accounts) ---
    pool_addrs = set()
    for m in data.get("markets") or []:
        for k in ("pubkey", "liquidityA", "liquidityB", "mintLP"):
            if m.get(k):
                pool_addrs.add(m[k])
        lp = m.get("lp") or {}
        for k in ("lpLockedAddr", "lpMint"):
            if lp.get(k):
                pool_addrs.add(lp[k])
    holders = data.get("topHolders") or []
    if not holders:
        notes.append("⚪ holder data unavailable")
        return ok, notes
    real = [h for h in holders
            if h.get("address") not in pool_addrs and h.get("owner") not in pool_addrs]
    pcts = sorted((float(h.get("pct") or 0) for h in real), reverse=True)
    top1 = pcts[0] if pcts else 0
    top10 = sum(pcts[:10])
    notes.append(f"👥 Top holder {top1:.1f}% | Top10 {top10:.1f}%")
    if top1 > MAX_TOP_HOLDER_PCT or top10 > MAX_TOP10_PCT:
        ok = False
        notes.append("🔴 holders too concentrated")
    return ok, notes


# ---------- Alerts ----------
def fmt_usd(n):
    n = n or 0
    if n >= 1e6:
        return f"${n/1e6:.2f}M"
    if n >= 1e3:
        return f"${n/1e3:.1f}K"
    return f"${n:.0f}"


def alert(p, score, notes, tag=None):
    b = p["baseToken"]
    mint = b["address"]
    sym = html.escape(str(b.get("symbol") or "?"))
    name = html.escape(str(b.get("name") or ""))
    sym_q = requests.utils.quote("$" + str(b.get("symbol") or ""))
    pc = p.get("priceChange") or {}
    tx = (p.get("txns") or {}).get("h1") or {}
    age_min = (time.time() * 1000 - p["pairCreatedAt"]) / 60000
    age = f"{age_min:.0f}m" if age_min < 120 else f"{age_min/60:.1f}h"
    pair = p["pairAddress"]
    text = (
        f"{'🔥' if tag else '🚨'} <b>${sym}</b> — {name}\n"
        f"Score: <b>{score}/100</b>  |  Age: {age}\n"
        + (f"{tag}\n" if tag else "")
        + "\n"
        f"💧 Liq: {fmt_usd((p.get('liquidity') or {}).get('usd'))}\n"
        f"📊 FDV: {fmt_usd(p.get('fdv'))}\n"
        f"📈 Vol 1h: {fmt_usd((p.get('volume') or {}).get('h1'))}\n"
        f"🔁 1h txns: {tx.get('buys', 0)} buys / {tx.get('sells', 0)} sells\n"
        f"⏱ Change: 5m {pc.get('m5', 0)}% | 1h {pc.get('h1', 0)}% | 6h {pc.get('h6', 0)}%\n\n"
        + ("\n".join(notes) + "\n\n" if notes else "")
        + f"<code>{mint}</code>\n\n"
        f"<a href='https://dexscreener.com/solana/{pair}'>DexScreener</a> | "
        f"<a href='https://rugcheck.xyz/tokens/{mint}'>RugCheck</a> | "
        f"<a href='https://birdeye.so/token/{mint}?chain=solana'>Birdeye</a> | "
        f"<a href='https://jup.ag/swap/SOL-{mint}'>Jupiter</a>\n"
        f"🔎 Is it really viral? <a href='https://x.com/search?q={sym_q}&amp;f=live'>X: ${sym}</a> | "
        f"<a href='https://x.com/search?q={mint}&amp;f=live'>X: contract</a>\n"
        f"⚠️ Signal only. DYOR."
    )
    send(text)


# ---------- Scan loop ----------
def scan_once():
    c = db()
    watch = get_watch()
    mints = candidate_mints()
    cutoff = time.time() - 6 * 3600
    c.execute("DELETE FROM seen WHERE ts < ?", (cutoff,))
    seen = {r["mint"] for r in c.execute("SELECT mint FROM seen")}
    sent = {r["mint"] for r in c.execute("SELECT mint FROM signals")}
    fresh = [m for m in mints if m not in sent]
    pairs = fetch_pairs(fresh)
    for m, wp in watch_pairs(watch).items():       # tokens matching your watch words
        if m not in sent and m not in pairs:
            pairs[m] = wp
    leaders = cluster_leaders(pairs)
    for mint, p in pairs.items():
        # ---- is this a hot meme? (watch word match, or leader of a copycat cluster) ----
        tag = None
        w = watch_match(p, watch)
        if w:
            tag = f"🔥 MEME MATCH: matches your watch word “{html.escape(w)}”"
        elif mint in leaders:
            n, sym = leaders[mint]
            tag = (f"🔥 VIRAL MEME: {n} tokens named ${html.escape(sym.upper())} launched in the last "
                   f"{CLUSTER_WINDOW_HOURS:g}h and this has the most volume. Copycats are common, "
                   f"so check this is the original before buying.")
        if tag:
            ok, score, why = check_early(p)
            if ok:
                score = min(100, score + 25)       # meme bonus
                min_score = MIN_SCORE_EARLY
            else:
                tag = None                         # fall back to normal trend rules
        if not tag:
            ok, score, why = check_pair(p)
            min_score = MIN_SCORE
        if not ok or score < min_score:
            continue
        if mint in seen:
            continue
        rc_ok, notes = rug_check(mint)
        c.execute("INSERT OR REPLACE INTO seen VALUES(?,?)", (mint, time.time()))
        if not rc_ok:
            log.info("%s rejected by rugcheck", p["baseToken"].get("symbol"))
            continue
        price = float(p.get("priceUsd") or 0)
        c.execute("INSERT OR IGNORE INTO signals(mint,symbol,pair,ts,price,liq,fdv,score,tag) VALUES(?,?,?,?,?,?,?,?,?)",
                  (mint, p["baseToken"].get("symbol"), p["pairAddress"], time.time(), price,
                   (p.get("liquidity") or {}).get("usd"), p.get("fdv"), score,
                   "meme" if tag else "trend"))
        c.commit()
        alert(p, score, notes, tag)
        log.info("signal sent: %s score=%s mode=%s", p["baseToken"].get("symbol"), score,
                 "meme" if tag else "trend")
    c.commit()
    c.close()


# ---------- Outcome tracking ----------
def track_outcomes():
    c = db()
    now = time.time()
    rows = c.execute("SELECT * FROM signals WHERE p24h IS NULL").fetchall()
    for r in rows:
        age_h = (now - r["ts"]) / 3600
        due = [(col, h) for col, h in (("p1h", 1), ("p6h", 6), ("p24h", 24))
               if r[col] is None and age_h >= h]
        if not due:
            continue
        data = get_json(f"{DS}/tokens/v1/solana/{r['mint']}")
        price = 0
        if isinstance(data, list) and data:
            best = max(data, key=lambda x: (x.get("liquidity") or {}).get("usd") or 0)
            price = float(best.get("priceUsd") or 0)
        for col, _ in due:
            c.execute(f"UPDATE signals SET {col}=? WHERE mint=?", (price, r["mint"]))
    c.commit()
    c.close()


def _perf_lines(rows):
    out = []
    for col, label in (("p1h", "1h"), ("p6h", "6h"), ("p24h", "24h")):
        res = [(r[col] / r["price"] - 1) * 100 for r in rows if r[col] is not None and r["price"]]
        if not res:
            out.append(f"{label}: no data yet")
            continue
        wins = sum(1 for x in res if x > 0)
        dbl = sum(1 for x in res if x >= 100)
        rugs = sum(1 for x in res if x <= -70)
        avg = sum(res) / len(res)
        med = sorted(res)[len(res) // 2]
        out.append(f"<b>{label}</b> (n={len(res)}): win {wins/len(res)*100:.0f}% | "
                   f"2x+ {dbl/len(res)*100:.0f}% | -70%+ {rugs/len(res)*100:.0f}% | "
                   f"avg {avg:+.0f}% | median {med:+.0f}%")
    return out


def stats_text():
    c = db()
    rows = c.execute("SELECT * FROM signals").fetchall()
    c.close()
    if not rows:
        return "No signals yet."
    groups = [("All signals", rows),
              ("🔥 Meme mode", [r for r in rows if r["tag"] == "meme"]),
              ("📈 Trend mode", [r for r in rows if r["tag"] != "meme"])]
    lines = ["📊 <b>Signal performance</b>"]
    for name, rs in groups:
        if name != "All signals" and not rs:
            continue
        lines.append(f"\n<b>{name}</b> ({len(rs)} signals)")
        lines += _perf_lines(rs)
    lines.append("\nJudge by <b>median</b> and the -70% rate, not the average (a few moonshots skew it).")
    return "\n".join(lines)


def recent_text():
    c = db()
    rows = c.execute("SELECT * FROM signals ORDER BY ts DESC LIMIT 10").fetchall()
    c.close()
    if not rows:
        return "No signals yet."
    out = ["🕒 <b>Last 10 signals</b>\n"]
    for r in rows:
        last = r["p24h"] or r["p6h"] or r["p1h"]
        chg = f"{(last / r['price'] - 1) * 100:+.0f}%" if last and r["price"] else "pending"
        out.append(f"${r['symbol']} — score {r['score']} — {chg}")
    return "\n".join(out)


# ---------- Telegram commands ----------
def commands_loop():
    c = db()
    row = c.execute("SELECT v FROM kv WHERE k='offset'").fetchone()
    offset = int(row["v"]) if row else 0
    c.close()
    while True:
        res = tg("getUpdates", offset=offset, timeout=30)
        for u in res.get("result", []):
            offset = u["update_id"] + 1
            msg = u.get("message") or {}
            if str((msg.get("chat") or {}).get("id")) != str(CHAT_ID):
                continue
            t = (msg.get("text") or "").strip().lower()
            if t.startswith("/stats"):
                send(stats_text())
            elif t.startswith("/recent"):
                send(recent_text())
            elif t.startswith("/watchlist"):
                w = get_watch()
                send("👀 Watching: " + (", ".join(w) if w else "nothing yet. Add one with /watch cat"))
            elif t.startswith("/watch"):
                parts = t.split(None, 1)
                word = parts[1].strip().lstrip("$") if len(parts) > 1 else ""
                w = get_watch()
                if not re.fullmatch(r"[a-z0-9_]{2,20}", word):
                    send("Usage: /watch cat  (2-20 letters/numbers, one word)")
                elif word in w:
                    send(f"Already watching “{word}”.")
                elif len(w) >= 10:
                    send("Watchlist is full (10). Remove one with /unwatch word")
                else:
                    set_watch(w + [word])
                    send(f"👀 Now watching “{word}”. New tokens with that name/symbol get meme-mode alerts.")
            elif t.startswith("/unwatch"):
                parts = t.split(None, 1)
                word = parts[1].strip().lstrip("$") if len(parts) > 1 else ""
                w = get_watch()
                if word in w:
                    set_watch([x for x in w if x != word])
                    send(f"Removed “{word}”.")
                else:
                    send("Not on the list. See /watchlist")
            elif t.startswith("/start") or t.startswith("/help"):
                send("Commands:\n/stats — signal win rate\n/recent — last 10 signals\n"
                     "/watch word — catch new coins named after a hot meme (e.g. /watch cat)\n"
                     "/unwatch word\n/watchlist")
        c = db()
        c.execute("INSERT OR REPLACE INTO kv VALUES('offset',?)", (str(offset),))
        c.commit()
        c.close()
        time.sleep(1)


def main():
    init_db()
    threading.Thread(target=commands_loop, daemon=True).start()
    send("✅ Signal bot online. Use /stats and /recent.")
    last_track = 0
    while True:
        try:
            scan_once()
            if time.time() - last_track > 600:
                track_outcomes()
                last_track = time.time()
        except Exception:
            log.exception("loop error")
        time.sleep(SCAN_EVERY_SEC)


if __name__ == "__main__":
    main()
