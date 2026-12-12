# Strategy test results

Tested on real hourly price history for BTC, ETH and DOGE (Binance, included in `data/`),
charging **1.9% per buy + sell**, which is Robinhood's cost as measured by this bot.

## How the test was set up

- **Tuning period:** July 2019 – December 2023. About 4,000 combinations of settings were tried.
- **Check period:** January 2024 – November 2026. The tuning never saw this data, and only these
  results count. Over this period, just holding returned BTC +69%, ETH −12% and DOGE −26%
  (+11% on average).
- **One setting per strategy,** which had to work on all three coins at once, so it couldn't be
  a lucky fit to a single coin.

Rerun it any time with `tools.bat` option **O** (or `python run.py optimize`).

## Results on the check period

| Strategy (dashboard name) | Avg return | Just holding | Beat holding | Worst drop | Trades/year |
|---|---|---|---|---|---|
| Follow the long trend (50-day average, 2% buffer) | **+56 to +64%** | +11% | 2 of 3 coins | 68% | 5–7 |
| Trend crossover (3-day vs 50-day average) | **+46%** | +11% | 3 of 3 coins | 71% | 6 |
| Buy breakouts (33-day high / 17-day low) | +42 to +91% | +11% | 2 of 3 coins | 67% | 4 |
| Buy deep dips (daily RSI) | +30% | +11% | 2 of 3 coins | 34% | 1 |
| Swing (buy a dip, sell at a target) | **−7 to −12%** | +11% | 0–1 of 3 | 82% | 1 |
| **The old settings** (hourly decisions) | **−53% to −99%** | +11% | 0 of 3 | up to 99% | 9–92 |

## What it means

1. **Trading costs were what made the old settings lose money.** At 1.9% a round trip,
   strategies that traded dozens of times a year lost 50–99%. Every winner trades only about
   5–7 times a year.
2. **Watching a ~50-day trend won consistently.** The best settings for every strategy and
   interval landed near the same 50-day horizon, and nearby settings worked too. That's a
   sign of a real pattern rather than a lucky number.
3. **The 2% buffer zone matters.** Without it, the same trend strategy lost money, because
   small wiggles across the average triggered a costly buy and sell each time.
4. **These strategies are protection, not magic.** In strong up years (2021, 2023, 2024) they
   made less than just holding, because they're in cash part of the time. In down years (2022,
   2025–26) they lost far less or gained. Over the whole cycle they came out ahead.
5. **The old safety settings hurt.** The 5% stop-loss, 5% daily loss limit and 30% shutdown cut
   the trend strategies' results from about +50% to +2–14%. Each early exit costs the spread,
   and the bot then buys back higher. They're now off by default in `config.toml`; the trend
   strategies' own sell rules act as the exit. Drops of 60–70% still happened on DOGE and ETH,
   so only use money you can afford to see fall that far.
6. **Swing trading (buy a dip, sell at +X%) lost money.** It does well until a dip turns into
   a crash (DOGE fell 80%+), then it holds all the way down. It's kept in the dashboard
   labeled "experimental".

## Caveats

- Past results don't guarantee future ones. Three coins over about seven years is a modest sample.
- The history is from Binance. Robinhood's prices track it closely, but its spread varies by
  coin and time of day; this test assumed 1.9% throughout.
- At lower costs (0.2% round trip) the same strategies did about twice as well, and they stayed
  profitable up to about 3% per round trip.


## Frequent trading (tested November 2026)

On real 1-minute prices for BTC, ETH and DOGE (tuned on 2025, checked on January–November
2026), 31,560 tests compared strategies that trade from a few times a week to 50+ times a day:

| Cost per buy + sell | Settings trading 5+ times a day that made money in 2026 |
|---|---|
| 0% (no costs at all) | 5.6% |
| 0.1% | 0 of 1,013 |
| 0.2% | 0 of 1,013 |
| 1.9% (Robinhood) | 0 of 1,013 |

