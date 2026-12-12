"""Checks that the simulated money adds up and the backtest can't cheat."""

import math
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from tradebot.config import Config, RiskConfig
from tradebot.data import bootstrap_from, generate_synthetic, load_csv, save_csv
from tradebot.engine import Backtester
from tradebot.exchange import InsufficientFunds, SimulatedExchange
from tradebot.metrics import compute_metrics
from tradebot.strategies import Strategy, make_strategy

T = pd.Timestamp("2025-01-01", tz="UTC")


# ------------------------------------------------------------------- exchange
def test_buy_then_sell_accounting():
    ex = SimulatedExchange(1000, fee_rate=0.001, slippage_bps=10)
    ex.buy_with_quote(1000, 100.0, T, "test")
    assert ex.quote_balance == pytest.approx(0, abs=1e-9)
    buy_px = 100 * 1.001
    assert ex.base_balance == pytest.approx(1000 / (buy_px * 1.001))
    ex.sell_all(110.0, T, "test")
    sell_px = 110 * 0.999
    expected = ex.fills[0].qty * sell_px * (1 - 0.001)
    assert ex.quote_balance == pytest.approx(expected)
    assert ex.base_balance == 0
    t = ex.trades[0]
    assert t.pnl == pytest.approx(ex.quote_balance - 1000)
    assert ex.total_fees == pytest.approx(sum(f.fee for f in ex.fills))


def test_cannot_overspend_or_oversell():
    ex = SimulatedExchange(100, fee_rate=0.001, slippage_bps=0)
    with pytest.raises(InsufficientFunds):
        ex.market_buy(1.0, 100.0, T, "test")  # costs 100.1 with fees
    with pytest.raises(InsufficientFunds):
        ex.market_sell(0.1, 100.0, T, "test")


def test_min_order_value():
    ex = SimulatedExchange(1000, min_order_value=10)
    assert ex.buy_with_quote(5, 100.0, T, "test") is None
    assert not ex.fills


def test_round_trip_recorded_for_partial_sells():
    ex = SimulatedExchange(1000, fee_rate=0, slippage_bps=0)
    ex.market_buy(5, 100.0, T, "a")
    ex.market_sell(2, 120.0, T, "b")
    assert not ex.trades
    ex.market_sell(3, 90.0, T, "c")
    t = ex.trades[0]
    assert t.pnl == pytest.approx(2 * 20 + 3 * -10)
    assert t.exit_reason == "c"


# ---------------------------------------------------------------------- data
def test_synthetic_is_valid_and_reproducible():
    a = generate_synthetic(bars=2000, seed=1)
    b = generate_synthetic(bars=2000, seed=1)
    pd.testing.assert_frame_equal(a, b)
    assert (a.high >= a[["open", "close"]].max(axis=1) - 1e-9).all()
    assert (a.low <= a[["open", "close"]].min(axis=1) + 1e-9).all()
    assert (a.close > 0).all()
    assert not generate_synthetic(bars=2000, seed=2).close.equals(a.close)


def test_bootstrap_shape(tmp_path):
    src = generate_synthetic(bars=1000, seed=3)
    save_csv(src, tmp_path / "x.csv")
    loaded = load_csv(tmp_path / "x.csv")
    assert len(loaded) == 1000
    boot = bootstrap_from(loaded, seed=5, block_bars=24)
    assert len(boot) == 999
    assert (boot.high >= boot[["open", "close"]].max(axis=1) - 1e-6).all()
    assert (boot.low <= boot[["open", "close"]].min(axis=1) + 1e-6).all()


# -------------------------------------------------------------------- engine
def _cfg(**risk):
    cfg = Config()
    cfg.risk = RiskConfig(**{"stop_loss_pct": 0, "daily_loss_limit_pct": 0,
                             "max_drawdown_pct": 0, **risk})
    return cfg


def test_equity_matches_balances_every_bar():
    df = generate_synthetic(bars=3000, seed=4)
    res = Backtester(Config()).run(make_strategy("ma_crossover"), df)
    recomputed = res.quote_balance + res.base_balance * df["close"]
    np.testing.assert_allclose(res.equity, recomputed, rtol=1e-12)
    assert (res.quote_balance >= -1e-9).all() and (res.base_balance >= 0).all()


def test_trade_pnl_sums_to_account_change():
    checked = 0
    for seed in range(5, 40):
        df = generate_synthetic(bars=3000, seed=seed)
        res = Backtester(Config()).run(make_strategy("breakout"), df)
        if res.base_balance.iloc[-1] > 0:  # still holding at the end: pnl not realized yet
            continue
        assert sum(t.pnl for t in res.trades) == pytest.approx(
            res.equity.iloc[-1] - res.starting_balance)
        checked += 1
    assert checked >= 5


def test_orders_fill_at_next_open_not_current_close():
    df = generate_synthetic(bars=500, seed=6)
    res = Backtester(_cfg()).run(make_strategy("ma_crossover"), df)
    for f in res.fills:
        i = df.index.get_loc(f.timestamp)
        assert f.ref_price == pytest.approx(df["open"].iloc[i])


def test_stop_loss_fills_at_stop_or_worse_gap():
    idx = pd.date_range("2025-01-01", periods=6, freq="1h", tz="UTC")
    df = pd.DataFrame({
        "open":  [100, 100, 100, 100, 90, 90],
        "high":  [100, 100, 101, 101, 91, 91],
        "low":   [100, 100, 99,  99,  85, 85],
        "close": [100, 100, 100, 100, 88, 88],
        "volume": 1.0,
    }, index=idx)
    cfg = _cfg(stop_loss_pct=0.05)
    cfg.costs.slippage_bps = 0
    res = Backtester(cfg).run(make_strategy("buy_and_hold"), df)  # benchmark ignores stops
    assert not any(f.reason == "stop_loss" for f in res.fills)

    class AlwaysIn(Strategy):
        name = "always_in"
        def prepare(self, df): pass
        def signal(self, i): return 1.0

    res = Backtester(cfg).run(AlwaysIn(), df)
    stop = [f for f in res.fills if f.reason == "stop_loss"][0]
    # entry ~100, stop 95, but bar 4 gapped open at 90 -> fills at 90, not 95
    assert stop.ref_price == pytest.approx(90)


def test_max_drawdown_kill_switch_stops_trading():
    idx = pd.date_range("2025-01-01", periods=200, freq="1h", tz="UTC")
    price = np.concatenate([np.full(50, 100.0), np.linspace(100, 50, 50), np.linspace(50, 150, 100)])
    df = pd.DataFrame({"open": price, "high": price, "low": price, "close": price, "volume": 1.0}, index=idx)

    class AlwaysIn(Strategy):
        name = "always_in"
        def prepare(self, df): pass
        def signal(self, i): return 1.0

    res = Backtester(_cfg(max_drawdown_pct=0.2)).run(AlwaysIn(), df)
    assert any(e["event"] == "max_drawdown" for e in res.risk_events)
    killed_at = [e["timestamp"] for e in res.risk_events if e["event"] == "max_drawdown"][0]
    assert not [f for f in res.fills if f.timestamp > killed_at and f.side.value == "buy"]
    assert res.exposure.iloc[-1] == 0


def test_metrics_sane():
    df = generate_synthetic(bars=3000, seed=8)
    res = Backtester(Config()).run(make_strategy("rsi_reversion"), df)
    m = compute_metrics(res)
    assert 0 <= m["max_drawdown"] <= 1
    assert 0 <= m["win_rate"] <= 1
    assert m["final_equity"] == pytest.approx(res.equity.iloc[-1])
    assert math.isfinite(m["sharpe"])
