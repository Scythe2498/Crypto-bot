"""Strategy optimizer: find settings that hold up on data they weren't tuned on.

How it avoids fooling itself:
  * TUNE on one period, then CHECK on a later period the tuning never saw.
    Only the check period's results count.
  * Pick ONE setting per strategy and interval that works across all coins,
    instead of a separate lucky setting per coin.
  * Charge realistic costs on every trade (default: Robinhood's ~1.9% round trip).
"""

from __future__ import annotations

import itertools
import os
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass, field

import numpy as np
import pandas as pd

from .config import Config, RiskConfig
from .engine import Backtester
from .strategies import make_strategy

INTERVAL_HOURS = {"1h": 1, "4h": 4, "12h": 12, "1d": 24}

GRIDS: dict[str, dict[str, list]] = {
    "ma_crossover": {"fast": [5, 10, 20, 30, 50], "slow": [50, 100, 150, 200, 300], "use_ema": [False, True]},
    "rsi_reversion": {"period": [7, 14, 28], "oversold": [20, 25, 30], "overbought": [60, 70, 80],
                      "trend_filter": [0, 100, 200]},
    "breakout": {"entry": [20, 48, 100, 200], "exit": [10, 24, 50, 100]},
    "trend_filter": {"ma": [20, 50, 100, 150, 200, 300], "band": [0.0, 0.02, 0.05, 0.1], "use_ema": [True, False]},
    "swing": {"drop": [0.03, 0.05, 0.08, 0.12, 0.18, 0.25], "target": [0.03, 0.05, 0.08, 0.12, 0.2, 0.3],
              "lookback": [24, 72, 168], "trend": [0, 200]},
}
STOP_LOSSES = [0.0, 0.05, 0.10, 0.20]


def valid(strategy: str, p: dict) -> bool:
    if strategy == "ma_crossover":
        return p["fast"] < p["slow"]
    if strategy == "breakout":
        return p["exit"] <= p["entry"]
    if strategy == "rsi_reversion":
        return p["oversold"] < p["overbought"]
    return True


def grid(strategy: str) -> list[dict]:
    g = GRIDS[strategy]
    combos = [dict(zip(g, vals)) for vals in itertools.product(*g.values())]
    return [c for c in combos if valid(strategy, c)]


def resample(df: pd.DataFrame, interval: str) -> pd.DataFrame:
    h = INTERVAL_HOURS[interval]
    if h == 1:
        return df
    return df.resample(f"{h}h", origin="epoch", label="left", closed="left").agg(
        {"open": "first", "high": "max", "low": "min", "close": "last", "volume": "sum"}).dropna()


@dataclass
class Job:
    coin: str
    interval: str
    strategy: str
    params: dict
    period: str            # "tune" or "check"
    stop_loss: float = 0.0
    fee: float = 0.0095    # per side; 0.0095 x 2 = 1.9% per round trip


_DATA: dict = {}


def _init(data):
    global _DATA
    _DATA = data


def evaluate(job: Job, data: dict | None = None) -> dict:
    """Backtest one setting on one coin/interval/period and measure only the evaluation window."""
    data = data or _DATA
    df, start_idx = data[(job.coin, job.interval, job.period)]
    strat = make_strategy(job.strategy, job.params)
    warm = strat.warmup + 1
    first = max(0, start_idx - warm)
    sub = df.iloc[first:]
    cfg = Config()
    cfg.costs.fee_rate = job.fee
    cfg.costs.slippage_bps = 0
    cfg.risk = RiskConfig(max_position_pct=0.95, stop_loss_pct=job.stop_loss, take_profit_pct=0,
                          daily_loss_limit_pct=0, max_drawdown_pct=0, cooldown_bars=1)
    res = Backtester(cfg).run(strat, sub, timeframe=job.interval)
    k = start_idx - first
    eq = res.equity.iloc[k:]
    close = sub["close"].iloc[k:]
    years = (eq.index[-1] - eq.index[0]) / pd.Timedelta(days=365.25)
    # the account is all cash until the first fill at bar k, so measure from the starting balance
    # (this way the first purchase's cost counts too)
    total = eq.iloc[-1] / res.starting_balance - 1
    hold = close.iloc[-1] / sub["open"].iloc[k] - 1
    rets = pd.concat([pd.Series([res.starting_balance]), eq.reset_index(drop=True)]).pct_change().dropna()
    ppy = 8760 / INTERVAL_HOURS[job.interval]
    sharpe = float(rets.mean() / rets.std() * np.sqrt(ppy)) if rets.std() > 0 else 0.0
    dd = float(-(eq / eq.cummax() - 1).min())
    t0 = eq.index[0]
    n_trades = sum(1 for t in res.trades if t.entry_time >= t0)
    return {
        "coin": job.coin, "interval": job.interval, "strategy": job.strategy, "period": job.period,
        "params": job.params, "stop_loss": job.stop_loss, "fee": job.fee,
        "total_return": float(total), "hold_return": float(hold),
        "cagr": float((1 + total) ** (1 / years) - 1) if total > -1 else -1.0,
        "sharpe": sharpe, "max_drawdown": dd,
        "beat_hold": bool(total > hold),
        "coin_gain": float((1 + total) / (1 + hold) - 1),
        "trades": n_trades, "trades_per_year": n_trades / years if years else 0.0,
        "time_in_market": float((res.exposure.iloc[k:] > 0.01).mean()),
    }