Even picking the best setting after seeing 2026, nothing that traded 5+ times a day made money
at any realistic cost. Short-term moves are too small and too unpredictable to clear the cost of
a trade again and again.

The most active strategy that held up is the **dip scalper** (buy after a 4% drop within an hour,
sell at +2%, cut the loss at −1%; roughly every other day per coin). With all 3 coins over the
year to November 2026:

| Cost per buy + sell | Result | Just holding (avg of 3) | Worst drop |
|---|---|---|---|
| 0.2% | +1.9% | −43.8% | 10% |
| 1.9% (Robinhood) | −56% | −43.8% | 56% |

So at low cost it protected the wallet very well in a falling market, but it did not make much
money. At Robinhood's cost it lost more than just holding.


## Trend + dips (combined), the recommended strategy

Long-term layer: 74% of the wallet's maximum position while the 50-day trend is up (2% buffer),
none when it's down. Short-term layer: the rest buys 4% dips within an hour, sells at +2%, stops
at −0.6%. Decisions every minute. Tuned on 2025, checked on January–November 2026:

| Cost per buy + sell | Dip layer On | Long trend alone | Just holding |
|---|---|---|---|
| 0.2% | **+12.1%** (all 3 coins positive), worst drop 17% | +11.5%, worst drop 23% | −31% |
| 0.5% | +6.4% | +10.0% | −31% |
| 1.9% (Robinhood) | −14.5% | +2.9% | −31% |

Every version with the dip layer active lost money at 1.9%, so **Auto** turns it on only while a
buy + sell costs 0.6% or less. Over the year to November 2026, all 3 coins, in the dashboard:

| Cost | Auto chose | Result | Buys + sells | Just holding (avg) | Worst drop |
|---|---|---|---|---|---|
| 0.2% | dips on | **+9.2%** | 446 | −43.8% | 12% |
| 1.9% | dips off | **+1.0%** | 32 | −43.8% | 17% |


## Trend team (the dashboard's main strategy since November 16, 2026)

Long trend + Trend crossover + Breakouts, voting. $1,000 split across BTC, ETH and DOGE, 1.9%
per buy + sell, hourly history to November 12, 2026:

| Version | All history | Last 2 years | Last year |
|---|---|---|---|
| **Team, "any" vote, 1-day decisions** | $42,212 (+50.9%/yr) | +1.8% | +3.3% |
| Team, "any" vote, 4-hour decisions | $42,613 (+51.0%/yr) | +7.9% | +5.0% |
| Long trend only, 1 day | $49,397 (+53.5%/yr) | −3.4% | −4.2% |
| Trend crossover only, 1 day | $43,990 (+51.6%/yr) | +1.1% | −3.0% |
| Breakouts only, 1 day | $28,308 (+44.2%/yr) | −10.7% | −1.5% |
| Team, "average" / "majority" / "all" | $33,823–44,328 | −17% to −1.7% | −9.2% to +1.7% |

Year by year (team "any", 1 day): 2017 +82%, 2018 −42%, 2019 +24%, 2020 +290%, 2021 +799%,
2022 −42%, 2023 +5%, 2024 +168%, 2025 −41%, 2026 (to Nov 12) −4%.

Over all history, combining didn't raise returns: every version lands near +50% a year, mostly
from 2017–2021. "Any" was the most consistent recently (the only version positive over both the
last 2 years and the last year at both intervals), which is why it was chosen. Gains are lumpy:
big in boom years, losses in down years.


## Trend team upgrade: BTC signal + volatility sizing (November 16, 2026)

Tested ideas (tune 2017–2022, check 2023–Nov 2026, $1,000 split, 1.9% cost, daily):
rotating into the strongest coin (worse in 98–100% of 120 setups), selling into peaks with
trailing stops / profit ladders / stretch sells (cut the big runs; no better on the check),
flat-market filters (missed the start of good runs). Two ideas helped and are now built in:

- **BTC signal**: ETH and DOGE only while BTC is in an uptrend (50-day rule, 2% buffer).
- **Volatility sizing**: size each buy so the coin's yearly swing is ~50% (60-day measure).

