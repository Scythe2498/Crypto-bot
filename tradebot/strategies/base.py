"""The interface every strategy implements.

A strategy looks at price history and answers one question at the close of
each bar: "what fraction of the account should be in the coin?"

  * return 1.0 to be fully in (subject to the risk manager's position cap)
  * return 0.0 to be fully out
  * return something in between for a partial position
  * return None for "no opinion, keep whatever we have"

The engine executes the answer at the NEXT bar's open, so a strategy can
never trade on a price it couldn't have known yet.

For speed, strategies compute their indicators once for the whole dataset in
`prepare()`, then `signal(i)` only reads values up to and including bar i.
Indicators must only use past data (rolling windows, ewm, shift); never
anything like a centered window or a future value.
"""

from __future__ import annotations

from abc import ABC, abstractmethod

import pandas as pd


class Strategy(ABC):
    name: str = "base"
    # Benchmarks set this False so they run without stops/limits and stay a pure yardstick.
    uses_risk_controls: bool = True
    # A strategy can bring its own exits (checked on every price, like a stop order):
    # sell when up `target_pct` or down `stop_pct` from the price paid. None = use risk settings.
    target_pct: float | None = None
    stop_pct: float | None = None
    # Strategies that also watch BTC (the market signal) set this and implement set_market().
    needs_market: bool = False

    def set_market(self, market) -> None:
        pass

    def __init__(self, **params):
        self.params = params
        self.in_position = False
        self.entry_price: float | None = None
        self.cost: float | None = None

    @property
    def warmup(self) -> int:
        """Bars of history needed before signals are meaningful."""
        return 0

    @abstractmethod
    def prepare(self, df: pd.DataFrame) -> None:
        ...

    @abstractmethod
    def signal(self, i: int) -> float | None:
        ...

    def set_cost(self, round_trip: float | None) -> None:
        """What a buy + sell currently costs (spread + fees), so strategies can adapt. Optional."""
        self.cost = round_trip

    def set_position(self, in_position: bool, entry_price: float | None) -> None:
        """Called by the engine before each signal() so strategies can see what they hold.

        entry_price is the average price actually paid (spread and fees included).
        """
        self.in_position = in_position
        self.entry_price = entry_price

    def exit_levels(self, entry_price: float | None, risk) -> tuple[float | None, float | None]:
        """(stop price, take-profit price) for an open position."""
        if entry_price is None:
            return None, None
        stop = entry_price * (1 - self.stop_pct) if self.stop_pct else risk.stop_price(entry_price)
        tp = entry_price * (1 + self.target_pct) if self.target_pct else risk.take_profit_price(entry_price)
        return stop, tp

    def describe(self) -> str:
        if not self.params:
            return self.name
        args = ", ".join(f"{k}={v}" for k, v in self.params.items())
        return f"{self.name}({args})"
