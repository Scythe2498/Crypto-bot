"""Starter strategies. Each is a common, well-understood approach, not a recommendation."""

from __future__ import annotations

import numpy as np
import pandas as pd

from .base import Strategy


class BuyAndHold(Strategy):
    """Buy once and never sell. The benchmark every other strategy should beat."""

    name = "buy_and_hold"
    uses_risk_controls = False  # no stops or limits: a true buy-and-hold

    def prepare(self, df):
        pass

    def signal(self, i):
        return 1.0


class MACrossover(Strategy):
    """Trend following: hold when the fast moving average is above the slow one."""

    name = "ma_crossover"

    def __init__(self, fast: int = 20, slow: int = 50, use_ema: bool = False):
        if fast >= slow:
            raise ValueError("fast must be shorter than slow")
        super().__init__(fast=fast, slow=slow, use_ema=use_ema)
        self.fast, self.slow, self.use_ema = fast, slow, use_ema

    @property
    def warmup(self):
        return self.slow

    def prepare(self, df):
        c = df["close"]
        if self.use_ema:
            f = c.ewm(span=self.fast, adjust=False).mean()
            s = c.ewm(span=self.slow, adjust=False).mean()
        else:
            f = c.rolling(self.fast).mean()
            s = c.rolling(self.slow).mean()
        self._above = (f > s).to_numpy()

    def signal(self, i):
        return 1.0 if self._above[i] else 0.0


class RSIReversion(Strategy):
    """Mean reversion: buy when RSI says oversold, sell when it says overbought.

    An optional trend filter only allows buys while price is above a long
    moving average, to avoid "catching falling knives" in a crash.
    """

    name = "rsi_reversion"

    def __init__(self, period: int = 14, oversold: float = 30, overbought: float = 70,
                 trend_filter: int = 0):
        super().__init__(period=period, oversold=oversold, overbought=overbought,
                         trend_filter=trend_filter)
        self.period, self.oversold, self.overbought = period, oversold, overbought
        self.trend_filter = trend_filter

    @property
    def warmup(self):
        return max(self.period * 3, self.trend_filter)

    def prepare(self, df):
        c = df["close"]
        delta = c.diff()
        gain = delta.clip(lower=0).ewm(alpha=1 / self.period, adjust=False).mean()
        loss = (-delta.clip(upper=0)).ewm(alpha=1 / self.period, adjust=False).mean()
        rs = gain / loss.replace(0, np.nan)
        self._rsi = (100 - 100 / (1 + rs)).fillna(100).to_numpy()
        if self.trend_filter:
            self._uptrend = (c > c.rolling(self.trend_filter).mean()).to_numpy()
        else:
            self._uptrend = np.ones(len(c), dtype=bool)

    def signal(self, i):
        r = self._rsi[i]
        if r < self.oversold and self._uptrend[i]:
            return 1.0
        if r > self.overbought:
            return 0.0
        return None


class Breakout(Strategy):
    """Donchian channel breakout: buy a new N-bar high, sell a new M-bar low."""

    name = "breakout"

    def __init__(self, entry: int = 48, exit: int = 24):
        super().__init__(entry=entry, exit=exit)
        self.entry, self.exit = entry, exit

    @property
    def warmup(self):
        return max(self.entry, self.exit) + 1

    def prepare(self, df):
        # shift(1) so the channel only uses bars BEFORE the current one
        self._hh = df["high"].rolling(self.entry).max().shift(1).to_numpy()
        self._ll = df["low"].rolling(self.exit).min().shift(1).to_numpy()
        self._close = df["close"].to_numpy()

    def signal(self, i):
        c = self._close[i]
        if c > self._hh[i]:
            return 1.0
        if c < self._ll[i]:
            return 0.0
        return None


class TrendFilter(Strategy):
    """Long-term trend: hold while price is clearly above its long-run average, otherwise sit in cash.

    The band adds a buffer zone around the average so small wiggles across it don't
    cause a buy and a sell each time (each round trip costs the spread).
    """

    name = "trend_filter"

    def __init__(self, ma: int = 100, band: float = 0.03, use_ema: bool = True):
        super().__init__(ma=ma, band=band, use_ema=use_ema)
        self.ma, self.band, self.use_ema = ma, band, use_ema

    @property
    def warmup(self):
        return self.ma

    def prepare(self, df):
        c = df["close"]
        avg = c.ewm(span=self.ma, adjust=False).mean() if self.use_ema else c.rolling(self.ma).mean()
        self._close = c.to_numpy()
        self._upper = (avg * (1 + self.band)).to_numpy()
        self._lower = (avg * (1 - self.band)).to_numpy()

    def signal(self, i):
        c = self._close[i]
        if c > self._upper[i]:
            return 1.0
        if c < self._lower[i]:
            return 0.0
        return None


