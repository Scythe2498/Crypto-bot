"""Short-term strategies built from published intraday crypto patterns.

Each one holds for hours, not weeks, so it trades far more often than the trend strategies.
These are here to TEST: the research behind them reports small edges per trade, usually
before costs. Use them with decisions every hour or shorter (they need time-of-day).

  bounce            - buy after an unusually sharp drop over the last couple of hours, sell a
                      couple of hours later (hourly mean reversion; larger moves reverse more)
  open_momentum     - if the UTC day's first half-hour was up, hold the day's last half-hour
                      (Shen, Urquhart & Wang, "Bitcoin intraday time-series momentum")
  big_days          - once today is up far more than a normal day, ride it to the end of the day
                      (Caporale & Plastun, momentum after one-day abnormal returns)
  evening_hours     - hold from 21:00 to 23:00 UTC every day (Quantpedia, "The seasonality of
                      Bitcoin"); optional: only on days the coin is above its trend average
  short_term_team   - all four voting: in when any of them is in

Times are UTC. A bar's timestamp is when it STARTS; a decision made at the close of bar i is
filled at the open of bar i+1, which starts at index[i] + bar_seconds.
"""

from __future__ import annotations

import numpy as np
import pandas as pd

from .base import Strategy

DAY = 86400


def _stamps(df) -> np.ndarray:
    return pd.DatetimeIndex(df.index).asi8


class _Clock:
    """Counts bars since an entry by timestamp, so it keeps working when a live bot's history
    window slides forward (bar numbers shift, timestamps don't)."""

    _ts = np.zeros(0, dtype=np.int64)
    _entry_ts = None

    def _start_clock(self, i):
        self._entry_ts = int(self._ts[i])

    def _held(self, i) -> int:
        if self._entry_ts is None:
            return 10 ** 9
        return int(i - np.searchsorted(self._ts, self._entry_ts))


def _next_starts(df: pd.DataFrame, bar_seconds: int) -> pd.DatetimeIndex:
    idx = pd.DatetimeIndex(df.index)
    if idx.tz is None:
        idx = idx.tz_localize("UTC")
    return idx + pd.Timedelta(seconds=bar_seconds)


def _price_at(df: pd.DataFrame, bar_seconds: int, times: pd.DatetimeIndex) -> np.ndarray:
    """Last known closing price at each of `times` (from bars that had finished by then)."""
    idx = pd.DatetimeIndex(df.index)
    if idx.tz is None:
        idx = idx.tz_localize("UTC")
    by_end = pd.Series(df["close"].to_numpy(), index=idx + pd.Timedelta(seconds=bar_seconds))
    by_end = by_end[~by_end.index.duplicated(keep="last")].sort_index()
    pos = by_end.index.searchsorted(times, side="right") - 1
    vals = by_end.to_numpy()
    out = np.full(len(times), np.nan)
    ok = pos >= 0
    out[ok] = vals[pos[ok]]
    return out


class Bounce(_Clock, Strategy):
    """Buy after a sharp drop, sell `hold` bars later.

    A drop counts when the return over the last `lookback` bars is below -z times its usual
    size (standard deviation over the last `vol_bars` bars)."""

    name = "bounce"

    def __init__(self, lookback: int = 2, z: float = 2.5, hold: int = 2, vol_bars: int = 168, trend_bars: int = 0):
        super().__init__(lookback=lookback, z=z, hold=hold, vol_bars=vol_bars, trend_bars=trend_bars)
        self.lookback, self.z, self.hold, self.vol_bars = max(1, lookback), z, max(1, hold), max(10, vol_bars)
        self.trend_bars = int(trend_bars)
        self._on = False
        self._entry = 0

    @property
    def warmup(self):
        return max(self.vol_bars + self.lookback, self.trend_bars) + 1

    def prepare(self, df):
        c = df["close"]
        r = c / c.shift(self.lookback) - 1
        sd = r.rolling(self.vol_bars).std()
        self._r, self._sd = r.to_numpy(), sd.to_numpy()
        self._ts = _stamps(df)
        self._ok = ((c > c.rolling(self.trend_bars).mean()).to_numpy() if self.trend_bars
                    else np.ones(len(c), dtype=bool))

    def signal(self, i):
        if self._on:
            if self._held(i) >= self.hold:
                self._on = False
                return 0.0
            return None
        r, sd = self._r[i], self._sd[i]
        if r == r and sd == sd and sd > 0 and r < -self.z * sd and self._ok[i]:
            self._on = True
            self._start_clock(i)
            return 1.0
        return 0.0


