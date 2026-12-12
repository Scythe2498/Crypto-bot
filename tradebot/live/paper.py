"""Paper trading: real live prices, simulated money.

The loop:
  * every few seconds, fetch the live bid/ask
  * group those prices into candles, one per decision interval (e.g. every 1 day 6 hours)
  * on every price update, check the stop-loss / take-profit
  * when an interval ends, ask the strategy what it wants, run it past the risk
    manager, and fill any order immediately at the live price:
    buys at the ask, sells at the bid (exactly what you'd pay on the exchange)

Each combination of price source, coin, interval and strategy gets its own saved
wallet, so you can stop (Ctrl+C or the Stop button) and pick up later.
"""

from __future__ import annotations

import json
import threading
import time
from collections import deque
from dataclasses import dataclass
from pathlib import Path

import pandas as pd

from ..config import Config, RiskConfig
from ..exchange import SimulatedExchange
from ..models import Side
from ..risk import RiskManager
from ..strategies import Strategy
from .feeds import FeedError, FeedFinished, Quote, format_interval

STATE_VERSION = 2


@dataclass
class PaperSettings:
    symbol: str = "BTC-USD"
    interval_seconds: int = 3600
    starting_balance: float = 1000.0
    fee_rate: float = 0.0
    poll_seconds: float | None = None   # None = choose from the interval
    history_bars: int = 300

    @property
    def poll(self) -> float:
        if self.poll_seconds:
            return self.poll_seconds
        return max(2.0, min(5.0, self.interval_seconds / 5))


def wallet_dir(root: Path, feed: str, symbol: str, interval_seconds: int, strategy_name: str) -> Path:
    coin = symbol.split("-")[0]
    return Path(root) / feed / f"{coin}_{format_interval(interval_seconds).replace(' ', '')}_{strategy_name}"


