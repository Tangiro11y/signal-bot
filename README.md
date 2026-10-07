# MoonScout Signal Bot v2 (alerts only, no trading) — Solana + Robinhood Chain

## 1. Get your Telegram details (phone)
1. In Telegram open @BotFather -> /newbot -> copy the **BOT_TOKEN**.
2. Open your new bot and press Start.
3. Message @userinfobot to get your numeric **CHAT_ID**.

## 2. Put the code on GitHub (phone browser)
1. Create a GitHub account, then a new **private** repo.
2. Files needed: `bot.py`, `requirements.txt` (and this README, optional).
3. Do NOT upload tokens or keys. They go in the host's settings.

## 3. Deploy on Railway
1. New Project -> Deploy from GitHub repo.
2. Variables tab: `BOT_TOKEN`, `CHAT_ID`, `DB_PATH=/data/signals.db`
3. Start command: `python bot.py`
4. Keep the Volume mounted at `/data` (your call history lives there).

## 4. Upgrading from the old version
1. In GitHub open `bot.py` -> pencil icon -> select all, paste the new code -> Commit.
   (Same for README.md. `requirements.txt` does not change.)
   Do not upload it as "bot (1).py": the file must be named exactly `bot.py`.
2. Railway redeploys by itself. Your volume and database are kept.
3. Your old calls are migrated automatically: they get a market cap and their real
   ATH is rebuilt from chart candles over the next minutes (no spam: old calls never send updates).
4. When the bot says online, send `/selftest` then `/status`.

## 5. What an alert contains
- Chain, score, **market cap at call**, liquidity (and % of market cap), volume, buys/sells,
  **unique buyers**, security notes, links.
- Under the alert the bot **keeps replying** as the coin runs: 2x, 3x, 5x, 10x, 20x, 30x, 50x, 100x...
  e.g. "up 5.2x since I called it, market cap $120K -> $624K, ATH so far 5.4x".
  If it jumps from 2x straight to 6x you get one message for the 5x level.
- Drop warnings (on by default): "down 50% / 80% since I called it" and "gave back 50% / 75% from its peak".

## 6. Commands
- `/stats` win rate (a "win" = hit 2x or more at ANY point, based on the ATH):
  - by speed: hit 2x within 1H / 6H / 1D / 1W / 1M / 1Y of the call
  - by when I called: last 1H / 6H / day / week / month / year
  - how far calls ran (1.5x, 2x, 3x, 5x, 10x, 20x), % above call price, % dead, split by chain and mode.
  Add words to filter: `/stats sol`, `/stats rh`, `/stats meme`, `/stats trend`, `/stats 7d`
- `/calls` (or `/recent`) recent calls with market cap at call -> ATH market cap, x peak, x now. `/calls 25` for more.
- `/best` top calls by ATH.
- `/insights` which score / liquidity / market cap / coin age / mode / chain wins most.
- `/missed` coins the bot REJECTED that went on to run, and which filter rejected them
  (if a filter keeps rejecting winners, loosen it).
- `/status` health, last scan, top rejection reasons, tracker.
- `/selftest` checks every data source and tells you what is broken.
- `/config` current filter settings.
- `/watch word`, `/unwatch word`, `/watchlist` catch coins named after a hot meme (any chain).

## 7. How the filters work
**Safety (Solana, RugCheck):** mint and freeze authority renounced; LP burned/locked >= 70%
(only judged when the pool has an LP token; pump.fun curve / Orca pools have none); top holder <= 20%,
top 10 <= 50% (pool accounts excluded); creator holds <= 10%; RugCheck "danger" risks and "rugged" reject.

**Safety (Robinhood Chain, GoPlus):** honeypot, can't sell all, pausable transfers, hidden owner, owner can
reclaim, changeable tax, blacklist, mintable, buy/sell tax > 15% all reject. If GoPlus has no data on a
coin the bot SKIPS it (set `RH_ALLOW_UNVERIFIED=1` to allow those). LP is usually unlocked on this chain,
so every alert carries a "size small" warning.

**Quality (both chains):** liquidity >= $10K Solana / $3K Robinhood; liquidity must be >= 5% (Solana) /
3% (Robinhood) of market cap; unique buyers in the last hour (GeckoTerminal); not more than 30% below its
last-2-hour high (no catching dumps); not dumping now; rising 1h/6h; volume not fading; more buys than sells.

**Viral memes and copycats:** a name counts as viral when 3+ coins with that name launched in the last 24h
(on any chain) or when a strong coin with that name already exists on the other chain ($SI / $CATE style).
Only the strongest copy on a chain is called; strength = sqrt(liquidity x capped volume), so a copy with huge
volume on tiny liquidity (wash trading) does not win. Weaker copies are rejected as copycats.
Viral coins use lighter "new coin" filters (10 min to 24 h old) and a score bonus.
Winners' names are automatically searched for new clones.

## 8. Judge it before automating
Let it run 2 weeks (aim for 100+ calls). Then read `/stats`, `/insights`, `/missed`:
- Win rate and **median** peak (a few moonshots skew averages).
- Peaks are chart highs; a real buyer exits lower and pays slippage, so true results are worse.
- Under ~30 calls, everything is a hint, not proof.

## 9. Tunable settings (Railway Variables)
Solana names are the same as before (MIN_LIQUIDITY_USD, MIN_VOLUME_H1_USD, MIN_BUYS_H1, MIN_AGE_MIN, MAX_AGE_HOURS,
MIN_FDV_USD, MAX_FDV_USD, MAX_H1_PCT, MIN_M5_PCT, MIN_H1_PCT, MIN_H6_PCT, MIN_H24_PCT, MIN_VOL_ACCEL, MIN_SCORE,
EARLY_MIN_LIQ, EARLY_MIN_VOL_H1, EARLY_MIN_BUYS_H1, EARLY_MAX_AGE_HOURS, EARLY_MAX_M5_PCT, MIN_SCORE_EARLY,
MAX_TOP_HOLDER_PCT, MAX_TOP10_PCT). For Robinhood put `RH_` in front (e.g. `RH_MIN_LIQUIDITY_USD`).
New: MIN_LIQ_MCAP_RATIO (0.05), MIN_BUYERS_H1 (25 / 6 on RH), MAX_DRAWDOWN_PCT (30), MIN_LP_LOCK_PCT (70),
MAX_CREATOR_PCT (10), MAX_TAX_PCT (15).
Global: SCAN_EVERY_SEC (45), MAX_ALERTS_PER_HOUR (6), CLUSTER_MIN (3), CLUSTER_WINDOW_HOURS (24),
CLUSTER_LEAD_RATIO (2), ELSEWHERE_STRENGTH (30000), WIN_X (2), DROP_WARNINGS (1), TRACK_MISSED (1),
RH_ALLOW_UNVERIFIED (0), CHAINS (solana,robinhood), ROBINHOOD_GECKO_NETWORK (auto-detected).

## 10. Troubleshooting
- No alerts for a while: normal, the filters are strict. `/status` shows why coins were rejected.
- No Robinhood alerts: run `/selftest`. If GoPlus or GeckoTerminal shows a cross, that is the reason.
- Commands not answering: make sure only ONE copy of the bot is running (a second deploy causes Telegram "409 Conflict").
- Stats show few calls: use `/calls` to confirm calls are being saved; peaks fill in as time passes.

## Notes
Signal prices are what DexScreener shows at alert time. Not financial advice. Most memecoins go to zero.
