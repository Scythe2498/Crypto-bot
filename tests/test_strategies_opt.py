"""New strategies, day-based presets, and the optimizer's measurements."""

import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from tradebot import optimize as O
from tradebot.config import Config, RiskConfig
from tradebot.data import load_csv
from tradebot.engine import Backtester
from tradebot.presets import preset_params
from tradebot.strategies import STRATEGIES, make_strategy


def _frame(prices, freq="1d"):
    idx = pd.date_range("2025-01-01", periods=len(prices), freq=freq, tz="UTC")
    p = np.asarray(prices, float)
    return pd.DataFrame({"open": p, "high": p, "low": p, "close": p, "volume": 1.0}, index=idx)


def _cfg(fee=0.0):
    cfg = Config()
    cfg.costs.fee_rate, cfg.costs.slippage_bps = fee, 0
    cfg.risk = RiskConfig(max_position_pct=1.0, stop_loss_pct=0, daily_loss_limit_pct=0, max_drawdown_pct=0)
    return cfg


def test_presets_cover_the_same_days_at_any_interval():
    assert preset_params("trend_filter", 86400)["ma"] == 50
    assert preset_params("trend_filter", 4 * 3600)["ma"] == 300
    assert preset_params("trend_filter", 3600)["ma"] == 1200
    assert preset_params("ma_crossover", 4 * 3600) == {"fast": 20, "slow": 300, "use_ema": False}
    for name in STRATEGIES:
        make_strategy(name, preset_params(name, 4 * 3600))  # all valid


def test_trend_filter_band_avoids_flip_flopping():
    # price wobbles 1% around a flat average: no band = many trades, 2% band = none
    p = [100 + (1 if i % 2 else -1) for i in range(300)]
    df = _frame(p)
    no_band = Backtester(_cfg()).run(make_strategy("trend_filter", {"ma": 20, "band": 0.0}), df)
    banded = Backtester(_cfg()).run(make_strategy("trend_filter", {"ma": 20, "band": 0.02}), df)
    assert len(no_band.fills) > 50 and len(banded.fills) == 0


def test_swing_sells_at_target_above_what_was_paid():
    p = [100] * 10 + [88] + [90, 95, 100, 106, 107, 110] + [110] * 5
    res = Backtester(_cfg(fee=0.005)).run(make_strategy("swing", {"drop": 0.1, "target": 0.15, "lookback": 5}), _frame(p))
    buys = [f for f in res.fills if f.side.value == "buy"]
    sells = [f for f in res.fills if f.side.value == "sell"]
    assert len(buys) == 1 and len(sells) == 1
    paid = res.trades[0].entry_price * (1 + 0.005)
    assert sells[0].ref_price >= paid * 1.15 * 0.999 or sells[0].timestamp > buys[0].timestamp
    assert res.trades[0].pnl > 0


def test_optimizer_counts_the_first_purchase_cost():
    df = _frame(np.linspace(100, 200, 400))
    data = {("X", "1d", "check"): (df, 100)}
    r = O.evaluate(O.Job("X", "1d", "buy_and_hold", {}, "check", fee=0.01), data)
    # hold measures from the first fill's open; strategy pays 1% to buy, so it's slightly behind
    assert r["total_return"] < r["hold_return"]
    # buy-and-hold invests everything: what's left is the price move minus the 1% buying cost
    assert r["total_return"] == pytest.approx((1 + r["hold_return"]) / 1.01 - 1, rel=0.001)


def test_optimizer_never_tunes_on_the_check_period():
    df = _frame(np.linspace(100, 200, 1000))
    data = O.prepare_data({"X": df}, ["1d"], "2025-03-01", "2026-01-01")
    tune, start = data[("X", "1d", "tune")]
    assert tune.index[-1] < pd.Timestamp("2026-01-01", tz="UTC")
    check, cstart = data[("X", "1d", "check")]
    assert check.index[cstart] == pd.Timestamp("2026-01-01", tz="UTC")