class PaperTrader:
    def __init__(self, cfg: Config, settings: PaperSettings, feed, strategy: Strategy,
                 state_dir: str | Path, reset: bool = False, log=print, persist: bool = True,
                 broker=None):
        """persist=False keeps everything in memory (used for demo runs, which always start fresh).

        broker: a RealBroker for scheduled bots with Real orders switched on; None = simulated fills."""
        self.cfg = cfg
        self.persist = persist
        self.broker = broker
        self.money_label = "REAL" if broker else "SIMULATED"
        self.last_order_error: str | None = None
        self._last_save = 0.0
        self._saved_fills = 0
        self.settings = settings
        self.feed = feed
        self.strategy = strategy
        self.symbol = settings.symbol
        self.bar_seconds = int(settings.interval_seconds)
        self.interval_label = format_interval(self.bar_seconds)
        self._print = log
        self.lock = threading.RLock()

        base, _, quote = self.symbol.partition("-")
        self.base, self.quote_ccy = base, quote or "USD"
        self.ex = SimulatedExchange(
            starting_balance=settings.starting_balance, fee_rate=settings.fee_rate,
            slippage_bps=0, min_order_value=cfg.costs.min_order_value,
            base_currency=self.base, quote_currency=self.quote_ccy)
        risk_cfg = cfg.risk if strategy.uses_risk_controls else RiskConfig(
            max_position_pct=1.0, stop_loss_pct=0, take_profit_pct=0,
            daily_loss_limit_pct=0, max_drawdown_pct=0, cooldown_bars=0)
        self.risk = RiskManager(risk_cfg)

        self.dir = Path(state_dir)
        if persist:
            self.dir.mkdir(parents=True, exist_ok=True)
        self.state_file = self.dir / "state.json"
        self.bar_index = 0
        self.current_target = 0.0
        self.start_price: float | None = None
        self.start_ask: float | None = None
        self.started_at: str | None = None
        self.ticks: deque = deque(maxlen=3000)   # recent live prices, for the LIVE chart
        self.last_quote: Quote | None = None
        self.candle: dict | None = None
        self.history: pd.DataFrame | None = None
        self.market: pd.DataFrame | None = None   # BTC prices, for strategies with the BTC signal
        self.status = "Starting"
        self.log_lines: deque[str] = deque(maxlen=200)
        self.fill_log: list[dict] = []
        self.equity_log: list[dict] = []
        self._fills_written = 0
        self._trades_written = 0
        self._events_seen = 0

        if reset:
            for f in ("state.json", "fills.csv", "trades.csv", "equity.csv", "log.txt"):
                (self.dir / f).unlink(missing_ok=True)
        elif persist and self.state_file.exists():
            self._load()

    # ------------------------------------------------------------------ logging
    def log(self, msg: str) -> None:
        self._print(msg)
        self.log_lines.append(msg)
        if self.persist:
            try:
                with open(self.dir / "log.txt", "a", encoding="utf-8") as f:
                    f.write(msg + "\n")
            except OSError:
                pass  # e.g. the file is briefly locked by antivirus; the on-screen log still has it

    def money(self, v: float) -> str:
        return f"${v:,.2f}"

    def px(self, v: float) -> str:
        return fmt_price(v)

    # -------------------------------------------------------------------- state
    def _load(self) -> None:
        s = json.loads(self.state_file.read_text())
        if s.get("version") != STATE_VERSION:
            raise SystemExit(f"The saved wallet in {self.dir} is from an older version. "
                             "Start a fresh wallet (Reset / --reset).")
        mismatch = [(k, s.get(k), v) for k, v in (
            ("symbol", self.symbol), ("interval_seconds", self.bar_seconds),
            ("strategy", self.strategy.describe())) if s.get(k) != v]
        if mismatch:
            what = ", ".join(f"{k}: saved {a!r} vs now {b!r}" for k, a, b in mismatch)
            raise SystemExit(
                f"The saved wallet in {self.dir} was made with different settings ({what}).\n"
                "Start a fresh wallet with --reset.")
        self.ex.load_state(s["exchange"])
        self.risk.load_state(s["risk"])
        self.bar_index = s["bar_index"]
        self.current_target = s["current_target"]
        self.start_price = s["start_price"]
        self.start_ask = s.get("start_ask") or s["start_price"]
        self.started_at = s["started_at"]
        if s.get("last_mid"):
            self.last_quote = Quote(pd.Timestamp(s["last_update"]), s["last_bid"], s["last_ask"], s["last_mid"])
        for name, target in (("fills.csv", self.fill_log), ("equity.csv", self.equity_log)):
            p = self.dir / name
            if p.exists():
                target.extend(pd.read_csv(p).to_dict("records"))
        self._fills_written = len(self.ex.fills)
        log_file = self.dir / "log.txt"
        if log_file.exists():  # show what happened while the dashboard was closed
            try:
                self.log_lines.extend(log_file.read_text(encoding="utf-8", errors="replace").splitlines()[-200:])
            except OSError:
                pass

    def save(self) -> None:
        q = self.last_quote
        s = {
            "version": STATE_VERSION,
            "symbol": self.symbol,
            "interval_seconds": self.bar_seconds,
            "interval": self.interval_label,
            "strategy": self.strategy.describe(),
            "strategy_name": self.strategy.name,
            "feed": self.feed.name,
            "started_at": self.started_at,
            "start_price": self.start_price,
            "start_ask": self.start_ask,
            "bar_index": self.bar_index,
            "current_target": self.current_target,
            "last_update": q.ts.isoformat() if q else None,
            "last_bid": q.bid if q else None,
            "last_ask": q.ask if q else None,
            "last_mid": q.mid if q else None,
            "exchange": self.ex.to_state(),
            "risk": self.risk.to_state(),
        }
        self._flush_records()
        if not self.persist:
            return
        self._last_save = time.monotonic()
        self._saved_fills = len(self.ex.fills)
        tmp = self.state_file.with_suffix(".tmp")
        # Windows can briefly lock a file (antivirus, search indexing, backup tools).
        # Retry for a moment instead of crashing; if it's still locked, try again on the next save.
        for attempt in range(8):
            try:
                tmp.write_text(json.dumps(s, indent=2, default=str))
                tmp.replace(self.state_file)
                return
            except PermissionError:
                time.sleep(0.05 * (attempt + 1))
        self.log("  (couldn't save the wallet file just now - Windows had it locked; will retry)")

    def save_soon(self) -> None:
        """Save after any trade right away; otherwise at most every few seconds."""
        if len(self.ex.fills) != self._saved_fills or time.monotonic() - self._last_save >= 5:
            self.save()
        else:
            self._flush_records()

    def _append_csv(self, name: str, rows: list[dict]) -> None:
        if not rows or not self.persist:
            return
        path = self.dir / name
        for attempt in range(8):
            try:
                pd.DataFrame(rows).to_csv(path, mode="a", header=not path.exists(), index=False)
                return
            except PermissionError:
                time.sleep(0.05 * (attempt + 1))

    def _flush_records(self) -> None:
        new_fills = []
        for f in self.ex.fills[self._fills_written:]:
            d = f.to_dict()
            d["timestamp"] = f.timestamp.isoformat()
            d["value"] = f.qty * f.price
            new_fills.append(d)
        self._append_csv("fills.csv", new_fills)
        self.fill_log.extend(new_fills)
        self._fills_written = len(self.ex.fills)
        self._append_csv("trades.csv", [t.to_dict() for t in self.ex.trades[self._trades_written:]])
        self._trades_written = len(self.ex.trades)
        for e in self.risk.events[self._events_seen:]:
            self.log(f"  RISK  {e['event']}: {e['detail']}")
        self._events_seen = len(self.risk.events)

    # --------------------------------------------------------------------- loop
    @property
    def bars_needed(self) -> int:
        return self.strategy.warmup + 1

    def run(self, max_ticks: int | None = None, stop_event: threading.Event | None = None,
            tick_delay: float = 0.0, ticks_per_step: int = 1) -> None:
        """tick_delay / ticks_per_step pace the demo feed: pause tick_delay after every N prices."""
        stop_event = stop_event or threading.Event()
        need = max(self.settings.history_bars, self.strategy.warmup + 10)
        self.log(f"Paper trading {self.symbol}, deciding every {self.interval_label}, "
                 f"strategy {self.strategy.describe()}. Prices: {self.feed.name}. Money: {self.money_label}.")
        self.status = "Loading price history"
        self.log("Loading price history to warm up the strategy...")
        self.history = None
        for attempt in range(3):
            try:
                self.history = self.feed.history(self.symbol, self.bar_seconds, need)
                break
            except FeedError as e:
                if attempt == 2:
                    self.log(f"  couldn't download past prices ({e})")
                    break
                self.log(f"  history download failed ({e}); retrying...")
                if stop_event.wait(3):
                    return
        if (self.history is None or len(self.history) <= self.strategy.warmup) and self.feed.name != "replay":
            from ..pastdata import bundled_bars
            fallback = bundled_bars(self.base, self.bar_seconds, need)
            if len(fallback) > (0 if self.history is None else len(self.history)):
                self.history = fallback
                self.log(f"  using the bundled price history instead (up to {fallback.index[-1]:%Y-%m-%d %H:%M} UTC)")
        if self.history is None:
            raise SystemExit(
                "Couldn't get past prices to warm up the strategy. Check your internet connection: "
                "warm-up prices come from Coinbase's public API (api.exchange.coinbase.com).")
        if len(self.history):
            self.log(f"  got {len(self.history)} past intervals, from {self.history.index[0]:%Y-%m-%d %H:%M} UTC")
        else:
            self.log("  no past prices available for this interval; collecting live ones instead")
        if getattr(self.strategy, "needs_market", False) and self.base != "BTC" and self.feed.name != "replay":
            try:
                self.market = self.feed.history("BTC-USD", self.bar_seconds, need)
                self.strategy.set_market(self.market)
                self.log(f"  also watching BTC for the market signal ({len(self.market)} past intervals)")
            except FeedError as e:
                self.log(f"  couldn't load BTC prices ({e}); running without the BTC signal")
        if len(self.history) <= self.strategy.warmup:
            self.log(f"  the strategy needs {self.bars_needed} intervals of prices before it can decide; "
                     f"it will start once it has collected them")
        if self.started_at:
            self.log(f"Resuming saved {'' if self.broker else 'simulated '}wallet: {self.money(self.ex.quote_balance)} cash + "
                     f"{fmt_qty(self.ex.base_balance)} {self.base}")
        else:
            self.log(f"New simulated wallet with {self.money(self.ex.starting_balance)}")
        if self.feed.realtime:
            self.log(f"Checking the price every {self.settings.poll:g}s.")

        ticks, failures = 0, 0
        try:
            while (max_ticks is None or ticks < max_ticks) and not stop_event.is_set():
                try:
                    q = self.feed.quote(self.symbol)
                    failures = 0
                except FeedFinished:
                    self.log("Demo data finished.")
                    break
                except FeedError as e:
                    failures += 1
                    wait = min(300, self.settings.poll * 2 ** min(failures, 5))
                    self.status = "Price check failed, retrying"
                    self.log(f"  price fetch failed ({e}); retrying in {wait:.0f}s")
                    stop_event.wait(wait)
                    continue
                self.on_quote(q)
                ticks += 1
                if self.feed.realtime:
                    stop_event.wait(self.settings.poll)
                elif tick_delay and ticks % max(1, ticks_per_step) == 0:
                    stop_event.wait(tick_delay)
        except KeyboardInterrupt:
            self.log("Stopping...")
        finally:
            with self.lock:
                if self.last_quote:
                    self.save()
                self.status = "Stopped"
            self.log("Stopped. Wallet saved.")

    # ------------------------------------------------------------------- events
    def on_quote(self, q: Quote) -> None:
        with self.lock:
            if self.start_price is None:
                self.start_price = q.mid
                self.start_ask = q.ask
                self.started_at = q.ts.isoformat()
            self.ticks.append((q.ts, q.bid, q.ask, q.mid))
            bucket = q.ts.floor(f"{self.bar_seconds}s")
            if self.candle is not None and bucket > self.candle["t"]:
                self._close_candle(q)
            if self.candle is None or bucket > self.candle["t"]:
                self.candle = {"t": bucket, "open": q.mid, "high": q.mid, "low": q.mid, "close": q.mid}
            else:
                c = self.candle
                c["high"] = max(c["high"], q.mid)
                c["low"] = min(c["low"], q.mid)
                c["close"] = q.mid
            self.last_quote = q
            self._check_exits(q)
            have = len(self.history) if self.history is not None else 0
            if self.risk.killed:
                self.status = "Stopped trading: max loss limit hit"
            elif have < self.bars_needed:
                self.status = f"Warming up: {have} of {self.bars_needed} intervals collected"
            else:
                self.status = "Running"

    def _check_exits(self, q: Quote) -> None:
        if not self.ex.in_position:
            return
        stop, tp = self.strategy.exit_levels(self.ex.avg_entry_price, self.risk)
        if stop is not None and q.bid <= stop:
            f = self._sell(self.ex.base_balance, q, "stop_loss")
            if f is None:
                return
            self.risk.notify_stop(self.bar_index, q.ts, "stop_loss")
            self.current_target = 0.0
            self.log(f"{q.ts:%Y-%m-%d %H:%M:%S}  STOP-LOSS  sold {fmt_qty(f.qty)} {self.base} @ {self.px(f.price)}")
            self.save()
        elif tp is not None and q.bid >= tp:
            f = self._sell(self.ex.base_balance, q, "take_profit")
            if f is None:
                return
            self.current_target = 0.0
            self.log(f"{q.ts:%Y-%m-%d %H:%M:%S}  TAKE-PROFIT  sold {fmt_qty(f.qty)} {self.base} @ {self.px(f.price)}")
            self.save()

    def _close_candle(self, q: Quote) -> None:
        c = self.candle
        row = pd.DataFrame([{k: c[k] for k in ("open", "high", "low", "close")} | {"volume": 0.0}],
                           index=pd.DatetimeIndex([c["t"]], name="timestamp"))
        hist = self.history[self.history.index < c["t"]] if len(self.history) else None
        self.history = row if hist is None or hist.empty else pd.concat([hist, row])
        self.history = self.history.tail(max(self.settings.history_bars, self.strategy.warmup + 10) * 2)
        self.bar_index += 1

        actions: list[str] = []
        equity = self.ex.equity(q.bid)
        halt = self.risk.on_bar_close(self.bar_index, c["t"], equity)
        if halt and self.ex.in_position:
            f = self._sell(self.ex.base_balance, q, halt)
            if f is not None:
                self.current_target = 0.0
                actions.append(f"SELL {fmt_qty(f.qty)} @ {self.px(f.price)} ({halt})")

        if self.market is not None:  # add the latest BTC price for the market signal
            try:
                bq = self.feed.quote("BTC-USD")
                brow = pd.DataFrame([{"open": bq.mid, "high": bq.mid, "low": bq.mid, "close": bq.mid, "volume": 0.0}],
                                    index=pd.DatetimeIndex([c["t"]], name="timestamp"))
                self.market = pd.concat([self.market[self.market.index < c["t"]], brow]).tail(len(self.history) + 10)
                self.strategy.set_market(self.market)
            except (FeedError, FeedFinished):
                pass  # keep the last known BTC prices

        want = None
        if len(self.history) > self.strategy.warmup:
            self.strategy.prepare(self.history)
            self.strategy.set_position(self.ex.in_position, self.ex.avg_entry_price)
            self.strategy.set_cost(q.spread_pct + 2 * self.ex.fee_rate)
            want = self.strategy.signal(len(self.history) - 1)
        if want is not None:
            target = self.risk.approve(want, self.ex.in_position, self.bar_index)
            if target is not None and abs(target - self.current_target) > 1e-9:
                done, ok = self._rebalance(target, q)
                actions += done
                if ok:  # a failed real order is tried again at the next decision
                    self.current_target = target

        equity = self.ex.equity(q.bid)
        pnl = equity / self.ex.starting_balance - 1
        pos = "IN " if self.ex.in_position else "OUT"
        line = (f"{c['t']:%Y-%m-%d %H:%M}  {self.base} {self.px(c['close']):>12}  {pos}  "
                f"value {self.money(equity)} ({pnl:+.2%})")
        if actions:
            line += "  <- " + "; ".join(actions)
        self.log(line)
        row = {"timestamp": c["t"].isoformat(), "close": c["close"], "bid": q.bid, "ask": q.ask,
               "equity": equity, "quote_balance": self.ex.quote_balance,
               "base_balance": self.ex.base_balance, "target": self.current_target}
        self._append_csv("equity.csv", [row])
        self.equity_log.append(row)
        if not self.persist and len(self.equity_log) > 100_000:   # endless demo: keep memory bounded
            self.equity_log = self.equity_log[::2]
        self.save_soon()

    def _rebalance(self, target: float, q: Quote) -> tuple[list[str], bool]:
        """Move toward the target. Returns (what was done, whether it worked)."""
        ex = self.ex
        equity = ex.equity(q.bid)
        delta = target * equity - ex.base_balance * q.bid
        f, tried = None, False
        if target <= 0:
            if ex.in_position:
                tried, f = True, self._sell(ex.base_balance, q, "signal")
        elif delta > ex.min_order_value:
            tried, f = True, self._buy(delta, q, "signal")
        elif delta < -ex.min_order_value:
            tried, f = True, self._sell(min(-delta / q.bid, ex.base_balance), q, "signal")
        if f is None:
            return ([f"order failed: {self.last_order_error}"] if tried and self.last_order_error else []), \
                   not (tried and self.last_order_error)
        tag = " (REAL order)" if self.broker else ""
        return [f"{f.side.value.upper()} {fmt_qty(f.qty)} {self.base} @ {self.px(f.price)}{tag}"], True

    # ---------------------------------------------------------------- orders
    def _buy(self, usd: float, q: Quote, reason: str):
        """Spend up to `usd` of this wallet's cash. Simulated, or a real order through the broker."""
        self.last_order_error = None
        if not self.broker:
            return self.ex.buy_with_quote(usd, q.ask, q.ts, reason)
        usd = min(usd, self.ex.quote_balance)
        if usd < self.ex.min_order_value:
            return None
        try:
            r = self.broker.buy(self.symbol, usd, q)
        except Exception as e:  # noqa: BLE001 - any failure: nothing booked, reported to the user
            return self._order_failed("buy", usd=usd, error=e)
        f = self.ex.record_external(Side.BUY, r.qty, r.price, r.fee, q.ts, reason)
        self.log(f"  REAL BUY filled on {self.feed.name}: {fmt_qty(r.qty)} {self.base} @ {self.px(r.price)}"
                 f" (order {r.order_id})")
        self.save()
        return f

    def _sell(self, qty: float, q: Quote, reason: str):
        self.last_order_error = None
        qty = min(qty, self.ex.base_balance)
        if qty <= 0:
            return None
        if not self.broker:
            return self.ex.market_sell(qty, q.bid, q.ts, reason)
        try:
            r = self.broker.sell(self.symbol, qty, q)
        except Exception as e:  # noqa: BLE001
            return self._order_failed("sell", qty=qty, error=e)
        f = self.ex.record_external(Side.SELL, r.qty, r.price, r.fee, q.ts, reason)
        self.log(f"  REAL SELL filled on {self.feed.name}: {fmt_qty(r.qty)} {self.base} @ {self.px(r.price)}"
                 f" (order {r.order_id})")
        self.save()
        return f

    def _order_failed(self, side: str, error: Exception, usd: float | None = None, qty: float | None = None):
        what = f"${usd:,.2f} of {self.base}" if usd is not None else f"{fmt_qty(qty)} {self.base}"
        self.last_order_error = str(error).splitlines()[0] if str(error) else type(error).__name__
        self.log(f"  REAL {side.upper()} of {what} NOT done: {self.last_order_error}")
        return None

    # ------------------------------------------------------------- for the UI
    def snapshot(self, max_points: int = 600) -> dict:
        with self.lock:
            q = self.last_quote
            bid = q.bid if q else None
            start = self.ex.starting_balance
            coin_value = self.ex.base_balance * bid if bid else 0.0
            total = self.ex.quote_balance + coin_value
            next_at = (self.candle["t"] + pd.Timedelta(seconds=self.bar_seconds)).isoformat() if self.candle else None

            # Coins: the wallet measured in coins (cash counted as what it would buy now),
            # versus the coins $start would have bought at the very first price and held.
            coins = None
            if q and self.start_ask:
                fee = 1 + self.ex.fee_rate
                held = start / (self.start_ask * fee)
                now_coins = self.ex.base_balance + self.ex.quote_balance / (q.ask * fee)
                coins = {"wallet_coins": now_coins, "held_coins": held,
                         "extra_coins": now_coins - held, "gain_pct": now_coins / held - 1}

            eq = self.equity_log
            if len(eq) > max_points:
                step = -(-len(eq) // max_points)
                eq = eq[::step] + ([eq[-1]] if (len(eq) - 1) % step else [])
            return {
                "status": self.status,
                "coin": self.base,
                "interval": self.interval_label,
                "interval_seconds": self.bar_seconds,
                "strategy": self.strategy.name,
                "feed": self.feed.name,
                "started_at": self.started_at,
                "now": q.ts.isoformat() if q else None,
                "next_decision_at": next_at,
                "quote": {"bid": q.bid, "ask": q.ask, "mid": q.mid, "spread_pct": q.spread_pct} if q else None,
                "wallet": {
                    "start": start,
                    "cash": self.ex.quote_balance,
                    "coin_qty": self.ex.base_balance,
                    "coin_value": coin_value,
                    "total": total,
                    "pnl": total - start,
                    "pnl_pct": total / start - 1,
                    "buy_hold_pct": (q.mid / self.start_price - 1) if q and self.start_price else None,
                    "in_position": self.ex.in_position,
                    "fees": self.ex.total_fees,
                },
                "coins": coins,
                "equity": [[e["timestamp"], e["equity"]] for e in eq],
                "n_fills": len(self.fill_log),
                "fills": [_fill_view(f) for f in self.fill_log[-300:]],
                "log": list(self.log_lines)[-60:],
                "short_term": _short_term(self.strategy),
                "real": bool(self.broker),
                "order_error": self.last_order_error,
                "risk": ("stopped (max loss limit hit)" if self.risk.killed
                         else "paused for today (daily loss limit)" if self.risk.day_halted else "normal"),
            }

    def equity_series(self) -> pd.Series:
        with self.lock:
            if not self.equity_log:
                return pd.Series(dtype=float)
            return pd.Series([e["equity"] for e in self.equity_log],
                             index=pd.DatetimeIndex([pd.Timestamp(e["timestamp"]) for e in self.equity_log]))

    def recent_ticks(self) -> list[tuple]:
        with self.lock:
            return list(self.ticks)

    def fills_between(self, start: pd.Timestamp, end: pd.Timestamp, limit: int = 300) -> list[dict]:
        with self.lock:
            out = [_fill_view(f) for f in self.fill_log if start <= pd.Timestamp(f["timestamp"]) <= end]
        return out[-limit:]

    def status_text(self) -> str:
        return status_text_from_state(self.state_file)


# ----------------------------------------------------------------------- helpers
def _short_term(strategy) -> dict | None:
    if not hasattr(strategy, "short_term_active"):
        return None
    return {"mode": strategy.short_term, "active": strategy.short_term_active,
            "cost": strategy.cost, "max_cost": strategy.max_cost}


def _fill_view(f: dict) -> dict:
    return {"time": f["timestamp"], "side": f["side"], "qty": f["qty"], "price": f["price"],
            "value": f.get("value", f["qty"] * f["price"]), "reason": f["reason"]}


def fmt_price(v: float) -> str:
    if v is None:
        return "-"
    if v >= 1000:
        return f"${v:,.2f}"
    if v >= 1:
        return f"${v:,.4f}"
    return f"${v:.6f}"


def fmt_qty(v: float) -> str:
    return f"{v:,.2f}" if v >= 1000 else f"{v:.8f}".rstrip("0").rstrip(".") or "0"


def status_text_from_state(state_file: str | Path, live_quote: Quote | None = None) -> str:
    p = Path(state_file)
    if not p.exists():
        return "No paper wallet yet. Start one with `python run.py paper` or the web dashboard."
    s = json.loads(p.read_text())
    ex = s["exchange"]
    bid = live_quote.bid if live_quote else s.get("last_bid")
    mid = live_quote.mid if live_quote else s.get("last_mid")
    when = live_quote.ts.isoformat() if live_quote else s.get("last_update")
    base = s["symbol"].split("-")[0]
    start = ex["starting_balance"]
    holdings = ex["base_balance"] * (bid or 0)
    equity = ex["quote_balance"] + holdings
    lines = [
        "=" * 56,
        f"PAPER WALLET  ({s['symbol']}, every {s.get('interval', '?')}, {s['strategy']})",
        "SIMULATED MONEY - no real orders have been placed",
        "-" * 56,
        f"Running since         {(s['started_at'] or '-')[:16].replace('T', ' ')} UTC",
        f"Prices as of          {(when or '-')[:19].replace('T', ' ')} UTC"
        + ("  (live)" if live_quote else "  (last saved)"),
        f"Starting balance      ${start:,.2f}",
        f"Cash                  ${ex['quote_balance']:,.2f}",
        f"{base:<22}{fmt_qty(ex['base_balance'])}  (worth ${holdings:,.2f} at bid)",
        f"Total value           ${equity:,.2f}",
        f"Profit / loss         {'-' if equity < start else '+'}${abs(equity - start):,.2f}  "
        f"({equity / start - 1:+.2%})",
    ]
    if s.get("start_price") and mid:
        lines.append(f"Buy & hold would be   {mid / s['start_price'] - 1:+.2%}  (just holding {base} since start)")
    lines += [
        f"Completed trades      {ex.get('n_trades', 0)}",
        f"Fees paid             ${ex['total_fees']:,.2f}",
        "Risk status           " + ("STOPPED (max drawdown hit)" if s["risk"].get("killed")
                                   else "paused for today" if s["risk"].get("day_halted") else "active"),
        "=" * 56,
    ]
    return "\n".join(lines)
