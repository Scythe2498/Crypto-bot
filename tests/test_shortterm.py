"""Short-term strategies: right times of day, right holding periods, and no peeking ahead."""

import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from tradebot.presets import SHORT_TERM, preset_params
from tradebot.strategies import make_strategy


def hourly(days=60, seed=1, start="2026-01-01"):
    rng = np.random.default_rng(seed)
    idx = pd.date_range(start, periods=days * 24, freq="1h", tz="UTC", name="timestamp")
    close = 100 * np.exp(np.cumsum(rng.normal(0, 0.01, len(idx))))
    return pd.DataFrame({"open": close, "high": close * 1.002, "low": close * 0.998, "close": close, "volume": 1.0}, index=idx)


def run(strategy, df):
    strategy.prepare(df)
    out, cur = [], 0.0
    for i in range(len(df)):
        s = strategy.signal(i)
        if s is not None:
            cur = s
        strategy.in_position = cur > 0
        out.append(cur)
    return np.array(out)


def held_hours(df, pos):
    """UTC hours during which the coin is held (decision at bar i -> held during bar i+1)."""
    nxt = df.index + pd.Timedelta(hours=1)
    return set(nxt[pos > 0].hour)


def test_evening_hours_holds_21_to_23_utc():
    df = hourly()
    pos = run(make_strategy("evening_hours", preset_params("evening_hours", 3600)), df)
    assert held_hours(df, pos) == {21, 22}
    assert pos.sum() == pytest.approx(2 * 60 - 2, abs=2)


def test_open_momentum_only_last_hour_and_only_after_up_open():
    df = hourly(days=40)
    pos = run(make_strategy("open_momentum", preset_params("open_momentum", 3600)), df)
    assert held_hours(df, pos) == {23}
    for i in np.flatnonzero(pos > 0):
        day = (df.index[i] + pd.Timedelta(hours=1)).floor("D")
        first_close = df["close"][df.index == day].iloc[0]          # bar 00:00-01:00
        prev_close = df["close"][df.index == day - pd.Timedelta(hours=1)].iloc[0]
        assert first_close > prev_close


def test_big_days_rides_until_midnight():
    df = hourly(days=50, seed=3)
    day = pd.Timestamp("2026-02-10", tz="UTC")
    bump = df.index >= day + pd.Timedelta(hours=5)
    df.loc[bump, ["open", "high", "low", "close"]] *= 1.25    # +25% that afternoon, kept afterwards
    pos = run(make_strategy("big_days", preset_params("big_days", 3600)), df)
    nxt = df.index + pd.Timedelta(hours=1)
    held = nxt[pos > 0]
    on_day = held[(held >= day) & (held < day + pd.Timedelta(days=1))]
    assert len(on_day) >= 15 and on_day.max() == day + pd.Timedelta(hours=23)   # through the last hour
    assert not any((held >= day + pd.Timedelta(days=1)) & (held < day + pd.Timedelta(days=1, hours=1)))


def test_bounce_buys_sharp_drops_and_holds_two_hours():
    df = hourly(days=20, seed=5)
    i0 = 300
    df.iloc[i0:, :4] *= 0.85                                   # sudden -15%
    pos = run(make_strategy("bounce", preset_params("bounce", 3600)), df)
    assert pos[i0] == 1 and pos[i0 + 1] == 1 and pos[i0 + 2] == 0


def test_team_is_in_when_any_member_is():
    df = hourly(days=50)
    team = run(make_strategy("short_term_team", preset_params("short_term_team", 3600)), df)
    members = [run(make_strategy(n, preset_params(n, 3600)), df)
               for n in ("bounce", "open_momentum", "big_days", "evening_hours")]
    assert np.array_equal(team > 0, np.any(np.array(members) > 0, axis=0))


