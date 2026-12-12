# tradebot: simulation-first crypto trading framework

Everything runs on **simulated money** by default. Real orders exist only for scheduled bots,
and they are **locked** (`allow_real_orders = false` in `config.toml`).
The goal is to find out whether a strategy has any real edge, after fees, before risking anything.

## Quick start (Windows)

Double-click **`start.bat`**. The first time, it installs what it needs (a minute or two). Then
the **dashboard** opens in your web browser. It runs in the background (no window), so scheduled
bots keep trading after you close the browser. To shut everything down: **⚙ Settings → Shut down**,
or `tools.bat` → **X**.

Along the top are tabs: **Test** (try settings on past prices or a demo market), one tab per
**scheduled bot**, **+** to make a new one, and **⚙ Settings** (connections, start with Windows,
the real-order lock).

On the Test tab:

1. **Coins**: any combination of BTC, ETH, DOGE, SOL, XRP, ADA, BCH, ZEC and BNB (all tradable
   on Robinhood in the US; BNB not in New York). With more than one coin, the starting wallet is
   split equally, one wallet per coin, and the dashboard shows the combined total, a row per coin,
   and a chart tab per coin.
2. **Decide every**: days + hours + minutes + seconds, added together. `1` day and `6` hours means
   the bot makes one buy/sell decision every 30 hours. (Stop-losses are still checked every few
   seconds.)
3. **Strategy**: **Trend team** (recommended) has three trend rules voting: the 50-day trend
   (with a 2% buffer), a 3-day vs 50-day average crossover, and 33-day breakouts. It's in
   whenever any of them says the coin is rising, and out when none do. Two safeguards are
   built in: **BTC signal** (ETH and DOGE are only held while BTC is also in an uptrend) and
   **volatility sizing** (each buy is sized so the coin's typical yearly swing is about 50%:
   calm coins get close to the full amount, jumpy ones less). Live ETH/DOGE runs also watch
   BTC's price for the signal; the Demo skips it (its made-up markets have no matching BTC).
   **Trend + crash** is Trend team plus Crash bounce trades with the money Trend team leaves in
   cash; with 1-hour decisions it beat Trend team in testing (see `STRATEGY_RESULTS.md`).
   Each rule is also available on its own under "The team members on their own". **Crash bounce** (buy after a 15%+ fall in 24 hours, sell at +10% or after 3 days;
   use 1-hour decisions) is there too. Other short-term rules were tested and dropped: see
   `STRATEGY_RESULTS.md`. The "If you'd just held" box
   shows the yardstick. 1-day decisions are the default: these rules follow multi-week trends,
   so checking once a day is plenty.
4. **Starting wallet**: simulated dollars for a new wallet.
5. **Live prices from**: Robinhood (needs your API key, set up with tools.bat → K and checked
   with tools.bat → T; key setup is not on the dashboard), Coinbase (no key), Demo (an endless made-up market with one price per
   simulated minute, replayed at full speed until you press Stop: about 10 simulated years
   every 4 to 6 minutes per coin), or
   **Past prices**: test your settings on real history (1 week up to all of it) in seconds.
   Pick a test period and the cost per buy + sell (Robinhood measured ~1.9%). This is the fast
   way to find what works. Use live paper trading as the final check.
6. Press **Run**. **Stop** pauses it; the wallet is saved.

Each combination of price source, coin, interval and strategy has its own saved wallet, so
switching settings and back picks up where you left off. Tick "Start a fresh wallet" to erase one.

The price chart has **LIVE, 1D, 1W, 1M, 3M, 1Y and ALL** buttons, like the Robinhood app, and
works even when the bot isn't running. LIVE shows the live buy price and sell price as two lines
(the gap between them is what a round trip costs). Longer ranges use Coinbase's public price
history, since Robinhood's API doesn't provide history. Your bot's buys (▲) and sells (▼) are
marked on every range.

**Coins vs just holding** compares your wallet, counted in coins, with the coins your starting
money would have bought at the start and held. Positive means the strategy has grown your coin
stack; negative means holding would have left you with more coins.

The box above the Run button shows what buying then selling costs right now. Every trade has to
gain more than that to make money.

**`tools.bat`** has everything else: backtests, Monte Carlo tests, the strategy optimizer (O),
Robinhood key setup (K) and connection test (T).