class OpenMomentum(Strategy):
    """If the day's first window (from 00:00 UTC) went up, hold the day's last window.

    Windows shorter than a bar become one bar (with hourly decisions: first hour -> last hour)."""

    name = "open_momentum"

    def __init__(self, first_minutes: float = 30, last_minutes: float = 30, bar_seconds: int = 3600):
        super().__init__(first_minutes=first_minutes, last_minutes=last_minutes, bar_seconds=bar_seconds)
        self.bar = int(bar_seconds)
        self.first = max(first_minutes * 60, self.bar)
        self.last = max(last_minutes * 60, self.bar)

    @property
    def warmup(self):
        return max(2, int(DAY // self.bar) + 1)

    def prepare(self, df):
        nxt = _next_starts(df, self.bar)
        day = nxt.floor("D")
        tod = (nxt - day).total_seconds().to_numpy()
        in_last = (tod >= DAY - self.last) & (self.bar < DAY)
        p0 = _price_at(df, self.bar, day)
        p1 = _price_at(df, self.bar, day + pd.Timedelta(seconds=self.first))
        up = p1 > p0
        self._want = np.where(in_last & up, 1.0, 0.0)

    def signal(self, i):
        return float(self._want[i])


class BigDays(Strategy):
    """Once today is up by more than a normal day's move, hold until the day ends (00:00 UTC).

    "Normal" = the average daily move plus k standard deviations, over the last `days` days."""

    name = "big_days"

    def __init__(self, k: float = 1.0, days: int = 30, bar_seconds: int = 3600, trend_bars: int = 0):
        super().__init__(k=k, days=days, bar_seconds=bar_seconds, trend_bars=trend_bars)
        self.k, self.days, self.bar = k, max(5, int(days)), int(bar_seconds)
        self.trend_bars = int(trend_bars)

    @property
    def warmup(self):
        return max(int((self.days + 2) * DAY // self.bar), self.trend_bars) + 1

    def prepare(self, df):
        nxt = _next_starts(df, self.bar)
        day = nxt.floor("D")
        open_px = _price_at(df, self.bar, day)
        so_far = df["close"].to_numpy() / open_px - 1
        # daily close-to-close moves, known at each midnight
        days = pd.DatetimeIndex(sorted(set(day)))
        if len(days):
            days = pd.date_range(days[0] - pd.Timedelta(days=self.days + 2), days[-1], freq="D")
        px = pd.Series(_price_at(df, self.bar, days), index=days)
        moves = px.pct_change()
        thr = (moves.rolling(self.days, min_periods=self.days).mean()
               + self.k * moves.rolling(self.days, min_periods=self.days).std())
        thr_now = thr.reindex(day).to_numpy()
        self._big = (so_far > thr_now) & (thr_now == thr_now) & (so_far > 0)
        if self.trend_bars:
            c = df["close"]
            self._big &= (c > c.rolling(self.trend_bars).mean()).to_numpy()
        self._day = day.asi8
        self._on_day = None

    def signal(self, i):
        d = self._day[i]
        if self._on_day is not None:
            if d == self._on_day:
                return None            # ride it to the end of the day
            self._on_day = None
        if self._big[i]:
            self._on_day = d
            return 1.0
        return 0.0


class EveningHours(Strategy):
    """Hold between start_hour and end_hour UTC (default 21:00-23:00) every day.

    trend_bars > 0: only on days the price is above its average over that many bars."""

    name = "evening_hours"

    def __init__(self, start_hour: float = 21, end_hour: float = 23, bar_seconds: int = 3600, trend_bars: int = 0):
        super().__init__(start_hour=start_hour, end_hour=end_hour, bar_seconds=bar_seconds, trend_bars=trend_bars)
        self.start, self.end = start_hour * 3600, end_hour * 3600
        self.bar, self.trend_bars = int(bar_seconds), int(trend_bars)

    @property
    def warmup(self):
        return max(2, self.trend_bars + 1)

    def prepare(self, df):
        nxt = _next_starts(df, self.bar)
        tod = (nxt - nxt.floor("D")).total_seconds().to_numpy()
        want = (tod >= self.start) & (tod < self.end) & (self.bar < DAY)
        if self.trend_bars:
            c = df["close"]
            want &= (c > c.rolling(self.trend_bars).mean()).to_numpy()
        self._want = want.astype(float)

    def signal(self, i):
        return float(self._want[i])


class ShortTermTeam(Strategy):
    """The four short-term rules voting: in when any of them is in (vote="any")."""

    name = "short_term_team"

    def __init__(self, bar_seconds: int = 3600, vote: str = "any",
                 bounce: dict | None = None, open_momentum: dict | None = None,
                 big_days: dict | None = None, evening_hours: dict | None = None):
        if vote not in ("any", "majority", "average"):
            raise ValueError("vote must be any, majority or average")
        super().__init__(bar_seconds=bar_seconds, vote=vote, bounce=bounce, open_momentum=open_momentum,
                         big_days=big_days, evening_hours=evening_hours)
        self.vote = vote
        self.members = [Bounce(**(bounce or {})),
                        OpenMomentum(bar_seconds=bar_seconds, **(open_momentum or {})),
                        BigDays(bar_seconds=bar_seconds, **(big_days or {})),
                        EveningHours(bar_seconds=bar_seconds, **(evening_hours or {}))]
        self.states = [0.0] * len(self.members)

    @property
    def warmup(self):
        return max(m.warmup for m in self.members)

    def prepare(self, df):
        for m in self.members:
            m.prepare(df)

    def signal(self, i):
        for k, m in enumerate(self.members):
            s = m.signal(i)
            if s is not None:
                self.states[k] = s
        ins = sum(1 for s in self.states if s > 0)
        if self.vote == "any":
            return 1.0 if ins else 0.0
        if self.vote == "majority":
            return 1.0 if ins * 2 > len(self.members) else 0.0
        return ins / len(self.members)


class CrashBounce(_Clock, Strategy):
    """Buy after a crash, sell into the bounce.

    Buys when the price has fallen more than `drop` (e.g. 15%) over the last `lookback` bars
    (e.g. 24 hours). Sells at a `target` gain (e.g. +10% over what was paid, checked on every
    price) or after `hold` bars (e.g. 72 hours), whichever comes first.

    The one short-term rule that made money at Robinhood's ~1.9% cost in testing (2019-2025,
    9 coins): only true panic sell-offs bounce enough to beat the cost. It sits in cash most
    of the time and trades a few times a year per coin.
    """

    name = "crash_bounce"

    def __init__(self, drop: float = 0.15, lookback: int = 24, target: float = 0.10, hold: int = 72,
                 trend_bars: int = 0):
        super().__init__(drop=drop, lookback=lookback, target=target, hold=hold, trend_bars=trend_bars)
        self.drop, self.lookback, self.hold = drop, max(1, int(lookback)), max(1, int(hold))
        self.target_pct = target or None
        self.trend_bars = int(trend_bars)
        self._on = False

    @property
    def warmup(self):
        return max(self.lookback, self.trend_bars) + 1

    def prepare(self, df):
        c = df["close"]
        crash = (c / c.shift(self.lookback) - 1) < -self.drop
        if self.trend_bars:
            crash &= c > c.rolling(self.trend_bars).mean()
        self._crash = crash.fillna(False).to_numpy(bool)
        self._ts = _stamps(df)

    def signal(self, i):
        if self.in_position and not self._on:      # e.g. restarted mid-trade: start the clock now
            self._on = True
            self._start_clock(i)
        if self._on:
            if not self.in_position and self._held(i) > 1:
                self._on = False                     # the target sold it
            elif self._held(i) >= self.hold:
                self._on = False
                return 0.0
            else:
                return None
        if self._crash[i]:
            self._on = True
            self._start_clock(i)
            return 1.0
        return 0.0


class TrendCrash(_Clock, Strategy):
    """Trend team, plus Crash bounce on the money Trend team leaves in cash.

    Runs on hourly (or shorter) bars. The trend part is exactly Trend team on DAILY closes (BTC
    signal and volatility sizing included): it's worked out once each UTC day closes and acted
    on at the next open, like a 1-day Trend team bot. While the trend part says "cash", the crash
    part may buy after a big crash (see CrashBounce) and sell at its target or after its holding
    time. If the trend turns up during a crash trade, the coins simply stay, now as a trend
    position (and the crash target no longer applies).
    """

    name = "trend_crash"
    needs_market = True

    def __init__(self, bar_seconds: int = 3600, trend: dict | None = None, crash: dict | None = None,
                 use_crash: bool = True, crash_sizing: str = "vol", trail: float = 0.0,
                 cooldown_bars: int = 0, dip: float = 0.0, dip_wait_bars: int = 0, dip_ref_bars: int = 72):
        """Refinements (all off by default):
        trail          sell a trend position once the price is this far below its best close since
                       buying (e.g. 0.2 = 20%); no new trend buy until the trend rules reset
        cooldown_bars  after a trend position is sold, no new trend buy for this many bars
        dip            when the trend says buy, wait for a pullback this deep from the highest close
                       of the last `dip_ref_bars` bars, for up to `dip_wait_bars` bars, then buy anyway
        """
        super().__init__(bar_seconds=bar_seconds, trend=trend, crash=crash, use_crash=use_crash,
                         crash_sizing=crash_sizing, trail=trail, cooldown_bars=cooldown_bars, dip=dip,
                         dip_wait_bars=dip_wait_bars, dip_ref_bars=dip_ref_bars)
        self.trail, self.cooldown_bars = float(trail), int(cooldown_bars)
        self.dip, self.dip_wait_bars, self.dip_ref_bars = float(dip), int(dip_wait_bars), int(dip_ref_bars)
        self._peak = 0.0
        self._trail_out = False
        self._exit_ts = None
        self._wait_ts = None
        self.crash_sizing = crash_sizing   # "vol": same volatility sizing as Trend team; "full": all-in
        from .builtin import TrendTeam
        self.bar = int(bar_seconds)
        self.trend_params = dict(trend or {})
        self.crash_params = {"drop": 0.15, "lookback": 24, "target": 0.10, "hold": 72, **(crash or {})}
        self.use_crash = use_crash
        self._tt_cls = TrendTeam
        self._market = None
        self._mode = None
        self._tsize = None
        self._started = False
        self.target_pct = None

    @property
    def warmup(self):
        if getattr(self, "_warmup", None) is None:
            tt = self._tt_cls(**self.trend_params)
            self._warmup = int((tt.warmup + 2) * DAY // self.bar) + self.crash_params["lookback"] + 1
        return self._warmup

    def set_market(self, market) -> None:
        self._market = market

    @staticmethod
    def _daily(df: pd.DataFrame) -> pd.DataFrame:
        idx = pd.DatetimeIndex(df.index)
        if idx.tz is None:
            idx = idx.tz_localize("UTC")
        d = df.set_axis(idx)
        return d.resample("1D").agg({"open": "first", "high": "max", "low": "min", "close": "last",
                                     "volume": "sum"}).dropna(subset=["close"])

    def _daily_trend(self, df, idx):
        """Trend team on daily closes. Only changes when a day closes, so a live bot (which calls
        prepare every hour) reuses the last result until the next day is complete."""
        mk = None
        if self._market is not None and len(self._market):
            mk = (pd.Timestamp(self._market.index[-1]) + pd.Timedelta(seconds=self.bar)).floor("D")
        key = ((idx[-1] + pd.Timedelta(seconds=self.bar)).floor("D"), mk)
        cache = getattr(self, "_day_cache", None)
        if cache is not None and cache[0] == key and cache[1] <= idx[0] + pd.Timedelta(days=1):
            return cache[2]
        days = self._daily(df)
        tt = self._tt_cls(**self.trend_params)
        if self._market is not None and len(self._market):
            tt.set_market(self._daily(self._market))
        tt.prepare(days)
        target, cur = np.zeros(len(days)), 0.0
        for k in range(len(days)):
            tt.in_position = cur > 0
            s = tt.signal(k)
            if s is not None:
                cur = s
            target[k] = cur
        out = (days.index, target, tt._vol, getattr(tt, "vol_target", 0) or 0)
        self._day_cache = (key, days.index[0] if len(days) else idx[0], out)
        return out

    def prepare(self, df):
        idx = pd.DatetimeIndex(df.index)
        if idx.tz is None:
            idx = idx.tz_localize("UTC")
        day_index, target, day_vol, vt = self._daily_trend(df, idx)
        days = pd.DataFrame(index=day_index)
        # the target decided at the close of day k applies from the first bar starting after it
        day_end = (days.index + pd.Timedelta(days=1)).asi8
        bar_end = (idx + pd.Timedelta(seconds=self.bar)).asi8
        k = np.searchsorted(day_end, bar_end, side="right") - 1
        # in/out from the trend rules; the SIZE is fixed by this strategy when it buys (like Trend team),
        # so it doesn't wobble when a live bot's history window slides forward
        self._trend_in = np.where(k >= 0, target[np.clip(k, 0, None)], 0.0) > 0
        if vt:
            vol = day_vol[np.clip(k, 0, None)]
            ok = (k >= 0) & (vol == vol) & (vol > 0)
            self._vol_size = np.where(ok, np.minimum(1.0, vt / np.where(ok, vol, 1.0)), 0.0)
        else:
            self._vol_size = np.ones(len(idx))
        self._size = self._vol_size if self.crash_sizing == "vol" else np.ones(len(idx))
        c = df["close"]
        lb = int(self.crash_params["lookback"])
        self._crash = ((c / c.shift(lb) - 1) < -self.crash_params["drop"]).fillna(False).to_numpy(bool)
        self._ts = _stamps(df)
        self._c = c.to_numpy(float)

    def _bars_since(self, ts, i) -> int:
        return 10 ** 9 if ts is None else int(i - np.searchsorted(self._ts, ts))

    def signal(self, i):
        first, self._started = not self._started, True
        c = self._c[i]
        if not self._trend_in[i]:
            self._trail_out = False                   # trend rules reset: a new trend buy is allowed again
            self._wait_ts = None
        if self._trend_in[i] and not self._trail_out:
            if self._mode == "trend":
                if self.trail:
                    self._peak = max(self._peak, c)
                    if c <= self._peak * (1 - self.trail):
                        self._mode, self._trail_out = None, True
                        self._exit_ts = int(self._ts[i])
                        return 0.0
                return self._tsize                    # same size until the trend ends (None = keep)
            if first and self.in_position:            # restarted while holding: keep what we have
                self._mode, self._tsize, self._peak = "trend", None, c
                return None
            if self._bars_since(self._exit_ts, i) >= self.cooldown_bars:   # not cooling off
                go = True
                if self.dip:
                    if self._wait_ts is None:
                        self._wait_ts = int(self._ts[i])
                    ref = self._c[max(0, i - self.dip_ref_bars):i + 1].max()
                    go = c <= ref * (1 - self.dip) or self._bars_since(self._wait_ts, i) >= self.dip_wait_bars
                if go:
                    size = float(self._vol_size[i])
                    if size > 0:
                        self._mode, self._tsize, self._peak, self._wait_ts = "trend", size, c, None
                        return size
        if self._mode == "trend":
            self._mode = None                         # the trend ended: sell (unless a crash says buy)
            self._exit_ts = int(self._ts[i])
        if not self.use_crash:
            self._mode = None
            return 0.0
        if first and self.in_position:          # restarted while holding a crash trade
            self._mode = "crash"
            self._start_clock(i)
        if self._mode == "crash":
            if not self.in_position and self._held(i) > 1:
                self._mode = None                 # the target sold it
            elif self._held(i) >= self.crash_params["hold"]:
                self._mode = None
                return 0.0
            else:
                return None
        self._mode = None
        if self._crash[i] and self._size[i] > 0:
            self._mode = "crash"
            self._start_clock(i)
            return float(self._size[i])
        return 0.0

    def exit_levels(self, entry_price, risk):
        if self._mode == "crash" and entry_price:
            return None, entry_price * (1 + self.crash_params["target"])
        return None, None
