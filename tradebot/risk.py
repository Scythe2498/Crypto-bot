"""Risk controls that sit between the strategy and the exchange.

The strategy says what it wants; the risk manager decides what it gets.
"""

from __future__ import annotations

import pandas as pd

from .config import RiskConfig


class RiskManager:
    def __init__(self, cfg: RiskConfig):
        self.cfg = cfg
        self.killed = False           # max drawdown hit: no more trading this run
        self.day = None
        self.day_start_equity = None
        self.day_halted = False       # daily loss limit hit: no new entries until tomorrow
        self.peak_equity = None
        self.cooldown_until = -1
        self._last_equity = None
        self.events: list[dict] = []  # log of every time a control kicked in

    # ------------------------------------------------------------ price levels
    def stop_price(self, entry_price: float | None) -> float | None:
        if entry_price is None or self.cfg.stop_loss_pct <= 0:
            return None
        return entry_price * (1 - self.cfg.stop_loss_pct)

    def take_profit_price(self, entry_price: float | None) -> float | None:
        if entry_price is None or self.cfg.take_profit_pct <= 0:
            return None
        return entry_price * (1 + self.cfg.take_profit_pct)

    # ------------------------------------------------------------- bar checks
    def on_bar_close(self, i: int, ts: pd.Timestamp, equity: float) -> str | None:
        """Update daily and drawdown tracking. Returns a reason to sell everything, or None."""
        day = ts.date()
        if day != self.day:
            self.day = day
            self.day_start_equity = self._last_equity if self._last_equity is not None else equity
            self.day_halted = False
        self._last_equity = equity
        self.peak_equity = equity if self.peak_equity is None else max(self.peak_equity, equity)

        if self.killed:
            return None
        if self.cfg.max_drawdown_pct > 0:
            dd = 1 - equity / self.peak_equity
            if dd >= self.cfg.max_drawdown_pct:
                self.killed = True
                self._log(ts, "max_drawdown", f"drawdown {dd:.1%} from peak; trading stopped")
                return "max_drawdown"
        if self.cfg.daily_loss_limit_pct > 0 and not self.day_halted:
            day_loss = 1 - equity / self.day_start_equity
            if day_loss >= self.cfg.daily_loss_limit_pct:
                self.day_halted = True
                self._log(ts, "daily_loss_limit", f"down {day_loss:.1%} today; paused until tomorrow")
                return "daily_loss_limit"
        return None

    def notify_stop(self, i: int, ts: pd.Timestamp, reason: str) -> None:
        self.cooldown_until = i + self.cfg.cooldown_bars
        self._log(ts, reason, f"cooling down for {self.cfg.cooldown_bars} bars")

    # --------------------------------------------------------------- approval
    def approve(self, target: float, in_position: bool, i: int) -> float | None:
        """Turn the strategy's wanted exposure into an allowed one. None = do nothing."""
        target = max(0.0, min(1.0, target))
        if self.killed or self.day_halted:
            return 0.0
        if target > 0 and not in_position and i < self.cooldown_until:
            return None
        return target * self.cfg.max_position_pct

    # ------------------------------------------------------------ persistence
    _STATE_FIELDS = ("killed", "day_start_equity", "day_halted", "peak_equity",
                     "cooldown_until", "_last_equity")

    def to_state(self) -> dict:
        s = {k: getattr(self, k) for k in self._STATE_FIELDS}
        s["day"] = self.day.isoformat() if self.day else None
        return s

    def load_state(self, s: dict) -> None:
        for k in self._STATE_FIELDS:
            if k in s:
                setattr(self, k, s[k])
        self.day = pd.Timestamp(s["day"]).date() if s.get("day") else None

    def _log(self, ts, kind, detail):
        self.events.append({"timestamp": ts, "event": kind, "detail": detail})
