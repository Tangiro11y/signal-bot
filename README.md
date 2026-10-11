# MoonScout Signal Bot v3.0 — Solana + Robinhood Chain (signals + paper wallet)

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
5. v2.1+ automatically rebuilds every call's peak ONCE on first start (fixes the "insane x" bug). Give it ~30 minutes, then check `/stats`. You can force it any time with `/recalc`.

## 5. What an alert contains
- Chain, score, **market cap at call**, liquidity (and % of market cap), volume, buys/sells,
  **unique buyers**, security notes, links.
- Under the alert the bot **keeps replying** as the coin runs: 2x, 3x, 5x, 10x, 20x, 30x, 50x, 100x...
  e.g. "up 5.2x since I called it, market cap $120K -> $624K, ATH so far 5.4x".
  If it jumps from 2x straight to 6x you get one message for the 5x level.
- Drop warnings (on by default): "down 50% / 80% since I called it" and "gave back 50% / 75% from its peak".


## 5b. Conviction score (information only since v3)
Every call still gets a conviction number (0-100) and a tier (A 90+, B 82-89, C 75-81, under 75). It is shown in `/stats`
but it NO LONGER decides what the paper wallet buys: on the bot's own history it was not a reliable predictor.

## 5c. Paper wallet v3 (demo trading with virtual money)
Starts with $1,000 (PAPER_START). Real prices, fake money, deliberately pessimistic costs (1% fee + 1.5% lag + price impact).
**What it trades (rule taken from the bot's own 627 calls, where these buckets won far more often):**
- Solana only (Robinhood calls are watch-only: most of them were rugging within hours).
- Coin age 30 minutes to 3 hours, liquidity $40K to $150K.
- Every alert says either "Paper trade: eligible" or "Watch only" with the reason.
**Confirmation entry:** an eligible call is NOT bought at the call. After 10 minutes the bot checks the coin again and
buys only if the price is still at or above the call price, liquidity is still at least 85% of what it was, it is not
dumping right now, and it has not already run past 1.8x. Otherwise it tells you why it skipped. It gives up after 20 minutes.
**Size and exits:** 2% of the wallet per trade (about 1% at risk even if a stop gaps to -50%). Sell 60% at 2x, the last 40% rides a
25% trailing stop. Stop-loss -25%, break-even stop after 1.5x. Exits at once if liquidity falls 30% below the entry
liquidity (rug warning). Open positions are checked every 15 seconds. Stale (6h no momentum) and 72h limits still apply.
**Safety limits:** max 3 new trades a day, 4 open at once, 30% of the wallet in positions. **Circuit breaker:** 3 losing
trades in a row, or 8% of the wallet lost in 24h, pauses new auto trades for 24h (open ones are still managed, calls continue).
Manual control still works: Close 100% / Close 50% / Auto-exit buttons, `/close SYMBOL [50]`, `/close all`, `/auto SYMBOL off`,
`/buy SYMBOL [usd]` (manual buys use the old A/B/C tier sizes and ignore the breaker).
Wallet commands: `/wallet`, `/positions`, `/pnl`, `/trades`, `/resetwallet confirm [amount]`. After upgrading you may want
`/resetwallet confirm` for a clean v3 record. Paper trading is more optimistic than real trading: believe it only after 50+ trades.

## 5d. Learning loop: /lab and /export
`/lab` compares rule sets on your real call history (v3 rule, age only, liquidity only, old conviction rule, score 80+, chains).
`/export` (calls), `/export trades`, `/export missed` send CSV files to the chat. Send those files to Claude to find which rules
really work, instead of guessing from screenshots.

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
- `/wallet` `/positions` `/close` `/buy` `/auto` `/pnl` `/trades` `/resetwallet` paper wallet (section 5c).
- `/lab` compare rule sets on your real calls. `/export [trades|missed]` send your data as a CSV file (section 5d).
- `/recalc` rebuild every call's peak safely (also runs once automatically).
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
last-2-hour high (no catching dumps); no wash-like volume (1h volume over 60x liquidity) and no bot churn (over 12 buys per unique buyer); no vertical chase candles; not dumping now; rising 1h/6h; volume not fading; more buys than sells.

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

Paper wallet: PAPER (1), PAPER_START (1000), PAPER_CHAINS (solana), PAPER_MIN_AGE_MIN (30), PAPER_MAX_AGE_MIN (180),
PAPER_MIN_LIQ (40000), PAPER_MAX_LIQ (150000), PAPER_SIZE_PCT (2), PAPER_CONFIRM_MIN (10), PAPER_CONFIRM_WINDOW (10),
PAPER_CONFIRM_MAX_X (1.8), PAPER_CONFIRM_LIQ (85), PAPER_CANCEL_X (0.8), PAPER_LIQ_DROP_PCT (30), PAPER_TICK_SEC (15),
PAPER_LOSS_STREAK (3), PAPER_DAY_LOSS_PCT (8), PAPER_PAUSE_H (24), PAPER_MAX_PER_DAY (3), PAPER_MAX_OPEN (4),
PAPER_MAX_EXPOSURE_PCT (30), PAPER_MAX_POOL_PCT (2), PAPER_FEE_PCT (1), PAPER_LAG_PCT (1.5), PAPER_STALE_H (6),
PAPER_MAX_HOLD_H (72). Set PAPER=0 to turn auto paper trading off. To test Robinhood paper trading later: PAPER_CHAINS=solana,robinhood.

## What changed in v3
- Paper trades now follow a data-based rule (age + liquidity band, Solana, confirmation entry) instead of the conviction score.
- Faster exits (15s), liquidity-drop exit, 25% stop, smaller size, daily limit, circuit breaker.
- `/missed` no longer shows impossible glitch prices (one-time cleanup on start); `/lab` and `/export` added.

## About the "insane x" bug (fixed)
Chart data from GeckoTerminal sometimes quotes the other side of the pair (upside-down prices) or has a single glitch
candle. One such candle could make a coin look like 1,000,000x. Now chart data is only used if it matches the price at
the call, a candle's high is capped at 1.5x its body, and a sudden 8x jump on thin liquidity is ignored.

## 10. Troubleshooting
- No alerts for a while: normal, the filters are strict. `/status` shows why coins were rejected.
- No Robinhood alerts: run `/selftest`. If GoPlus or GeckoTerminal shows a cross, that is the reason.
- Commands not answering: make sure only ONE copy of the bot is running (a second deploy causes Telegram "409 Conflict").
- Stats show few calls: use `/calls` to confirm calls are being saved; peaks fill in as time passes.

## Notes
Signal prices are what DexScreener shows at alert time. Not financial advice. Most memecoins go to zero.
