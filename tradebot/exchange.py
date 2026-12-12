"""A simulated spot exchange with real-style balances, fees and slippage.

The exchange holds two balances: a quote currency (cash, e.g. USDT) and a
base currency (the coin, e.g. BTC). It is long-only, like a normal spot
account: you can't sell coins you don't have, and you can't spend cash you
don't have.

Costs are modeled the way real exchanges charge them:
  * slippage: buys fill slightly above the reference price and sells
    slightly below it (set in basis points; 5 bps = 0.05%)
  * fees: a percentage of the trade's value, charged in the quote currency
"""

from __future__ import annotations

import pandas as pd

from .models import Fill, Side, Trade

_EPS = 1e-12


class InsufficientFunds(Exception):
    pass


class SimulatedExchange:
    def __init__(
        self,
        starting_balance: float,
        fee_rate: float = 0.001,
        slippage_bps: float = 5.0,
        min_order_value: float = 10.0,
        base_currency: str = "BTC",
        quote_currency: str = "USDT",
    ):
        if starting_balance <= 0:
            raise ValueError("starting_balance must be positive")
        self.starting_balance = float(starting_balance)
        self.quote_balance = float(starting_balance)
        self.base_balance = 0.0
        self.fee_rate = float(fee_rate)
        self.slippage = float(slippage_bps) / 10_000
        self.min_order_value = float(min_order_value)
        self.base_currency = base_currency
        self.quote_currency = quote_currency

        self.fills: list[Fill] = []
        self.trades: list[Trade] = []
        self.total_fees = 0.0
        self._next_order_id = 1
        self._open: dict | None = None  # bookkeeping for the current round trip

    # ------------------------------------------------------------------ state
    def equity(self, price: float) -> float:
        """Total account value in quote currency at the given price."""
        return self.quote_balance + self.base_balance * price

    @property
    def in_position(self) -> bool:
        return self.base_balance > _EPS

    @property
    def avg_entry_price(self) -> float | None:
        """Average fill price of the open position, or None if flat."""
        if self._open is None or self._open["qty_bought"] <= 0:
            return None
        return self._open["buy_value"] / self._open["qty_bought"]

    def fill_price(self, side: Side, ref_price: float) -> float:
        if side is Side.BUY:
            return ref_price * (1 + self.slippage)
        return ref_price * (1 - self.slippage)

    def max_buy_qty(self, ref_price: float) -> float:
        """Most coins the current cash can buy, after slippage and fees."""
        p = self.fill_price(Side.BUY, ref_price)
        return self.quote_balance / (p * (1 + self.fee_rate))

    # ----------------------------------------------------------------- orders
    def market_buy(self, qty: float, ref_price: float, ts: pd.Timestamp, reason: str) -> Fill:
        if qty <= 0:
            raise ValueError("qty must be positive")
        price = self.fill_price(Side.BUY, ref_price)
        value = qty * price
        fee = value * self.fee_rate
        total = value + fee
        if total > self.quote_balance * (1 + 1e-9):
            raise InsufficientFunds(
                f"need {total:.2f} {self.quote_currency}, have {self.quote_balance:.2f}"
            )
        self.quote_balance = max(self.quote_balance - total, 0.0)
        self.base_balance += qty
        self.total_fees += fee

        if self._open is None:
            self._open = {
                "entry_time": ts, "qty_bought": 0.0, "buy_value": 0.0,
                "cost": 0.0, "qty_sold": 0.0, "sell_value": 0.0,
                "proceeds": 0.0, "fees": 0.0,
            }
        o = self._open
        o["qty_bought"] += qty
        o["buy_value"] += value
        o["cost"] += total
        o["fees"] += fee
        return self._record(ts, Side.BUY, qty, ref_price, price, fee, reason)

    def market_sell(self, qty: float, ref_price: float, ts: pd.Timestamp, reason: str) -> Fill:
        if qty <= 0:
            raise ValueError("qty must be positive")
        if qty > self.base_balance * (1 + 1e-9):
            raise InsufficientFunds(
                f"need {qty:.8f} {self.base_currency}, have {self.base_balance:.8f}"
            )
        qty = min(qty, self.base_balance)
        price = self.fill_price(Side.SELL, ref_price)
        value = qty * price
        fee = value * self.fee_rate
        self.base_balance -= qty
        if self.base_balance * price < 1e-8:  # clear floating-point dust
            self.base_balance = 0.0
        self.quote_balance += value - fee
        self.total_fees += fee

        o = self._open
        if o is not None:
            o["qty_sold"] += qty
            o["sell_value"] += value
            o["proceeds"] += value - fee
            o["fees"] += fee
        fill = self._record(ts, Side.SELL, qty, ref_price, price, fee, reason)
        if not self.in_position and o is not None:
            self._close_round_trip(ts, reason)
        return fill

    def record_external(self, side: Side, qty: float, price: float, fee: float,
                        ts: pd.Timestamp, reason: str) -> Fill:
        """Book a fill that really happened on an exchange, at its actual price and fee."""
        if qty <= 0:
            raise ValueError("qty must be positive")
        if side is Side.BUY:
            value = qty * price
            total = value + fee
            self.quote_balance = max(self.quote_balance - total, 0.0)
            self.base_balance += qty
            self.total_fees += fee
            if self._open is None:
                self._open = {"entry_time": ts, "qty_bought": 0.0, "buy_value": 0.0, "cost": 0.0,
                              "qty_sold": 0.0, "sell_value": 0.0, "proceeds": 0.0, "fees": 0.0}
            o = self._open
            o["qty_bought"] += qty; o["buy_value"] += value; o["cost"] += total; o["fees"] += fee
            return self._record(ts, Side.BUY, qty, price, price, fee, reason)
        qty = min(qty, self.base_balance)
        value = qty * price
        self.base_balance -= qty
        if self.base_balance * price < 1e-8:
            self.base_balance = 0.0
        self.quote_balance += value - fee
        self.total_fees += fee
        o = self._open
        if o is not None:
            o["qty_sold"] += qty; o["sell_value"] += value; o["proceeds"] += value - fee; o["fees"] += fee
        fill = self._record(ts, Side.SELL, qty, price, price, fee, reason)
        if not self.in_position and o is not None:
            self._close_round_trip(ts, reason)
        return fill

    def buy_with_quote(self, quote_amount: float, ref_price: float, ts: pd.Timestamp, reason: str) -> Fill | None:
        """Spend up to `quote_amount` of cash (fees included). Returns None if below the minimum order."""
        quote_amount = min(quote_amount, self.quote_balance)
        if quote_amount < self.min_order_value:
            return None
        p = self.fill_price(Side.BUY, ref_price)
        qty = quote_amount / (p * (1 + self.fee_rate))
        return self.market_buy(qty, ref_price, ts, reason)

    def sell_all(self, ref_price: float, ts: pd.Timestamp, reason: str) -> Fill | None:
        if not self.in_position:
            return None
        return self.market_sell(self.base_balance, ref_price, ts, reason)

    # ------------------------------------------------------------ persistence
    def to_state(self) -> dict:
        """Everything needed to resume this account later (fills/trades are logged separately)."""
        o = None
        if self._open is not None:
            o = {**self._open, "entry_time": self._open["entry_time"].isoformat()}
        return {
            "starting_balance": self.starting_balance,
            "quote_balance": self.quote_balance,
            "base_balance": self.base_balance,
            "total_fees": self.total_fees,
            "next_order_id": self._next_order_id,
            "open_round_trip": o,
            "n_trades": len(self.trades) + getattr(self, "_prior_trades", 0),
        }

    def load_state(self, s: dict) -> None:
        self.starting_balance = s["starting_balance"]
        self.quote_balance = s["quote_balance"]
        self.base_balance = s["base_balance"]
        self.total_fees = s["total_fees"]
        self._next_order_id = s["next_order_id"]
        self._prior_trades = s.get("n_trades", 0)
        o = s.get("open_round_trip")
        self._open = {**o, "entry_time": pd.Timestamp(o["entry_time"])} if o else None

    # -------------------------------------------------------------- internals
    def _record(self, ts, side, qty, ref_price, price, fee, reason) -> Fill:
        fill = Fill(
            order_id=self._next_order_id, timestamp=ts, side=side, qty=qty,
            ref_price=ref_price, price=price, fee=fee, reason=reason,
            quote_after=self.quote_balance, base_after=self.base_balance,
        )
        self._next_order_id += 1
        self.fills.append(fill)
        return fill

    def _close_round_trip(self, ts, reason: str) -> None:
        o = self._open
        pnl = o["proceeds"] - o["cost"]
        self.trades.append(Trade(
            entry_time=o["entry_time"],
            exit_time=ts,
            qty=o["qty_bought"],
            entry_price=o["buy_value"] / o["qty_bought"],
            exit_price=o["sell_value"] / o["qty_sold"] if o["qty_sold"] else 0.0,
            cost=o["cost"],
            proceeds=o["proceeds"],
            fees=o["fees"],
            pnl=pnl,
            pnl_pct=pnl / o["cost"] if o["cost"] else 0.0,
            exit_reason=reason,
        ))
        self._open = None