| Period | Previous Trend team | Upgraded | Just holding |
|---|---|---|---|
| All history | $42,212 (worst drop 81%) | **$87,429 (56%)** | $15,225 |
| Last 2 years | $1,018 (41%) | $906 (39%) | $531 |
| Last year | $1,033 (21%) | $1,007 (18%) | $557 |

The long-run gain comes mostly from DOGE leaving crashes sooner. Over the last 2 years it's
slightly behind: BTC's downtrend kept it out of part of ETH's 2025 rally.


## All nine coins (Trend team, 1-day decisions, 1.9% cost, $1,000 per coin, data to Nov 16, 2026)

| Coin | All history | Holding | Last 2 years | Holding | Last year | Holding |
|---|---|---|---|---|---|---|
| BTC | $13,228 | $11,604 | $952 | $713 | $1,066 | $679 |
| ETH | $24,240 | $5,776 | $1,194 | $589 | $996 | $575 |
| DOGE | $224,818 | $23,485 | $611 | $154 | $958 | $361 |
| SOL | $16,601 | $29,544 | $537 | $328 | $762 | $513 |
| XRP | $1,129 | $1,943 | $1,392 | $1,071 | $884 | $427 |
| ADA | $9,710 | $955 | $817 | $217 | $792 | $304 |
| BCH | $1,139 | $551 | $700 | $483 | $693 | $415 |
| ZEC | $2,137 | $12,158 | $2,158 | $23,528 | $1,455 | $1,349 |
| BNB | $61,949 | $26,160 | $1,185 | $955 | $1,000 | $634 |