def _eval_job(job):
    return evaluate(job)


def prepare_data(hourly: dict[str, pd.DataFrame], intervals: list[str],
                 tune_start: str, split: str, end: str | None = None) -> dict:
    """data[(coin, interval, period)] = (frame incl. earlier bars for warm-up, index where the period starts)."""
    out = {}
    for coin, df in hourly.items():
        if end:
            df = df[df.index < pd.Timestamp(end, tz="UTC")]
        for iv in intervals:
            r = resample(df, iv)
            ts, sp = pd.Timestamp(tune_start, tz="UTC"), pd.Timestamp(split, tz="UTC")
            tune = r[r.index < sp]
            out[(coin, iv, "tune")] = (tune, int((tune.index < ts).sum()))
            out[(coin, iv, "check")] = (r, int((r.index < sp).sum()))
    return out


@dataclass
class Report:
    tune: pd.DataFrame
    best: pd.DataFrame
    check: pd.DataFrame
    baseline: pd.DataFrame
    defaults: pd.DataFrame = field(default_factory=pd.DataFrame)


def run_all(data: dict, coins: list[str], intervals: list[str], strategies: list[str],
            fee: float = 0.0095, workers: int = 0, progress=print,
            default_params: dict | None = None) -> Report:
    workers = workers or os.cpu_count() or 1
    pool = ProcessPoolExecutor(max_workers=workers, initializer=_init, initargs=(data,))

    def run(jobs):
        return list(pool.map(_eval_job, jobs, chunksize=max(1, len(jobs) // (workers * 8))))

    # 1) tune strategy settings (no stop-loss)
    jobs = [Job(c, iv, s, p, "tune", 0.0, fee)
            for s in strategies for iv in intervals for p in grid(s) for c in coins]
    progress(f"Stage 1: {len(jobs):,} backtests on the tuning period...")
    tune = pd.DataFrame(run(jobs))
    tune["pkey"] = tune["params"].map(lambda d: tuple(sorted(d.items())))
    agg = tune.groupby(["strategy", "interval", "pkey"]).agg(
        score=("sharpe", "mean"), worst=("sharpe", "min"), ret=("total_return", "mean"),
        trades=("trades_per_year", "mean")).reset_index()
    # a setting must actually trade, and be decent on every coin, not just great on one
    agg["robust"] = agg["score"] * 0.7 + agg["worst"] * 0.3
    agg = agg[agg["trades"] >= 0.5]
    best = agg.sort_values("robust", ascending=False).groupby(["strategy", "interval"]).head(1)

    # 2) choose a stop-loss for each winner, still on the tuning period
    jobs = [Job(c, r.interval, r.strategy, dict(r.pkey), "tune", sl, fee)
            for r in best.itertuples() for sl in STOP_LOSSES for c in coins]
    progress(f"Stage 2: {len(jobs):,} backtests choosing stop-losses...")
    st = pd.DataFrame(run(jobs))
    st["pkey"] = st["params"].map(lambda d: tuple(sorted(d.items())))
    sagg = st.groupby(["strategy", "interval", "pkey", "stop_loss"]).agg(
        score=("sharpe", "mean"), worst=("sharpe", "min")).reset_index()
    sagg["robust"] = sagg["score"] * 0.7 + sagg["worst"] * 0.3
    pick = sagg.sort_values("robust", ascending=False).groupby(["strategy", "interval"]).head(1)

    # 3) the honest test: the later period, never used for choosing anything
    jobs = [Job(c, r.interval, r.strategy, dict(r.pkey), "check", r.stop_loss, fee)
            for r in pick.itertuples() for c in coins]
    jobs += [Job(c, iv, "buy_and_hold", {}, "check", 0.0, fee) for iv in intervals[:1] for c in coins]
    if default_params:
        jobs += [Job(c, iv, s, default_params.get(s, {}), "check", 0.05, fee)
                 for s in strategies if s in default_params for iv in intervals for c in coins]
    progress(f"Stage 3: {len(jobs):,} backtests on the unseen check period...")
    res = pd.DataFrame(run(jobs))
    pool.shutdown()
    n_best = len(pick) * len(coins)
    check = res.iloc[:n_best]
    baseline = res.iloc[n_best:n_best + len(coins)]
    defaults = res.iloc[n_best + len(coins):]
    best_out = pick.rename(columns={"robust": "tune_score"})
    return Report(tune=tune, best=best_out, check=check, baseline=baseline, defaults=defaults)


def summarize(df: pd.DataFrame) -> pd.DataFrame:
    """One row per strategy/interval, averaged over coins."""
    g = df.groupby(["strategy", "interval"])
    out = g.agg(avg_return=("total_return", "mean"), avg_hold=("hold_return", "mean"),
                beat_hold=("beat_hold", "sum"), coins=("coin", "count"),
                avg_coin_gain=("coin_gain", "mean"), worst_drawdown=("max_drawdown", "max"),
                trades_per_year=("trades_per_year", "mean"), sharpe=("sharpe", "mean"),
                in_market=("time_in_market", "mean")).reset_index()
    first = g.first().reset_index()[["strategy", "interval", "params", "stop_loss"]]
    return out.merge(first, on=["strategy", "interval"]).sort_values("sharpe", ascending=False)
