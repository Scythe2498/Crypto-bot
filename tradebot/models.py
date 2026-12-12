"""Plain data records shared across the framework."""

from __future__ import annotations

from dataclasses import dataclass, asdict
from enum import Enum

import pandas as pd


class Side(str, Enum):
    BUY = "buy"
    SELL = "sell"


@dataclass
class Fill:
    """One executed order on the simulated exchange."""

    order_id: int
    timestamp: pd.Timestamp
    side: Side
    qty: float            # base currency amount (e.g. BTC)
    ref_price: float      # price before slippage (the bar's open/close/stop level)
    price: float          # actual fill price after slippage
    fee: float            # fee charged, in quote currency (e.g. USDT)
    reason: str           # why the order happened: "signal", "stop_loss", ...
    quote_after: float    # quote balance after the fill
    base_after: float     # base balance after the fill

    def to_dict(self) -> dict:
        d = asdict(self)
        d["side"] = self.side.value
        return d


@dataclass
class Trade:
    """A completed round trip: from flat, into a position, and back to flat."""

    entry_time: pd.Timestamp
    exit_time: pd.Timestamp
    qty: float
    entry_price: float    # average buy price (after slippage)
    exit_price: float     # average sell price (after slippage)
    cost: float           # total quote spent, fees included
    proceeds: float       # total quote received, fees deducted
    fees: float
    pnl: float            # proceeds - cost
    pnl_pct: float        # pnl / cost
    exit_reason: str

    @property
    def duration(self) -> pd.Timedelta:
        return self.exit_time - self.entry_time

    def to_dict(self) -> dict:
        d = asdict(self)
        d["duration_hours"] = self.duration / pd.Timedelta(hours=1)
        return d