@pytest.mark.parametrize("name", SHORT_TERM)
def test_no_peeking_ahead(name):
    df = hourly(days=45, seed=7)
    full = run(make_strategy(name, preset_params(name, 3600)), df)
    for cut in (500, 700, 900, 1079):
        part = run(make_strategy(name, preset_params(name, 3600)), df.iloc[:cut + 1])
        assert np.array_equal(part, full[:cut + 1]), (name, cut)


@pytest.mark.parametrize("secs", [1800, 900, 300])
def test_shorter_intervals_keep_the_same_hours(secs):
    rng = np.random.default_rng(2)
    idx = pd.date_range("2026-01-01", periods=10 * 86400 // secs, freq=f"{secs}s", tz="UTC")
    c = 100 * np.exp(np.cumsum(rng.normal(0, 0.003, len(idx))))
    df = pd.DataFrame({"open": c, "high": c, "low": c, "close": c, "volume": 1.0}, index=idx)
    pos = run(make_strategy("evening_hours", preset_params("evening_hours", secs)), df)
    nxt = df.index + pd.Timedelta(seconds=secs)
    assert set(nxt[pos > 0].hour) == {21, 22}
    pos = run(make_strategy("open_momentum", preset_params("open_momentum", secs)), df)
    held = nxt[pos > 0]
    assert all(h.hour == 23 and h.minute >= 30 for h in held)   # last half-hour only


def test_crash_bounce_buys_crashes_sells_at_target_or_after_three_days():
    from tradebot.config import Config
    from tradebot.engine import Backtester
    df = hourly(days=30, seed=11)
    df[["open", "high", "low", "close"]] = 100.0
    df.iloc[200:, :4] = 80.0                    # -20% crash at hour 200, then flat: sold after 72 h
    df.iloc[400:, :4] = 64.0                    # another -20% at hour 400 ...
    df.iloc[420:, :4] = 75.0                    # ... bounces +17%: sold at the +10% target
    cfg = Config(); cfg.costs.fee_rate = 0.0; cfg.costs.slippage_bps = 0
    for k in ("stop_loss_pct", "take_profit_pct", "daily_loss_limit_pct", "max_drawdown_pct"):
        setattr(cfg.risk, k, 0)
    res = Backtester(cfg).run(make_strategy("crash_bounce", preset_params("crash_bounce", 3600)), df, timeframe="1h")
    t1, t2 = res.trades[0], res.trades[1]
    assert t1.entry_time == df.index[201] and t1.exit_reason == "signal"
    assert (t1.exit_time - t1.entry_time) == pd.Timedelta(hours=72)
    assert t2.entry_time == df.index[401] and t2.exit_reason == "take_profit"
    assert t2.exit_price == pytest.approx(75.0)   # jumped past the 70.40 target: filled at the open


@pytest.mark.parametrize("name", ["crash_bounce", "trend_crash", "bounce"])
def test_holding_clock_survives_a_sliding_history_window(name):
    """A live bot re-prepares on a window that drops its oldest candle each hour; the result
    must match one run over the whole history (starting from a moment both are out of the coin)."""
    df = hourly(days=200, seed=4)
    df.iloc[4000:, :4] *= 0.80                       # a crash
    strat = lambda: make_strategy(name, preset_params(name, 3600))  # noqa: E731
    full = strat()
    if name == "trend_crash":
        full.set_market(df)
    ref = run(full, df)
    window = 2000
    s0 = next(i for i in range(window + 10, len(df)) if ref[i - 1] == 0 and ref[i - 2] == 0)
    live = strat()
    if name == "trend_crash":
        live.set_market(df)
    cur, out = 0.0, []
    end = min(len(df), max(s0 + 1500, 4200))
    for i in range(s0, end):
        part = df.iloc[i - window:i + 1]
        live.prepare(part)
        live.in_position = cur > 0
        sig = live.signal(len(part) - 1)
        if sig is not None:
            cur = sig
        out.append(cur)
    assert np.allclose(np.array(out), ref[s0:end], rtol=1e-9, atol=1e-12)   # same decisions; only rounding differs
    assert ref[s0:end].max() > 0                      # it actually traded in that stretch