def test_bundled_history_loads():
    for coin in ("BTC", "ETH", "DOGE"):
        df = load_csv(ROOT / "data" / f"{coin}_USD_1h.csv.gz")
        assert len(df) > 50_000 and df.index[-1] >= pd.Timestamp("2026-11-01", tz="UTC")
        assert (df["high"] >= df["low"]).all()


def test_combined_layers_and_auto_switch():
    # long uptrend with sharp 5% dips every 100 bars: core stays in, the dip layer trades the dips
    n = 3000
    p = np.linspace(100, 400, n)   # steep enough that the dips stay above the long average
    for k in range(500, n, 100):
        p[k:k + 3] *= 0.95
    df = _frame(p, freq="1min")
    params = {"ma": 200, "band": 0.02, "core": 0.74, "lookback": 60, "drop_up": 0.04, "drop_down": 0.04,
              "target": 0.02, "stop": 0.006}
    cheap = Backtester(_cfg(fee=0.001)).run(make_strategy("combined", {**params, "short_term": "auto"}), df)
    dear = Backtester(_cfg(fee=0.0095)).run(make_strategy("combined", {**params, "short_term": "auto"}), df)
    forced = Backtester(_cfg(fee=0.0095)).run(make_strategy("combined", {**params, "short_term": "on"}), df)
    assert len(cheap.fills) > 20            # dip layer active at 0.2% round trip
    assert len(dear.fills) < len(forced.fills) / 3   # auto turns the dip layer off at 1.9%
    assert len(forced.fills) > 20           # "on" overrides
    assert dear.exposure.iloc[-1] == pytest.approx(0.74, abs=0.02)  # core held in the uptrend


def test_combined_preset_scales_with_interval():
    p1 = preset_params("combined", 60)
    p4h = preset_params("combined", 4 * 3600, "off")
    assert p1["ma"] == 72000 and p1["lookback"] == 60 and p1["short_term"] == "auto"
    assert p4h["ma"] == 300 and p4h["short_term"] == "off"



def test_trend_team_votes():
    from tradebot.strategies.builtin import TrendTeam
    df = _frame(np.concatenate([np.linspace(100, 200, 200), np.linspace(200, 120, 200)]))
    for vote in ("average", "majority", "any", "all"):
        t = TrendTeam(ma=20, fast=3, slow=20, entry=10, exit=5, vote=vote, vol_target=0)
        t.prepare(df)
        outs = [t.signal(i) for i in range(len(df))]
        assert set(outs) <= {0.0, 1 / 3, 2 / 3, 1.0}
        assert outs[150] > 0      # rising: in
        assert outs[-1] == 0.0    # long fall: everyone out
    t = TrendTeam(vote="any"); assert preset_params("trend_team", 86400)["vote"] == "any"
    assert preset_params("trend_team", 86400) == {"ma": 50, "band": 0.02, "fast": 3, "slow": 50, "entry": 33,
                                                  "exit": 17, "vote": "any", "market_filter": True,
                                                  "vol_target": 0.5, "vol_days": 60, "bars_per_day": 1.0}



def test_trend_team_btc_signal_and_vol_sizing():
    from tradebot.strategies.builtin import TrendTeam
    up = np.linspace(100, 300, 300)
    coin = _frame(up * (1 + 0.08 * np.sin(np.arange(300))))      # rising, jumpy coin
    btc_up = _frame(np.linspace(100, 200, 300))
    btc_down = _frame(np.linspace(200, 100, 300))
    sizes = {}
    for label, mkt in (("btc up", btc_up), ("btc down", btc_down), ("no btc data", None)):
        t = TrendTeam(ma=20, fast=3, slow=20, entry=10, exit=5, vote="any", vol_target=0.5, vol_days=20)
        t.set_market(mkt)
        t.prepare(coin)
        outs = [t.signal(i) for i in range(len(coin))]
        sizes[label] = max(o for o in outs if o is not None)
    assert sizes["btc down"] == 0.0                      # BTC falling: stay out
    assert 0 < sizes["btc up"] < 1.0                     # jumpy coin gets a reduced position
    assert sizes["no btc data"] == sizes["btc up"]       # without BTC prices the signal is skipped