The strategy beat holding on every coin over the last year, and on 8 of 9 over two years. Over
all history it lost to holding on SOL, XRP and ZEC: coins whose biggest runs happened while BTC
was weak, so the BTC signal kept them out (ZEC's 2025 rally is the extreme case).

## Short-term strategies (added Nov 2026, for testing)

Four published intraday patterns, plus a team of all four ("in when any is in"; removed from the
dashboard after these tests, still in the code). The four are in the dashboard under "Short-term
(for hourly or faster decisions)". Settings are as published, not
tuned. Times are UTC.

| Strategy | Rule | Source |
|---|---|---|
| Bounce after sharp drops | last 2 h fell more than 2.5x the usual 2-hour move: buy, sell 2 h later | hourly mean reversion in BTC (larger moves reverse more) |
| Opening half-hour momentum | first half-hour of the day up: hold the last half-hour | Shen, Urquhart & Wang, *Financial Review* 2022 |
| Ride big days | up today by more than average + 1 std of daily moves (30 days): hold to midnight | Caporale & Plastun, momentum after abnormal days |
| Evening hours | hold 21:00-23:00 UTC daily | Quantpedia, "The seasonality of Bitcoin" (fees not reported) |

**Past year, hourly decisions, $1,000 per coin** (Nov 2025 to Nov 2026, a falling market:
just holding lost 31% on BTC, 41% on ETH, 63% on DOGE). Result after costs:

| Cost per buy + sell | Big days BTC / ETH / DOGE | Team | Evening hours | Bounce |
|---|---|---|---|---|
| 0% | +23 / +20 / +43% | +10 / +23 / +24% | +5 / +10 / +4% | -12 / +10 / +2% |
| 0.1% | +16 / +12 / +33% | -28 / -20 / -18% | -26 / -23 / -27% | -20 / -2 / -7% |
| 0.3% | +3 / -2 / +16% | -69 / -66 / -64% | -63 / -61 / -63% | -34 / -21 / -24% |
| 1.0% (Coinbase-ish) | -32 / -38 / -30% | -98% | -97% | -61 to -67% |
| 1.9% (Robinhood) | -61 / -66 / -63% | -99% | -99% | -84 to -86% |

Trades per year: big days ~65-75, bounce ~100-115, open momentum ~180-195, evening hours 364,
team ~440.

Takeaways:
- The patterns are real before costs: every one except opening momentum made money at 0% in a
  year when holding lost 30-60%.
- **Ride big days** is the only one that survives a realistic cost: profitable up to about
  0.3% per buy + sell, because it trades least and catches the biggest moves.
- The rest need costs under ~0.05-0.1% per round trip, which retail spot exchanges only offer
  at millions of dollars of monthly volume. At Robinhood's 1.9% they lose nearly everything.
- One year is a short test; check other periods before trusting any of these.

**Settings sweep (Nov 2026).** Ride big days (threshold 1 to 3 typical daily swings) and Bounce
(2-24 h drops of 2.5-5 swings, held 2 h to 7 days), each with and without an uptrend filter, on
BTC, ETH, DOGE, SOL and XRP: tuned on 2020 to Nov 2025, checked on the last year. At 1.9% per
buy + sell no setting made money in both periods; the best bounce setting made +8%/year in
tuning and lost 16% in the check year. At 1.0% the best was about +2%/year. Holding made
50-110%/year over the tuning years. Short-term trading needs costs near 0.3% or less.

## Crash bounce: the short-term rule that survived (Nov 2026)

**Search.** 28 entry signals (drops of 6-20% over 6/24/72 h, 1-7 day breakouts, big days of
5-12%, hourly RSI below 15-25, a fixed weekday start), each alone / only in the coin's uptrend /
only while BTC is in an uptrend, times 144 exits (hold 6 h to 7 days, +5/10/20% target,
5/10% stop, 5/10% trailing stop): 12,096 settings, 9 coins, hourly candles. Tuned on
2019-2022, kept only settings that made money on at least 5 of 9 coins in BOTH 2019-2022 and
2023 to Nov 2025, then checked once on Nov 2025 to Nov 2026.

**Winner:** buy after a fall of more than 15% in 24 hours; sell at +10% (over what was paid) or
after 72 hours. Its neighbours (15-20% drops, 1-7 day holds, any target) also pass, so it isn't
one lucky setting. Smaller drops (6-10%) lose: their bounces don't cover the cost.

App backtester, 1.9% per buy + sell, equal money in each of the 9 coins:

| Period | Yearly result | Coins positive | Just holding (per coin, yearly) |
|---|---|---|---|
| 2019-2022 (tuned) | +18.6% | 8 of 9 | -57% to +152% |
| 2023 to Nov 2025 (validation) | +19.5% | 9 of 9 | +27% to +177% |
| Nov 2025 to Nov 2026 (final check) | +0.5% | 3 of 9 (5 had no crash) | -68% to +29% |

By calendar year: 2019 +2.5%, 2020 +17.9%, 2021 +71.2%, 2022 +4.4%, 2023 +4.7%,
2024 +34.3%, 2025 +20.8%, 2026 (to Nov 16) +1.8%. At 1.0% cost: about +29% / +23% / +2%.

413 trades: 72% winners, average +2.9% after costs, median held 27 hours, money in the market
about 2.4% of the time.

**Risks.**
- Wins are capped near +8% after costs; a crash that keeps going loses 28-37% in 3 days
  (worst: SOL Nov 2022 (FTX) -37%, the May 2021 crash -29 to -33%, XRP Dec 2020 -30%).
- It needs crashes: in calm years it barely trades (2023: 6 trades on 9 coins).
- Spreads widen during crashes, so the real cost on those exact trades may be above 1.9%.
- It was picked from 12,096 settings; the validation period and the robust neighbours are
  the evidence it's real, but expect future results below the tested ones.

## Trend + crash: beating Trend team (Nov 2026)

**Idea (set before testing).** Trend team sits in cash about half the time, which is exactly
when Crash bounce trades. So: follow Trend team exactly (daily closes, BTC signal, volatility
sizing), and while it says cash, let Crash bounce use that money. Crash trades are sized like
Trend team's buys (jumpy coins get less). Hourly decisions.

App backtester, 1.9% per buy + sell, equal money per coin (yearly):

| Period | Trend team | Trend + crash | Coins where it beat Trend team |
|---|---|---|---|
| 2019-2022 (5 coins with enough history) | +61.1% | +65.8% | 4 of 5 |
| 2023 to Nov 2025 | +28.1% | +37.7% | 9 of 9 |
| Nov 2025 to Nov 2026 | -3.5% | -3.6% | 4 of 9 |

Worst drop of the equal-split wallet: 2019-22 -30.7% vs -31.1%; 2023-25 -35.1% vs -30.2%;
last year -20.6% vs -20.0%. Dashboard, BTC + ETH + DOGE, all history (Oct 2017 to Nov 2026):
Trend team +8,643% (worst drop 56%), Trend + crash +15,636% (worst drop 50%).

Notes:
- The first version bought crash trades all-in. It earned more in 2019-25 (+74% / +44% a year)
  but had a deeper worst drop in 2019-22 (-37%) and did worse in the last year (ZEC: crash
  trades three times the size of its trend trades). Sizing crash trades like Trend team's buys
  was chosen on the 2019-25 numbers (same or lower risk, more return than Trend team). The last
  year had already been looked at by then, so it's no longer an untouched check.
- With the crash part switched off it matches Trend team (checked), so the gain comes from the
  crash trades alone.
- Same risks as Crash bounce on those trades: capped wins, occasional -30% when a crash keeps going.

## Refining Trend + crash: earlier exits, dip entries, cooldowns (Nov 2026)

Prompted by live charts (late buys, buying a peak before a dip, whipsaws in choppy stretches).
Eight variants, chosen before testing, against plain Trend + crash. 9 coins, 1.9% cost, hourly,
equal money per coin. Judged on 2019-2022 and 2023 to Nov 2025; last year shown for interest.

| Variant | 2019-22 /yr | 2023-25 /yr | Last year | Worst drop 19-22 / 23-25 / last |
|---|---|---|---|---|
| Trend + crash (as is) | +65.8% | +37.7% | -3.6% | -31 / -30 / -20% |
| Trailing exit 15% below peak | +30.5% | +30.6% | -5.6% | -34 / -20 / -21% |
| Trailing exit 20% | +28.9% | +34.0% | -5.8% | -41 / -22 / -22% |
| Trailing exit 25% | +46.0% | +38.7% | -2.8% | -29 / -24 / -20% |
| Wait for a 5% dip to buy (max 7 days) | +63.8% | +29.1% | -1.6% | -31 / -30 / -16% |
| Wait for a 10% dip (max 7 days) | +61.4% | +28.7% | +0.7% | -30 / -27 / -14% |
| No new trend buy for 7 days after a sale | +64.1% | +37.2% | -0.6% | -31 / -29 / -18% |
| ... for 14 days | +63.4% | +35.2% | +2.9% | -31 / -28 / -17% |
| Faster trend (30-day rules) | +53.9% | +36.6% | -0.9% | -28 / -26 / -19% |

None beat the plain version in both judging periods, so it stays as is. Why:
- Trailing exits sell during the normal 15-25% pullbacks inside big bull runs, then can't get
  back in until the trend rules reset: they gave up half the 2019-22 return.
- Waiting for a dip often means never getting one in a strong run: buying at +7 days, higher.
- The dip and cooldown variants did help in the last (choppy, falling) year, which is what the
  live charts show; they cost return in trending years. A version that only uses them in choppy
  markets would need a reliable way to tell choppy from trending in advance.
The options stay in the code (trail, dip, cooldown_bars on trend_crash), off by default.

## Putting idle cash to work: seven add-ons to Trend + crash (Nov 2026)

Idea: Trend + crash holds cash about half the time (and part of the wallet during trends, due to
volatility sizing); use it to buy lower. Each add-on sized like Trend team's buys, 9 coins,
1.9% cost, hourly, equal money per coin. Judged on 2019-22 and 2023-25.

| Add-on (while trend is in cash unless noted) | 2019-22 /yr | 2023-25 /yr | Last year | Worst drop 19-22 / 23-25 / last |
|---|---|---|---|---|
| none (Trend + crash) | +65.8% | +37.7% | -3.6% | -31 / -30 / -20% |
| BTC + coin both -10% in 24 h: +10% or 3 days | +49.7% | +37.5% | -0.6% | -46 / -31 / -19% |
| 25% below 30-day high + daily RSI < 30: +15% or 10 days | +60.1% | +40.7% | -17.5% | -34 / -29 / -32% |
| 20% below 20-day average: back to average or 7 days | +59.8% | +44.2% | -14.2% | -37 / -28 / -30% |
| -8% in 24 h on 3x volume: +8% or 2 days | +59.2% | +36.3% | -5.3% | -40 / -30 / -22% |
| new 7-day high in a downtrend: 3-day low or 10 days | +65.1% | +31.7% | -19.6% | -37 / -30 / -30% |
| during trends: crash trades with the leftover cash | +65.4% | +39.0% | -3.0% | -31 / -30 / -20% |
| during trends: sell half at 50% above the 50-day average, re-buy at 25% above | +50.7% | +31.0% | -4.4% | -30 / -26 / -20% |

None is better in both judging periods without more risk; the crash top-up during trends is
about even (-0.4 / +1.3 points). Lesson: buying lower only pays after a true panic (a 15%+ fall
in a day). Slower declines keep declining, so "cheap" buys in a downtrend lose (see the last-year
column), and selling part of a run to buy back lower mostly means missing the rest of the run.

## Choppy-market detector and machine learning (Nov 2026)

**Choppy-market detector.** Efficiency ratio over 20 days (net move / total up-and-down path,
daily closes); below a threshold = choppy. While choppy, either delay new trend buys by 14 days
after the last trend sale, or skip them (crash trades still allowed). 9 coins, 1.9% cost:

| Variant | 2019-22 /yr | 2023-25 /yr | Last year | Worst drop 19-22 / 23-25 / last |
|---|---|---|---|---|
| Trend + crash | +65.8% | +37.7% | -3.6% | -31 / -30 / -20% |
| cooldown when ratio < 0.2 | +65.8% | +36.8% | -0.3% | -31 / -30 / -18% |
| cooldown when ratio < 0.3 | +63.4% | +37.2% | +2.8% | -31 / -29 / -17% |
| skip trend buys when ratio < 0.2 | +67.1% | +36.4% | +0.3% | -31 / -30 / -15% |
| skip trend buys when ratio < 0.3 | +64.2% | +34.8% | -2.0% | -31 / -29 / -16% |

About even in the judging periods (within 1-3 points), slightly smaller drops, better in the last
year (already seen before this test). Not adopted: no clear gain.

**Machine learning (walk-forward).** Gradient-boosted trees, 19 features (returns 1 h to 7 days,
volatility, RSI, distance from 20/50-day averages and the 30-day high, volume surge, hour, weekday,
BTC moves and trend), all 9 coins pooled, predicting the next 24 h. Each year traded with a model
trained only on data that ended before it. Buy when the forecast is over +2.5%, hold until 24 h
after the last such forecast, 1.9% cost. The model does find something (the hours it rated highly
moved 1.7-2.7% more than average in 24 h, every year), but not enough to beat the cost reliably:

| Year | Trend + crash (median coin) | Model (median coin) | Holding (median coin) |
|---|---|---|---|
| 2021 | +155% | -14% | +400% |
| 2022 | -16% | -45% | -64% |
| 2023 | +49% | -4% | +90% |
| 2024 | +46% | +20% | +107% |
| 2025 | +5% | +15% | -11% |
| 2026 (to Nov 16) | 0% | -3% | -43% |

Worse than Trend + crash in 4 of 6 years, and -45% in the 2022 bear market. Not adopted.

## What lower costs would do (Nov 2026)

Same strategies and settings, 9 coins, equal money per coin; cost per buy + sell varied.
Yearly results (worst drop of the combined wallet in brackets):

| Strategy | Cost | 2019-22 | 2023-25 | Last year | Trades/yr per coin |
|---|---|---|---|---|---|
| Just holding | any | +65.5% (-74%) | +81.4% (-50%) | -41.3% (-51%) | 0 |
| Trend team (1 day) | 1.9% | +61.1% (-31%) | +28.1% (-35%) | -3.5% (-21%) | 6 |
| | 0.5% | +67.9% (-26%) | +36.4% (-32%) | +2.0% (-18%) | |
| | 0% | +70.4% (-25%) | +39.6% (-31%) | +4.0% (-16%) | |
| Trend + crash (1 hour) | 1.9% | +65.8% (-31%) | +37.7% (-30%) | -3.6% (-20%) | 8-9 |
| | 0.5% | +78.9% (-30%) | +49.2% (-26%) | +3.0% (-16%) | |
| | 0% | +83.8% (-29%) | +53.6% (-24%) | +5.5% (-15%) | |
| Crash bounce | 1.9% | +19.5% (-26%) | +19.5% (-4%) | +0.5% (-5%) | 3 |
| | 0.5% | +32.8% (-23%) | +25.2% (-4%) | +2.8% (-5%) | |
| | 0% | +37.9% (-22%) | +27.4% (-4%) | +3.7% (-5%) | |
| Short-term team (removed) | 1.9% | -68% | -80% | -99% | ~430 |
| | 0.5% | -68% | -79% | -84% | |
| | 0% | +96.9% (-34%) | +44.8% (-34%) | +26.9% (-14%) | |

ML model (walk-forward, buy when the forecast beats cost + 0.6%), median coin per year
2021-2026: at 1.9% -14 / -45 / -4 / +20 / +15 / -3%; at 0.5% +252 / -49 / -20 / +88 / +4 / -5%;
at 0% +568 / -18 / +58 / +213 / +23 / -6%.

Takeaways: Trend + crash gains about 11-13 points a year going from 1.9% to 0.5%, with smaller
drops. The fast strategies only work near zero cost: the short-term team and the model are the
best performers at 0% and collapse by 0.5%. Settings were tuned at 1.9%; at lower costs a
re-tune (e.g. faster trend rules) might add more.

## Robinhood fee tiers (Nov 2026)

Robinhood's exchange-routed orders pay a fee by 30-day trading volume (taker 0.95% per side
under $10K, 0.75% to $50K, 0.25% to $250K, 0.15% to $500K, 0.125% to $1M, 0.10% to $5M; maker
roughly half). Through the API this needs v2 ("Place crypto orders with fee tiers"); our order
code uses v1 (market-maker routing, ~1.9% per round trip in the spread). API v2 orders are
charged the taker rate for now. Simulated: Trend + crash, BTC + ETH + DOGE, all history, $1,000,
each fill paying the tier earned by the account's trailing 30-day volume (all coins pooled),
plus 0.05% exchange spread per side:

