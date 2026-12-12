"""Past-price tests for the dashboard: run any setup over a chosen past period in seconds.

Price data (bundled in data/, so tests work offline; topped up from Coinbase when online):
  * decisions every hour or longer: hourly history back to 2017 (2019 for DOGE)
  * decisions every N minutes: 1-minute history from January 2025
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import pandas as pd

from .config import Config
from .data import load_csv
from .engine import Backtester, BacktestResult
from .live.feeds import CoinbaseFeed, FeedError, format_interval
from .strategies import Strategy

DATA_DIR = Path(__file__).resolve().parents[1] / "data"
PERIODS = {"1W": 7, "1M": 30, "3M": 91, "1Y": 365, "2Y": 730, "ALL": None}
PERIOD_LABELS = {"1W": "past week", "1M": "past month", "3M": "past 3 months", "1Y": "past year",
                 "2Y": "past 2 years", "ALL": "all available history"}

MAX_FINE_CANDLES = 40_000      # ~130 Coinbase requests: about a minute of downloading
_hourly_cache: dict[str, tuple[float, pd.DataFrame]] = {}
_minute_cache: dict[str, tuple[float, pd.DataFrame]] = {}


class PastDataError(Exception):
    pass


def hourly_history(coin: str, top_up: bool = True) -> pd.DataFrame:
    """Bundled hourly candles, plus anything newer from Coinbase (cached for 10 minutes)."""
    hit = _hourly_cache.get(coin)
    if hit and time.time() - hit[0] < 600:
        return hit[1]
    path = DATA_DIR / f"{coin}_USD_1h.csv.gz"
    df = load_csv(path) if path.exists() else pd.DataFrame()
    if top_up:
        try:
            start = df.index[-1] + pd.Timedelta(hours=1) if len(df) else \
                pd.Timestamp.now(tz="UTC") - pd.Timedelta(days=730)
            newer = CoinbaseFeed().candles(f"{coin}-USD", 3600, start, pd.Timestamp.now(tz="UTC"), max_requests=12)
            newer = newer[newer.index < pd.Timestamp.now(tz="UTC").floor("1h")]
            if len(newer):
                df = pd.concat([df, newer]) if len(df) else newer
                df = df[~df.index.duplicated(keep="last")].sort_index()
        except (FeedError, OSError):
            pass  # offline: the bundled history is still there
    if df.empty:
        raise PastDataError(f"No past prices available for {coin}.")
    _hourly_cache[coin] = (time.time(), df)
    return df


def minute_history(coin: str, top_up: bool = True) -> pd.DataFrame:
    """Bundled 1-minute candles (from Jan 2025), plus the latest few days from Coinbase."""
    hit = _minute_cache.get(coin)
    if hit and time.time() - hit[0] < 600:
        return hit[1]
    path = DATA_DIR / f"{coin}_USD_1m.parquet"
    if not path.exists():
        raise PastDataError(f"No 1-minute history for {coin} in {DATA_DIR}.")
    df = pd.read_parquet(path).astype(float)
    df["volume"] = 0.0
    if top_up:
        try:
            now = pd.Timestamp.now(tz="UTC")
            start = max(df.index[-1] + pd.Timedelta(minutes=1), now - pd.Timedelta(days=20))
            newer = CoinbaseFeed().candles(f"{coin}-USD", 60, start, now, max_requests=100)
            newer = newer[newer.index < now.floor("1min")]
            if len(newer):
                df = pd.concat([df, newer[df.columns]])
                df = df[~df.index.duplicated(keep="last")].sort_index()
        except (FeedError, OSError):
            pass
    _minute_cache[coin] = (time.time(), df)
    return df


def _slice(bars: pd.DataFrame, days: int | None, warmup_bars: int) -> tuple[pd.DataFrame, int]:
    end = bars.index[-1]
    if days is None:
        k = min(warmup_bars, len(bars) - 2)   # "all": warm up on the first bars
    else:
        k = int((bars.index < end - pd.Timedelta(days=days)).sum())
    first = max(0, k - warmup_bars)
    return bars.iloc[first:], k - first


def load_bars(coin: str, bar_seconds: int, period: str, warmup_bars: int) -> tuple[pd.DataFrame, int, str]:
    """Bars for [period start - warm-up, now). Returns (bars, index where the test starts, source)."""
    days = PERIODS[period]
    if bar_seconds % 3600 == 0:
        h = hourly_history(coin)
        per = bar_seconds // 3600
        bars = h if per == 1 else h.resample(f"{bar_seconds}s", origin="epoch", label="left",
                                              closed="left").agg({"open": "first", "high": "max", "low": "min",
                                                                  "close": "last", "volume": "sum"}).dropna()
        end = bars.index[-1]
        test_start = bars.index[0] if days is None else end - pd.Timedelta(days=days)
        k = int((bars.index < test_start).sum())
        if days is None:
            k = min(warmup_bars, len(bars) - 2)   # "all": warm up on the first bars
        first = max(0, k - warmup_bars)
        src = "hourly history (Binance, bundled) + latest from Coinbase"
        return bars.iloc[first:], k - first, src

    if bar_seconds < 60 or bar_seconds % 60:
        raise PastDataError("Past prices only go down to 1-minute detail. Use a whole number of minutes.")
    if not (DATA_DIR / f"{coin}_USD_1m.parquet").exists():
        return _coinbase_minutes(coin, bar_seconds, days, warmup_bars)
    m = minute_history(coin)
    if bar_seconds > 60:
        m = m.resample(f"{bar_seconds}s", origin="epoch", label="left", closed="left").agg(
            {"open": "first", "high": "max", "low": "min", "close": "last", "volume": "sum"}).dropna()
    bars, k = _slice(m, days, warmup_bars)
    if len(bars) - k < 2:
        raise PastDataError("Not enough 1-minute history for that period.")
    note = "" if days is None or bars.index[k] <= m.index[-1] - pd.Timedelta(days=days) + pd.Timedelta(days=1) \
        else f" (minute history starts {m.index[0]:%b %Y})"
    return bars, k, "1-minute history (Binance, bundled from Jan 2025) + latest from Coinbase" + note


def _coinbase_minutes(coin: str, bar_seconds: int, days: int | None, warmup_bars: int):
    """Minute-level bars for coins without bundled minute history: downloaded from Coinbase."""
    if days is None:
        raise PastDataError(f"{coin} has no bundled minute history, so \"All\" needs decisions every hour or "
                            "longer. Pick a period, or a longer interval.")
    g = max(x for x in (60, 300, 900) if bar_seconds % x == 0)
    if days * 86400 / g > MAX_FINE_CANDLES:
        longest = int(MAX_FINE_CANDLES * g / 86400)
        raise PastDataError(f"For {coin}, minute-level tests download prices from Coinbase; with this interval "
                            f"that's up to {longest} days. Pick a shorter period, or use 1-hour decisions or longer.")
    feed = CoinbaseFeed()
    end = pd.Timestamp.now(tz="UTC").floor(f"{bar_seconds}s")
    start = end - pd.Timedelta(days=days)
    try:
        test = feed.bars_between(f"{coin}-USD", bar_seconds, start, end, max_candles=MAX_FINE_CANDLES)
        warm = feed.bars_between(f"{coin}-USD", bar_seconds, start - pd.Timedelta(seconds=warmup_bars * bar_seconds),
                                 start, max_candles=6000)
    except FeedError as e:
        raise PastDataError(f"Couldn't download {coin} prices from Coinbase ({e}). Minute-level tests for {coin} "
                            "need internet; 1 hour and up work offline.")
    if test.empty:
        raise PastDataError(f"Coinbase has no minute prices for {coin}. Use 1-hour decisions or longer.")
    bars = pd.concat([warm, test])
    bars = bars[~bars.index.duplicated(keep="last")].sort_index()
    return bars, len(warm), "Coinbase public candles"


def bundled_bars(coin: str, bar_seconds: int, bars: int) -> pd.DataFrame:
    """The last `bars` bars from the bundled history, for live warm-up when Coinbase has none."""
    agg = {"open": "first", "high": "max", "low": "min", "close": "last", "volume": "sum"}
    try:
        if bar_seconds % 3600 == 0:
            src = hourly_history(coin, top_up=False)
        elif bar_seconds % 60 == 0 and (DATA_DIR / f"{coin}_USD_1m.parquet").exists():
            src = minute_history(coin, top_up=False)
        else:
            return pd.DataFrame()
    except PastDataError:
        return pd.DataFrame()
    step = int((src.index[1] - src.index[0]).total_seconds())
    if bar_seconds > step:
        src = src.resample(f"{bar_seconds}s", origin="epoch", label="left", closed="left").agg(agg).dropna()
    return src.tail(bars)


@dataclass
class PastTest:
    """A finished (or running) past-price test, shaped like a paper trader for the dashboard."""

    coin: str
    interval_seconds: int
    strategy: Strategy
    period: str
    cost: float
    status: str = "Loading past prices…"
    result: BacktestResult | None = None
    bars: pd.DataFrame | None = None
    start_index: int = 0
    source: str = ""

    class _Feed:
        name = "past"

    feed = _Feed()

    @property
    def base(self) -> str:
        return self.coin

    def run(self, cfg: Config) -> None:
        bars, k, self.source = load_bars(self.coin, self.interval_seconds, self.period, self.strategy.warmup + 1)
        if len(bars) - k < 2:
            raise PastDataError("Not enough past prices for that period.")
        if getattr(self.strategy, "needs_market", False) and self.coin != "BTC":
            self.strategy.set_market(load_bars("BTC", self.interval_seconds, self.period,
                                               self.strategy.warmup + 1)[0])
        self.status = f"Testing {len(bars) - k:,} decisions…"
        cfg.costs.fee_rate = self.cost / 2
        cfg.costs.slippage_bps = 0
        res = Backtester(cfg).run(self.strategy, bars, timeframe="1h")
        self.bars, self.start_index, self.result = bars, k, res
        first, last = bars.index[k], bars.index[-1]
        self.status = f"Test finished: {first:%b %d, %Y} to {last:%b %d, %Y}"

    # --- the same views a paper trader offers -------------------------------------
    @property
    def last_quote(self):
        return None if self.result is None else True

    def recent_ticks(self):
        return []

    def equity_series(self) -> pd.Series:
        if self.result is None:
            return pd.Series(dtype=float)
        return self.result.equity.iloc[self.start_index:]

    def _fills(self):
        if self.result is None:
            return []
        t0 = self.bars.index[self.start_index]
        return [{"time": f.timestamp.isoformat(), "side": f.side.value, "qty": f.qty, "price": f.price,
                 "value": f.qty * f.price, "reason": f.reason}
                for f in self.result.fills if f.timestamp >= t0]

    def fills_between(self, start, end, limit: int = 400):
        out = [f for f in self._fills() if start <= pd.Timestamp(f["time"]) <= end]
        return out[-limit:]

    def price_frame(self) -> pd.DataFrame:
        return self.bars.iloc[self.start_index:] if self.bars is not None else pd.DataFrame()

    def snapshot(self, max_points: int = 600) -> dict:
        base = {"status": self.status, "coin": self.coin, "interval": format_interval(self.interval_seconds),
                "interval_seconds": self.interval_seconds, "strategy": self.strategy.name, "feed": "past",
                "started_at": None, "now": None, "next_decision_at": None, "quote": None, "wallet": None,
                "coins": None, "equity": [], "n_fills": 0, "fills": [], "log": [], "risk": "normal",
                "short_term": ({"mode": self.strategy.short_term, "active": self.strategy.short_term_active,
                                "cost": self.cost, "max_cost": self.strategy.max_cost}
                               if hasattr(self.strategy, "short_term_active") else None),
                "past": {"period": self.period, "label": PERIOD_LABELS[self.period], "cost": self.cost,
                         "source": self.source}}
        if self.result is None:
            base["wallet"] = {"start": 0, "cash": 0, "coin_qty": 0, "coin_value": 0, "total": 0, "pnl": 0,
                              "pnl_pct": 0, "buy_hold_pct": None, "in_position": False, "fees": 0}
            return base
        r, k = self.result, self.start_index
        bars = self.bars
        fee = self.cost / 2
        last = float(bars["close"].iloc[-1])
        start_px = float(bars["open"].iloc[k])
        start = r.starting_balance
        qty = float(r.base_balance.iloc[-1])
        cash = float(r.quote_balance.iloc[-1])
        total = cash + qty * last
        eq = r.equity.iloc[k:]
        if len(eq) > max_points:
            step = int(np.ceil(len(eq) / max_points))
            eq = pd.concat([eq.iloc[::step], eq.iloc[[-1]]])
        held = start / (start_px * (1 + fee))
        now_coins = qty + cash / (last * (1 + fee))
        fills = self._fills()
        t0 = bars.index[k]
        trades = [t for t in r.trades if t.entry_time >= t0]
        wins = sum(1 for t in trades if t.pnl > 0)
        dd = float(-(r.equity.iloc[k:] / r.equity.iloc[k:].cummax() - 1).min())
        base.update({
            "started_at": t0.isoformat(), "now": bars.index[-1].isoformat(),
            "quote": {"bid": last * (1 - fee), "ask": last * (1 + fee), "mid": last, "spread_pct": self.cost},
            "wallet": {"start": start, "cash": cash, "coin_qty": qty, "coin_value": qty * last, "total": total,
                       "pnl": total - start, "pnl_pct": total / start - 1, "buy_hold_pct": last / start_px - 1,
                       "in_position": qty > 0, "fees": r.total_fees},
            "coins": {"wallet_coins": now_coins, "held_coins": held, "extra_coins": now_coins - held,
                      "gain_pct": now_coins / held - 1},
            "equity": [[t.isoformat(), float(v)] for t, v in eq.items()],
            "n_fills": len(fills), "fills": fills[-300:],
            "log": [self.status, f"Source: {self.source}",
                    f"{len(trades)} completed trades, {wins} winners. Worst drop from a peak: {dd:.1%}.",
                    f"Costs paid: ${r.total_fees:,.2f} ({self.cost:.2%} per buy+sell)."],
        })
        base["past"].update({"trades": len(trades), "wins": wins, "max_drawdown": dd})
        return base
