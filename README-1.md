# Solana Signal Bot (alerts only, no trading)

## 1. Get your Telegram details (phone)
1. In Telegram open @BotFather -> /newbot -> copy the **BOT_TOKEN**.
2. Open your new bot and press Start.
3. Message @userinfobot to get your numeric **CHAT_ID**.

## 2. Put the code on GitHub (phone browser)
1. Create a GitHub account, then a new **private** repo.
2. Use "Add file -> Create new file" for: `bot.py`, `requirements.txt`.
   Paste the contents of each.
3. Do NOT upload tokens or keys. They go in the host's settings.

## 3. Deploy on Railway (or Render)
1. New Project -> Deploy from GitHub repo.
2. Variables tab, add:
   - `BOT_TOKEN` = your token
   - `CHAT_ID` = your id
3. Start command: `python bot.py`
4. Add a Volume mounted at `/data` and set `DB_PATH=/data/signals.db`
   so your signal history survives restarts.

You should get "Signal bot online" in Telegram.

## 4. Commands
- `/stats`  win rate, 2x rate, rug rate at 1h / 6h / 24h (split by Meme mode / Trend mode)
- `/recent` last 10 signals and how they did
- `/watch word`  catch NEW coins named after a hot meme, e.g. `/watch cat`
- `/unwatch word`  remove it
- `/watchlist`  show what you're watching

## Meme mode (catching new coins early)
Trend mode needs a coin to have some history. Meme mode is for brand-new coins
riding a viral meme, so it uses lighter filters (min liquidity $5K, 20+ buys,
age 3 min to 12 h). A coin only gets meme mode if:
1. Its name/symbol matches a word on your /watch list, or
2. 3+ tokens with the same name launched in the last 6 hours (copycats =
   a viral meme) and it has the most volume of them.
Rug and holder checks still apply. Alerts show X search links so you can
confirm the meme is actually popular and that it's the original coin.
Tip: when a meme starts trending on X, /watch its name right away.

## 5. How to judge it before automating
Let it run 2 weeks (aim for 100+ signals). Check /stats:
- Median 1h/6h return above 0, and
- -70% rate low (under ~25%), and
- You could actually have entered near the signal price.
If not, tune filters (env variables below) and restart the test.

## Tunable filters (env variables)
MIN_LIQUIDITY_USD, MIN_VOLUME_H1_USD, MIN_AGE_MIN, MAX_AGE_HOURS,
MIN_BUYS_H1, MIN_BUY_SELL_RATIO, MAX_FDV_USD, MAX_H1_PCT, SCAN_EVERY_SEC,
MIN_FDV_USD (100000), MAX_FDV_USD (50000000),
Anti-dump trend filters: MIN_M5_PCT (-2), MIN_H1_PCT (2), MIN_H6_PCT (0),
MIN_H24_PCT (-15), MIN_VOL_ACCEL (1.2).
MIN_SCORE (default 50), MAX_TOP_HOLDER_PCT (default 20, biggest single wallet),
MAX_TOP10_PCT (default 50, top 10 wallets combined)

Meme mode: EARLY_MIN_LIQ (5000), EARLY_MIN_VOL_H1 (5000), EARLY_MIN_BUYS_H1 (20),
EARLY_MIN_BUY_SELL (1.2), EARLY_MIN_AGE_MIN (3), EARLY_MAX_AGE_HOURS (12),
EARLY_MIN_M5_PCT (-5), EARLY_MAX_H1_PCT (1000), MIN_SCORE_EARLY (40),
CLUSTER_MIN (3), CLUSTER_WINDOW_HOURS (6)

Holder checks use RugCheck data and exclude liquidity pool accounts. If
RugCheck has no holder data for a token, it passes with a note.

## Notes
- Signal prices are what DexScreener shows at alert time. Real fills
  have slippage, so results here are optimistic.
- Not financial advice. Most memecoins go to zero.