| Pricing | End value |
|---|---|
| API v1 (today), ~1.9% per round trip | $157,359 |
| Fee tiers, taker rates (API v2 now) | $215,302 |
| Fee tiers, maker rates (if limit orders get maker pricing) | $254,722 |

The tiers only help once the wallet is large enough for the bot's own trading to reach them: in
this run its 30-day volume first passed $10K in Jan 2018, $50K in Mar 2020, $250K in Apr 2021,
$1M in Jul 2023. A $1,000 wallet pays the top 0.95% rate (the same as today) for a long time.

## Profit guards: sell before a winning run turns into a loss (Nov 2026)

Once a trend trade had been up by a set amount, sell when it falls back to break-even (purchase
price + 1.9%), or when it gives back part of its best gain. After such a sale, buy again only
once the trend rules reset, or (variants) as soon as the price makes a new high. 9 coins, 1.9%:

| Guard | 2019-22 /yr | 2023-25 /yr | Last year | Worst drop 19-22 / 23-25 |
|---|---|---|---|---|
| none (Trend + crash) | +65.8% | +37.7% | -3.6% | -31 / -30% |
| break-even once up 10% | +34.5% | +34.5% | -5.7% | -37 / -22% |
| break-even once up 20% | +65.3% | +34.5% | -4.6% | -31 / -29% |
| keep half the best gain, once up 10% | +16.5% | +26.8% | -4.5% | -27 / -16% |
| keep half, once up 20% | +25.6% | +33.9% | -3.7% | -39 / -20% |
| keep three quarters, once up 20% | +16.1% | +19.5% | -4.1% | -22 / -14% |
| break-even once up 10%, re-buy at a new high | +56.7% | +29.7% | -5.0% | -33 / -27% |
| keep half once up 10%, re-buy at a new high | +47.7% | +20.6% | -8.8% | -30 / -24% |
| keep half once up 20%, re-buy at a new high | +50.0% | +29.1% | -6.3% | -31 / -25% |

