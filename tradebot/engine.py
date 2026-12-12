"""The backtest loop: walks through price history bar by bar.

Order of events within each bar (this ordering prevents look-ahead bias):

  1. OPEN   any order decided at the previous close is filled at this open
  2. INSIDE stop-loss / take-profit are checked against this bar's low/high
            (if both could have triggered, the stop is assumed to hit first;
             if price gaps through the stop, the fill is at the worse open price)
  3. CLOSE  account is marked to market; daily-loss and drawdown limits checked
  4. CLOSE  the strategy looks at data up to this close and decides; the
            risk manager approves or adjusts; the order waits for the next open
"""

from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np
import pandas as pd

from .config import Config, RiskConfig
from .exchange import SimulatedExchange
from .models import Fill, Trade
from .risk import RiskManager
from .strategies import Strategy


@dataclass
class BacktestResult:
    strategy: str
    data: pd.DataFrame
    equity: pd.Series            # account value at every bar close
    exposure: pd.Series          # fraction of the account in the coin at every close
    quote_balance: pd.Series
    base_balance: pd.Series
    fills: list[Fill]
    trades: list[Trade]
    risk_events: list[dict]
    total_fees: float
    starting_balance: float
    first_trade_bar: int         # first bar the strategy was allowed to act on
    timeframe: str
    metrics: dict = field(default_factory=dict)

    def fills_frame(self) -> pd.DataFrame:
        return pd.DataFrame([f.to_dict() for f in self.fills])

    def trades_frame(self) -> pd.DataFrame:
        return pd.DataFrame([t.to_dict() for t in self.trades])


class Backtester:
    def __init__(self, cfg: Config):
        self.cfg = cfg

    def run(self, strategy: Strategy, df: pd.DataFrame, timeframe: str | None = None) -> BacktestResult:
        cfg = self.cfg
        n = len(df)
        if n < strategy.warmup + 2:
            raise ValueError(f"Need at least {strategy.warmup + 2} bars for {strategy.describe()}, got {n}")

        ex = SimulatedExchange(
            starting_balance=cfg.account.starting_balance,
            fee_rate=cfg.costs.fee_rate,
            slippage_bps=cfg.costs.slippage_bps,
            min_order_value=cfg.costs.min_order_value,
            base_currency=cfg.account.base_currency,
            quote_currency=cfg.account.quote_currency,
        )
        if strategy.uses_risk_controls:
            risk = RiskManager(cfg.risk)
        else:
            risk = RiskManager(RiskConfig(max_position_pct=1.0, stop_loss_pct=0, take_profit_pct=0,
                                          daily_loss_limit_pct=0, max_drawdown_pct=0, cooldown_bars=0))
        strategy.prepare(df)
        strategy.set_cost(2 * (cfg.costs.fee_rate + cfg.costs.slippage_bps / 10_000))

        ts = df.index
        o = df["open"].to_numpy(float)
        h = df["high"].to_numpy(float)
        l = df["low"].to_numpy(float)
        c = df["close"].to_numpy(float)

        equity = np.empty(n)
        exposure = np.empty(n)
        quote_bal = np.empty(n)
        base_bal = np.empty(n)

        pending: float | None = None      # approved target waiting for the next open
        current_target = 0.0              # what we're currently aiming to hold
        warmup = strategy.warmup

        for i in range(n):
            t = ts[i]

            # 1. execute yesterday's decision at this open
            if pending is not None:
                self._rebalance(ex, pending, o[i], t)
                pending = None

            # 2. intrabar stop-loss / take-profit
            if ex.in_position:
                entry = ex.avg_entry_price
                stop, tp = strategy.exit_levels(entry, risk)
                if stop is not None and l[i] <= stop:
                    ex.sell_all(min(o[i], stop), t, "stop_loss")
                    risk.notify_stop(i, t, "stop_loss")
                    current_target = 0.0
                elif tp is not None and h[i] >= tp:
                    ex.sell_all(max(o[i], tp), t, "take_profit")
                    current_target = 0.0

            # 3. mark to market and check account-level limits
            eq = ex.equity(c[i])
            action = risk.on_bar_close(i, t, eq)
            if action and ex.in_position:
                ex.sell_all(c[i], t, action)
                current_target = 0.0
                eq = ex.equity(c[i])

            equity[i] = eq
            exposure[i] = ex.base_balance * c[i] / eq if eq > 0 else 0.0
            quote_bal[i] = ex.quote_balance
            base_bal[i] = ex.base_balance

            # 4. strategy decides at the close (skip warmup and the last bar)
            if i < warmup or i == n - 1:
                continue
            strategy.set_position(ex.in_position, ex.avg_entry_price)
            want = strategy.signal(i)
            if want is None:
                continue
            target = risk.approve(want, ex.in_position, i)
            if target is None or abs(target - current_target) < 1e-9:
                continue
            pending = target
            current_target = target

        return BacktestResult(
            strategy=strategy.describe(),
            data=df,
            equity=pd.Series(equity, index=ts, name="equity"),
            exposure=pd.Series(exposure, index=ts, name="exposure"),
            quote_balance=pd.Series(quote_bal, index=ts, name="quote_balance"),
            base_balance=pd.Series(base_bal, index=ts, name="base_balance"),
            fills=ex.fills,
            trades=ex.trades,
            risk_events=risk.events,
            total_fees=ex.total_fees,
            starting_balance=ex.starting_balance,
            first_trade_bar=warmup,
            timeframe=timeframe or self.cfg.data.timeframe,
        )

    @staticmethod
    def _rebalance(ex: SimulatedExchange, target: float, price: float, t) -> None:
        eq = ex.equity(price)
        want_value = target * eq
        have_value = ex.base_balance * price
        delta = want_value - have_value
        if target <= 0:
            ex.sell_all(price, t, "signal")
        elif delta > ex.min_order_value:
            ex.buy_with_quote(delta, price, t, "signal")
        elif delta < -ex.min_order_value:
            ex.market_sell(min(-delta / price, ex.base_balance), price, t, "signal")
