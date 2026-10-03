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
- `/stats`  win rate, 2x rate, rug rate at 1h / 6h / 24h
- `/recent` last 10 signals and how they did

## 5. How to judge it before automating
Let it run 2 weeks (aim for 100+ signals). Check /stats:
- Median 1h/6h return above 0, and
- -70% rate low (under ~25%), and
- You could actually have entered near the signal price.
If not, tune filters (env variables below) and restart the test.

## Tunable filters (env variables)
MIN_LIQUIDITY_USD, MIN_VOLUME_H1_USD, MIN_AGE_MIN, MAX_AGE_HOURS,
MIN_BUYS_H1, MIN_BUY_SELL_RATIO, MAX_FDV_USD, MAX_H1_PCT, SCAN_EVERY_SEC,
MIN_SCORE (default 50), MAX_TOP_HOLDER_PCT (default 20, biggest single wallet),
MAX_TOP10_PCT (default 50, top 10 wallets combined)

Holder checks use RugCheck data and exclude liquidity pool accounts. If
RugCheck has no holder data for a token, it passes with a note.

## Notes
- Signal prices are what DexScreener shows at alert time. Real fills
  have slippage, so results here are optimistic.
- Not financial advice. Most memecoins go to zero.