Every guard earns less. Some cut the 2023-25 worst drop (to -14 / -16%) but at the cost of a
third to half of the return. Crypto's big runs pull back 30-50% on the way up; a guard sells in
those pullbacks and misses the rest of the run, and the few big runs are where most of the profit
comes from. Re-buying at a new high gets part of it back, but pays the cost twice. Not adopted.

## Crash trigger: 10% / 12% / 20% instead of 15% (Nov 2026)

Trend + crash with the crash part buying after a fall of 10%, 12%, 15% (current) or 20% within
24 hours (still +10% target / 3 days). 9 coins, equal money per coin:

| Trigger | Cost | 2019-22 /yr | 2023-25 /yr | Last year | Worst drop 19-22 / 23-25 | Trades/yr per coin (23-25) |
|---|---|---|---|---|---|---|
| 15% (current) | 1.9% | +65.8% | +37.7% | -3.6% | -31 / -30% | 8.5 |
| 10% | 1.9% | +42.6% | +36.9% | -4.8% | -48 / -33% | 12.1 |
| 12% | 1.9% | +53.4% | +34.8% | -1.8% | -42 / -32% | 9.8 |
| 20% | 1.9% | +62.6% | +34.0% | -2.9% | -31 / -32% | 7.5 |
| 15% (current) | 0.5% | +78.9% | +49.2% | +3.0% | -30 / -26% | 8.5 |
| 10% | 0.5% | +59.2% | +52.7% | +6.9% | -37 / -27% | 12.1 |
| 12% | 0.5% | +68.0% | +47.3% | +7.5% | -37 / -28% | 9.8 |
| 20% | 0.5% | +72.0% | +44.0% | +3.0% | -29 / -29% | 7.5 |

15% stays best. A 10% trigger buys earlier in multi-day crash cascades (May 2021, LUNA, FTX)
that keep falling: -23 points a year in 2019-22 and a much deeper worst drop (-48%). In calmer
2023-25 it was about even at 1.9% and slightly ahead at 0.5%, but not enough to make up for it.

## Sell at 8 am, buy back at 11 pm (Nov 2026)

Hourly simulation, 9 coins, yearly results (2019-22 / 2023-25 / last year), US Eastern time
(Central, Pacific and UTC were similar or worse):

| Rule | 1.9% cost | 0.5% | 0% |
|---|---|---|---|
| Hold only 11 pm-8 am, every day | -99.9% every period | -79 / -80 / -88% | +32 / +26 / -24% |
| Trend + crash, but out 8 am-11 pm | -84 / -92 / -84% | -28 / -43 / -40% | +26 / +20 / +2% |
| Trend + crash (same simulation) | +55 / +40 / -6% | +66 / +52 / +1% | +70 / +57 / +4% |
| Just holding | +65 / +81 / -41% | | |

About 365 round trips a year: the cost alone is several times the money each year. Even free,
it earns less than plain Trend + crash: whatever "crypto rises overnight" effect exists, it's
too small to make up for missing the daytime moves.