class SwingTrader(Strategy):
    """Swing trading: buy after a drop of `drop` from the recent high, sell once up `target`
    from what was actually paid (spread included).

    Set target above the round-trip cost so every winning swing clears it. An optional
    trend filter only buys dips while the longer-term trend is up. Losing positions are
    handled by the stop-loss in the risk settings (or held until they recover).
    """

    name = "swing"

    def __init__(self, drop: float = 0.08, target: float = 0.06, lookback: int = 72, trend: int = 0):
        super().__init__(drop=drop, target=target, lookback=lookback, trend=trend)
        self.drop, self.target, self.lookback, self.trend = drop, target, lookback, trend

    @property
    def warmup(self):
        return max(self.lookback, self.trend) + 1

    def prepare(self, df):
        c = df["close"]
        self._close = c.to_numpy()
        self._recent_high = df["high"].rolling(self.lookback).max().to_numpy()
        if self.trend:
            self._uptrend = (c > c.ewm(span=self.trend, adjust=False).mean()).to_numpy()
        else:
            self._uptrend = None

    def signal(self, i):
        c = self._close[i]
        if self.in_position:
            if self.entry_price and c >= self.entry_price * (1 + self.target):
                return 0.0
            return None
        dipped = c <= self._recent_high[i] * (1 - self.drop)
        if dipped and (self._uptrend is None or self._uptrend[i]):
            return 1.0
        return None


class DipScalper(Strategy):
    """Short-term dip scalper: buy after the price drops `drop` below its recent high,
    then sell at +`target` or cut the loss at -`stop` from the price paid.

    The exits work like orders sitting at the exchange: they're checked on every price
    update, not just when an interval ends. Tested best with 1-minute decisions and a
    60-minute look-back, and only profitable when a round trip costs ~0.2% or less.
    """

    name = "dip_scalper"

    def __init__(self, lookback: int = 60, drop: float = 0.04, target: float = 0.02, stop: float = 0.01):
        super().__init__(lookback=lookback, drop=drop, target=target, stop=stop)
        self.lookback, self.drop = lookback, drop
        self.target_pct, self.stop_pct = target, stop

    @property
    def warmup(self):
        return self.lookback

    def prepare(self, df):
        self._close = df["close"].to_numpy()
        self._recent_high = df["high"].rolling(self.lookback, min_periods=1).max().to_numpy()

    def signal(self, i):
        if self.in_position:
            return None  # the target / stop exits handle selling
        if self._close[i] <= self._recent_high[i] * (1 - self.drop):
            return 1.0
        return None


class Combined(Strategy):
    """Long-term trend + short-term dip trading, in one strategy.

    LONG-TERM layer: while the price is clearly above its long average (the 50-day average
    with the dashboard's settings), hold a core position; when it falls clearly below, sell
    everything. The buffer `band` stops small wiggles from causing trades.

    SHORT-TERM layer: with the rest of the wallet, buy quick dips (`drop_up` below the recent
    high in an uptrend, `drop_down` in a downtrend; 0 = never), then sell at +`target` or
    cut the loss at -`stop`.

    short_term: "auto" turns the short-term layer on only while a buy + sell costs at most
    `max_cost` (in testing it lost money at Robinhood's ~1.9%); "on" / "off" force it.
    """

    name = "combined"

    def __init__(self, ma: int = 72000, band: float = 0.02, core: float = 0.74, lookback: int = 60,
                 drop_up: float = 0.04, drop_down: float = 0.04, target: float = 0.02, stop: float = 0.006,
                 short_term: str = "auto", max_cost: float = 0.006):
        if short_term not in ("auto", "on", "off"):
            raise ValueError("short_term must be auto, on or off")
        super().__init__(ma=ma, band=band, core=core, lookback=lookback, drop_up=drop_up, drop_down=drop_down,
                         target=target, stop=stop, short_term=short_term, max_cost=max_cost)
        self.ma, self.band, self.core, self.lookback = ma, band, core, lookback
        self.drop_up, self.drop_down, self.target, self.stop = drop_up, drop_down, target, stop
        self.short_term, self.max_cost = short_term, max_cost
        self._up = False
        self._scalp = False
        self._scalp_entry = 0.0

    @property
    def warmup(self):
        return self.ma

    @property
    def short_term_active(self) -> bool:
        if self.short_term == "on":
            return True
        if self.short_term == "off":
            return False
        return self.cost is None or self.cost <= self.max_cost

    def prepare(self, df):
        c = df["close"]
        self._close = c.to_numpy()
        self._avg = c.rolling(self.ma).mean().to_numpy()
        self._recent_high = df["high"].rolling(self.lookback, min_periods=1).max().to_numpy()

    def signal(self, i):
        c, avg = self._close[i], self._avg[i]
        if avg == avg:  # not NaN
            if c > avg * (1 + self.band):
                self._up = True
            elif c < avg * (1 - self.band):
                self._up = False
        scalp = self._scalp
        if not self.short_term_active:
            scalp = False
        elif scalp:
            if c >= self._scalp_entry * (1 + self.target) or c <= self._scalp_entry * (1 - self.stop):
                scalp = False
            elif not self._up and self.drop_down <= 0:
                scalp = False
        else:
            drop = self.drop_up if self._up else self.drop_down
            if drop > 0 and c <= self._recent_high[i] * (1 - drop):
                scalp = True
                self._scalp_entry = c
        self._scalp = scalp
        return (self.core if self._up else 0.0) + ((1 - self.core) if scalp else 0.0)


