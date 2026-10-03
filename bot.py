"""
Solana memecoin SIGNAL bot (no trading, alerts only).

- Scans DexScreener for new profiles, boosted tokens
- Filters by liquidity, volume, age, buys/sells, price change
- Checks RugCheck for red flags
- Sends a Telegram alert with links
- Logs every signal and tracks price after 1h / 6h / 24h so you can
  measure whether the signals actually make money (/stats)
"""
import os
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
MAX_AGE_HOURS = float(os.getenv("MAX_AGE_HOURS", "24"))
MIN_BUYS_H1 = int(os.getenv("MIN_BUYS_H1", "40"))
MIN_BUY_SELL_RATIO = float(os.getenv("MIN_BUY_SELL_RATIO", "1.1"))
MAX_FDV_USD = float(os.getenv("MAX_FDV_USD", "5000000"))
MAX_H1_PCT = float(os.getenv("MAX_H1_PCT", "400"))  # skip tokens already pumped too hard
MAX_TOP_HOLDER_PCT = float(os.getenv("MAX_TOP_HOLDER_PCT", "20"))   # biggest single wallet (pools excluded)
MAX_TOP10_PCT = float(os.getenv("MAX_TOP10_PCT", "50"))             # top 10 wallets combined (pools excluded)
MIN_SCORE = int(os.getenv("MIN_SCORE", "50"))                       # only alert at or above this score
DB_PATH = os.getenv("DB_PATH", "signals.db")

DS = "https://api.dexscreener.com"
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
    if h1 > MAX_H1_PCT:
        return False, 0, ["already pumped"]

    score = 0
    score += min(30, int(vol1 / max(liq, 1) * 10))        # volume vs liquidity
    score += min(25, int((buys / max(sells, 1)) * 8))      # buy pressure
    score += 15 if liq >= 25000 else 8
    score += 10 if 0 < h1 < 100 else 0                     # momentum but not parabolic
    score += 10 if (p.get("info") or {}).get("socials") else 0
    score += 10 if (p.get("boosts") or {}).get("active") else 0
    return True, min(score, 100), []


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


def alert(p, score, notes):
    b = p["baseToken"]
    mint = b["address"]
    pc = p.get("priceChange") or {}
    tx = (p.get("txns") or {}).get("h1") or {}
    age_min = (time.time() * 1000 - p["pairCreatedAt"]) / 60000
    age = f"{age_min:.0f}m" if age_min < 120 else f"{age_min/60:.1f}h"
    pair = p["pairAddress"]
    text = (
        f"🚨 <b>${b.get('symbol')}</b> — {b.get('name')}\n"
        f"Score: <b>{score}/100</b>  |  Age: {age}\n\n"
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
        f"⚠️ Signal only. DYOR."
    )
    send(text)


# ---------- Scan loop ----------
def scan_once():
    c = db()
    mints = candidate_mints()
    cutoff = time.time() - 6 * 3600
    c.execute("DELETE FROM seen WHERE ts < ?", (cutoff,))
    seen = {r["mint"] for r in c.execute("SELECT mint FROM seen")}
    sent = {r["mint"] for r in c.execute("SELECT mint FROM signals")}
    fresh = [m for m in mints if m not in sent]
    pairs = fetch_pairs(fresh)
    for mint, p in pairs.items():
        ok, score, why = check_pair(p)
        if not ok or score < MIN_SCORE:
            continue
        if mint in seen:
            continue
        rc_ok, notes = rug_check(mint)
        c.execute("INSERT OR REPLACE INTO seen VALUES(?,?)", (mint, time.time()))
        if not rc_ok:
            log.info("%s rejected by rugcheck", p["baseToken"].get("symbol"))
            continue
        price = float(p.get("priceUsd") or 0)
        c.execute("INSERT OR IGNORE INTO signals(mint,symbol,pair,ts,price,liq,fdv,score) VALUES(?,?,?,?,?,?,?,?)",
                  (mint, p["baseToken"].get("symbol"), p["pairAddress"], time.time(), price,
                   (p.get("liquidity") or {}).get("usd"), p.get("fdv"), score))
        c.commit()
        alert(p, score, notes)
        log.info("signal sent: %s score=%s", p["baseToken"].get("symbol"), score)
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


def stats_text():
    c = db()
    rows = c.execute("SELECT * FROM signals").fetchall()
    c.close()
    if not rows:
        return "No signals yet."
    lines = [f"📊 <b>Signal performance</b> ({len(rows)} signals)\n"]
    for col, label in (("p1h", "1h"), ("p6h", "6h"), ("p24h", "24h")):
        res = [(r[col] / r["price"] - 1) * 100 for r in rows if r[col] is not None and r["price"]]
        if not res:
            lines.append(f"{label}: no data yet")
            continue
        wins = sum(1 for x in res if x > 0)
        dbl = sum(1 for x in res if x >= 100)
        rugs = sum(1 for x in res if x <= -70)
        avg = sum(res) / len(res)
        med = sorted(res)[len(res) // 2]
        lines.append(f"<b>{label}</b> (n={len(res)}): win {wins/len(res)*100:.0f}% | "
                     f"2x+ {dbl/len(res)*100:.0f}% | -70%+ {rugs/len(res)*100:.0f}% | "
                     f"avg {avg:+.0f}% | median {med:+.0f}%")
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
            elif t.startswith("/start") or t.startswith("/help"):
                send("Commands:\n/stats — signal win rate\n/recent — last 10 signals")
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