The `data/` folder includes real price history to November 16, 2026: hourly for all nine coins
(back to each coin's start on Binance, 2017–2020), and 1-minute from January 2025 for BTC, ETH
and DOGE. Past-price tests at 1 hour and up work offline for every coin; minute-level tests for
the other six download from Coinbase (needs internet). If Coinbase has no past prices for a coin
in a live run, the bot warms up from the bundled history instead.

Short-term strategies (dip trading, RSI dips, swing trading) were removed from the dashboard:
at Robinhood's ~1.9% per buy + sell they lost money in every test. See `STRATEGY_RESULTS.md`.

## Scheduled bots (the + tabs)

Press **+** to make a bot. Each one has:

- a **name** (click it to rename, any time),
- **coins**, **decide every** (at least 1 minute) and a **strategy**, like the Test tab,
- an **exchange**: Robinhood or Coinbase. Its prices drive the bot, and your real account
  balance shows at the top of the tab (cash, each coin and the total, refreshed every minute),
- a **wallet amount**: the dollars this bot manages, split between its coins. A new bot fills
  in your account's balance; you can type any amount. Several bots can share one account.
- **Real orders** (off): see below.

Press **Start** and the bot runs in the background until you press Stop. Its buys and sells show
as ▲ ▼ on the chart, in the buy/sell history and in the activity log, including everything it did
while the page was closed. When the dashboard starts again (for example when you sign in), every
bot that was running carries on from its saved wallet.

**Start with Windows** (Settings, on by default once you have a bot) adds one entry to your user's
startup list (`HKEY_CURRENT_USER\...\Run`, visible in Task Manager → Startup apps). It needs no
admin rights. It starts when you **sign in**, not before. If the computer sleeps, bots pause and
then catch up: a decision that was due happens at the first price after waking.

Changing a bot's coins, interval, strategy, exchange, amount or real/simulated money starts a fresh
wallet (it asks first). Bots are saved in `bots/<id>/`.

### Real orders (locked)

A bot only places real orders when **all** of these are true:

1. `allow_real_orders = true` under `[live]` in `config.toml`. It ships as `false` and is
   re-read before every order, so setting it back to `false` stops real orders immediately.
2. That bot's **Real orders** switch is on (you type REAL to confirm). A bot with real orders
   on gets a red **REAL** tag and a red banner.
3. Your API key has order permission (the read-only keys described below can't trade).

Each real buy is capped at `max_order_usd` (default $100; sells are never capped). A real bot can
only spend cash it was given; it never sells coins it didn't buy. It books exactly what the
exchange filled (price, amount, fee). If an order fails, nothing is booked and the bot tries again
at its next decision; the error shows on the tab and in the log. A real bot won't start unless your
account has enough cash for its amount (minus what other real bots have set aside).

The order code (Robinhood and Coinbase market orders) is in `tradebot/live/accounts.py` and is
tested only against simulated exchanges; it has never sent an order to a real account.

## Coinbase API key (for Coinbase bots)

⚙ Settings → Coinbase. Create a **Secret API key** on the Coinbase Developer Platform with only
**View** permission and the **ECDSA** signature algorithm, download it, and paste the file's
contents. It's saved in `.env` with your Robinhood key.

## Robinhood API key (for live Robinhood prices)

Set it up in **⚙ Settings → Robinhood** (or `tools.bat` → **K**, then **T** to test).

1. Create a key pair. The private key stays in `.env` on your computer; you get a **public key**.
2. Log in at robinhood.com on a computer (the classic web version), open your crypto account
   settings, find the API section, add a key, and paste the public key. **Turn on the read
   permissions only** (market data, plus accounts and holdings so scheduled bots can show your
   balance). Leave "place orders" off.
3. Paste the API key Robinhood shows you, and press **Test connection**. It shows a live price and
   your account balance. If prices work but the balance doesn't, the key is missing the
   accounts/holdings read permissions.

Replacing the key pair is in a separate section that asks you to type REPLACE, because your
current API key stops working when you do.

Notes:
- Robinhood's API has no price history, so the warm-up prices loaded at startup come from
  Coinbase's public data. Live prices and every simulated fill use Robinhood's quotes.
- When you press Run, the bot loads enough past prices for its strategy straight away (e.g. 50
  days for "Follow the long trend"), so it can decide from the first minute, whatever interval
  you pick.
- Past-price tests with decisions every hour or longer use the history bundled in `data/` and
  work offline. Shorter intervals download detailed prices from Coinbase (needs internet); with
  1-minute decisions you can test up to about 4 weeks.
- Bots only trade while the dashboard is running. If the computer sleeps, they carry on from
  the next price they get.

## Manual setup

```bash
python -m venv .venv && source .venv/bin/activate     # Windows: .venv\Scripts\activate
pip install -r requirements.txt
python -m pytest -q tests                             # checks the accounting adds up
```

Needs Python 3.11 or newer.

## Commands

| Command | What it does |
|---|---|
| `python run.py list` | Show available strategies and their settings |
| `python run.py backtest` | Run one strategy on one simulated year; saves a chart, every trade, every fill |
| `python run.py backtest -s breakout --seed 7` | Different strategy, different simulated market |
| `python run.py compare` | All strategies on the same market, side by side |
| `python run.py montecarlo --runs 300` | Every strategy on 300 different simulated markets |
| `python run.py download --symbol BTC/USDT --since 2022-01-01` | Real price history (needs `pip install ccxt` and internet) |
| `python run.py backtest --csv data/BTC_USDT_1h.csv` | Backtest on real history |
| `python run.py montecarlo --csv data/BTC_USDT_1h.csv` | Shuffle chunks of real history into 200 alternate versions of it |
| `python run.py open` | Start the dashboard in the background if needed, and open it (what start.bat does) |
| `python run.py stop` | Shut down the background dashboard and its scheduled bots (wallets saved) |
| `python run.py web` | Run the dashboard in this console window instead (closing the window stops it) |

Add `--balance 500` to any command to change the starting balance. Results go in `results/`.

## How it works

```
price data ─► strategy ─► risk manager ─► simulated exchange ─► metrics & reports
             "what I want"  "what's allowed"  balances, fees, slippage
```

- **Simulated exchange** (`tradebot/exchange.py`): a cash balance (USDT) and a coin balance (BTC).
  Long-only spot, like a normal exchange account. Every fill pays the fee and the slippage set in
  `config.toml`, and orders below the exchange minimum are rejected.
- **Strategies** (`tradebot/strategies/`): at each bar's close a strategy says what fraction of the
  account it wants in the coin. Starters: `buy_and_hold` (the benchmark), `ma_crossover`,
  `rsi_reversion` and `breakout`.
- **No looking ahead**: decisions made at a close are filled at the *next* bar's open. Stop-losses
  are checked against each bar's low, and if the price gaps through the stop, the fill is at the
  worse price.
- **Risk manager** (`tradebot/risk.py`): position cap, stop-loss, take-profit, a daily loss limit
  (sells and pauses until tomorrow), a max-drawdown kill switch (sells and stops for good), and a
  cooldown after stop-outs. The buy-and-hold benchmark is exempt so it stays a pure yardstick.
- **Simulated markets** (`tradebot/data.py`): fat-tailed random walks that switch between bull,
  bear and sideways regimes, with crypto-like volatility. They're deliberately neutral: there's no
  hidden pattern for a strategy to find beyond the regimes, so a strategy that "wins" here mostly
  got lucky, and one that loses badly here has a real problem (usually fees).

## Reading the results

The numbers that matter most:

- **Beat buy & hold in**: in what share of markets the strategy ended up ahead of just holding.
  If it isn't clearly above 50%, the strategy isn't adding anything.
- **Median return** and **Bad case (5th pct)**: the typical outcome and a realistic bad year.
  Ignore the "Good case"; it's the one that tempts people.
- **Max drawdown**: the biggest peak-to-bottom drop. Ask whether you could watch that happen and not
  intervene.
- **Fees as % of starting balance**: strategies that trade often can pay 10–20% a year in fees,
  which is enough to sink an otherwise decent idea.

A strategy is worth taking further only if it holds up on Monte Carlo runs **and** on real history,
with settings you didn't tune to fit that same history.

## Adding your own strategy

```python
# tradebot/strategies/builtin.py
class MyStrategy(Strategy):
    name = "my_strategy"

    def __init__(self, lookback: int = 30):
        super().__init__(lookback=lookback)
        self.lookback = lookback

    @property
    def warmup(self):
        return self.lookback

    def prepare(self, df):                 # compute indicators once, past data only
        self._mom = df["close"].pct_change(self.lookback).to_numpy()

    def signal(self, i):                   # 1.0 = in, 0.0 = out, None = no change
        return 1.0 if self._mom[i] > 0 else 0.0
```

Then add it to `STRATEGIES` in `tradebot/strategies/__init__.py` and give it a `[strategies.my_strategy]`
section in `config.toml`.

## Version and backups

The version number is the single line in `VERSION` (for example `1.0.0`). The dashboard shows
it under Settings → Background bots, and `python run.py --version` prints it. Bump it with each
release: the last number for fixes, the middle one for new features, the first for big changes.
Update checks can compare it with the `VERSION` file in the GitHub repo.

The code is backed up to a private GitHub repo. These are never committed (see `.gitignore`):
`.env` (API keys), `bots/` (live wallets, logs and bot settings) and generated folders. Back up
`bots/` separately if you want to keep the bot history.

## Files

```
start.bat              opens the dashboard
tools.bat              backtests and Robinhood key setup
run.py                 command line
config.toml            all settings
tradebot/
  exchange.py          simulated exchange: balances, fees, slippage, fills, round trips
  engine.py            bar-by-bar backtest loop
  risk.py              stop-loss, limits, kill switch
  data.py              simulated markets, CSV loading, bootstrap, ccxt download
  metrics.py           return, Sharpe, drawdown, win rate, fees...
  montecarlo.py        many-market testing (uses all CPU cores)
  report.py            text summaries, CSVs, charts
  strategies/          strategy interface and starter strategies
  live/feeds.py        Robinhood (read-only, signed), Coinbase public, and replay price feeds
  live/paper.py        paper-trading loop with saved simulated wallets
  web/                 the dashboard (local web server + page); web/bots.py = scheduled bots
  live/accounts.py     reading Robinhood/Coinbase balances, and the locked real-order path
  live/credentials.py  key generation and .env loading
  system.py            background running, start with Windows, one-dashboard-at-a-time lock
tests/                 accounting and no-look-ahead checks
```

## Not built (deliberately)

- **Unlocked real order placement.** It exists for scheduled bots but ships locked (see "Real
  orders" above). A self-check fails if order code appears anywhere except
  `live/accounts.py`, or if `config.toml` ships unlocked.