def band_state(close: pd.Series, ma: int, band: float) -> np.ndarray:
    """1 while the price is in an uptrend by the average-with-buffer rule, else 0 (with memory)."""
    avg = close.rolling(ma).mean().to_numpy()
    c = close.to_numpy()
    out = np.zeros(len(c))
    up = 0
    for i in range(len(c)):
        a = avg[i]
        if a == a and c[i] == c[i]:
            if c[i] > a * (1 + band):
                up = 1
            elif c[i] < a * (1 - band):
                up = 0
        out[i] = up
    return out


class TrendTeam(Strategy):
    """Three trend rules voting, plus two safeguards.

    Members: Long trend (average with a buffer), Trend crossover (fast vs slow average) and
    Breakouts (new N-bar high / M-bar low). vote:
      "any" - in when any member says the coin is rising (the dashboard default)
      "average" / "majority" / "all" - other ways of combining them

    BTC signal (market_filter): other coins are only held while BTC itself is in an uptrend by
    the same average-with-buffer rule. Needs BTC prices via set_market(); without them it's skipped.

    Volatility sizing (vol_target): when buying, size the position so the coin's typical yearly
    swing is about vol_target (e.g. 0.5 = 50%), measured over the last vol_days. Calm coins get
    close to the full amount, jumpy ones less. The size is fixed until the next sale.
    """

    name = "trend_team"
    needs_market = True

    def __init__(self, ma: int = 50, band: float = 0.02, fast: int = 3, slow: int = 50,
                 entry: int = 33, exit: int = 17, vote: str = "any", market_filter: bool = True,
                 vol_target: float = 0.5, vol_days: float = 60, bars_per_day: float = 1.0):
        if vote not in ("average", "majority", "any", "all"):
            raise ValueError("vote must be average, majority, any or all")
        super().__init__(ma=ma, band=band, fast=fast, slow=slow, entry=entry, exit=exit, vote=vote,
                         market_filter=market_filter, vol_target=vol_target, vol_days=vol_days,
                         bars_per_day=bars_per_day)
        self.ma, self.band, self.vote = ma, band, vote
        self.market_filter, self.vol_target = market_filter, vol_target
        self.vol_bars = max(2, round(vol_days * bars_per_day))
        self.bars_per_day = bars_per_day
        self.members = [TrendFilter(ma=ma, band=band, use_ema=False),
                        MACrossover(fast=fast, slow=slow, use_ema=False),
                        Breakout(entry=entry, exit=exit)]
        self.states = [0.0, 0.0, 0.0]
        self._market: pd.DataFrame | None = None
        self._mkt_up = None
        self._size = 1.0
        self._was_in = False
        self._keep_current = False

    @property
    def warmup(self):
        return max(max(m.warmup for m in self.members), self.vol_bars + 1 if self.vol_target else 0)

    def set_market(self, market: pd.DataFrame | None) -> None:
        """BTC prices (a frame with a 'close' column) for the BTC signal; None to skip it."""
        self._market = market

    @property
    def market_active(self) -> bool:
        return self._mkt_up is not None

    def prepare(self, df):
        for m in self.members:
            m.prepare(df)
        c = df["close"]
        self._vol = (c.pct_change().rolling(self.vol_bars).std() * np.sqrt(365 * self.bars_per_day)).to_numpy()
        self._mkt_up = None
        if self.market_filter and self._market is not None and len(self._market):
            mc = self._market["close"]
            mc = mc.reindex(mc.index.union(df.index)).sort_index().ffill()
            state = pd.Series(band_state(mc, self.ma, self.band), index=mc.index)
            self._mkt_up = state.reindex(df.index).fillna(0).to_numpy()

    def signal(self, i):
        for k, m in enumerate(self.members):
            s = m.signal(i)
            if s is not None:
                self.states[k] = s
        ins = sum(1 for s in self.states if s > 0)
        if self.vote == "average":
            want = ins / 3
        elif self.vote == "majority":
            want = 1.0 if ins >= 2 else 0.0
        elif self.vote == "any":
            want = 1.0 if ins >= 1 else 0.0
        else:
            want = 1.0 if ins == 3 else 0.0
        if self._mkt_up is not None and self._mkt_up[i] != 1:
            want = 0.0

        if want <= 0:
            self._was_in = self._keep_current = False
            return 0.0
        if not self._was_in:
            if self.in_position:          # e.g. restarted while already holding: keep what we have
                self._was_in = self._keep_current = True
                return None
            v = self._vol[i]
            if self.vol_target and not (v == v and v > 0):
                return 0.0                # not enough history to size the position yet
            self._was_in = True
            self._size = min(1.0, self.vol_target / v) if self.vol_target else 1.0
        if self._keep_current:
            return None
        return want * self._size