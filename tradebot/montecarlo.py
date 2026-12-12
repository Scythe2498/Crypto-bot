"""Monte Carlo testing: run strategies across many different simulated markets.

One backtest shows how a strategy did on ONE price history, which may have
been lucky or unlucky. Running it on hundreds of plausible histories shows
the range of outcomes to expect, how often it loses money, and how often it
actually beats simply buying and holding.
"""

from __future__ import annotations

import os
from concurrent.futures import ProcessPoolExecutor

import numpy as np
import pandas as pd

from .config import Config
from .data import bootstrap_from, generate_synthetic
from .engine import Backtester
from .metrics import compute_metrics
from .strategies import make_strategy


def _one_path(args) -> list[dict]:
    cfg, seed, source_df = args
    d = cfg.data
    if source_df is None:
        df = generate_synthetic(bars=d.bars, timeframe=d.timeframe,
                                start_price=d.start_price, seed=seed)
    else:
        df = bootstrap_from(source_df, seed=seed, block_bars=cfg.montecarlo.block_bars)

    bt = Backtester(cfg)
    rows = []
    for name in cfg.montecarlo.strategies:
        strat = make_strategy(name, cfg.params_for(name))
        res = bt.run(strat, df, timeframe=d.timeframe)
        m = compute_metrics(res)
        rows.append({"run": seed, "strategy": name, **m})
    return rows


def run_montecarlo(cfg: Config, source_df: pd.DataFrame | None = None,
                   base_seed: int = 1000, progress=None) -> pd.DataFrame:
    runs = cfg.montecarlo.runs
    jobs = [(cfg, base_seed + k, source_df) for k in range(runs)]
    workers = cfg.montecarlo.workers or os.cpu_count() or 1
    rows: list[dict] = []
    if workers == 1:
        for k, job in enumerate(jobs):
            rows.extend(_one_path(job))
            if progress:
                progress(k + 1, runs)
    else:
        with ProcessPoolExecutor(max_workers=workers) as pool:
            for k, r in enumerate(pool.map(_one_path, jobs, chunksize=max(1, runs // (workers * 4)))):
                rows.extend(r)
                if progress:
                    progress(k + 1, runs)
    return pd.DataFrame(rows)


def summarize(runs: pd.DataFrame) -> pd.DataFrame:
    """One row per strategy describing the distribution of outcomes."""
    bh = runs[runs.strategy == "buy_and_hold"].set_index("run")["total_return"] \
        if (runs.strategy == "buy_and_hold").any() else None
    out = {}
    for name, g in runs.groupby("strategy", sort=False):
        r = g["total_return"]
        row = {
            "Median return": r.median(),
            "Average return": r.mean(),
            "Bad case (5th pct)": r.quantile(0.05),
            "Good case (95th pct)": r.quantile(0.95),
            "Chance of losing money": (r < 0).mean(),
            "Chance of losing >20%": (r < -0.20).mean(),
            "Median max drawdown": g["max_drawdown"].median(),
            "Worst max drawdown": g["max_drawdown"].max(),
            "Median Sharpe": g["sharpe"].median(),
            "Median trades": g["n_trades"].median(),
            "Median win rate": g["win_rate"].median(),
            "Median fees (% of start)": g["fees_pct_of_start"].median(),
        }
        if bh is not None and name != "buy_and_hold":
            beat = g.set_index("run")["total_return"] > bh.reindex(g["run"]).to_numpy()
            row["Beat buy & hold in"] = beat.mean()
        out[name] = row
    return pd.DataFrame(out)


_PCT_ROWS = {"Median return", "Average return", "Bad case (5th pct)", "Good case (95th pct)",
             "Chance of losing money", "Chance of losing >20%", "Median max drawdown",
             "Worst max drawdown", "Median win rate", "Median fees (% of start)", "Beat buy & hold in"}


def format_summary(summary: pd.DataFrame) -> pd.DataFrame:
    def f(row_name, v):
        if pd.isna(v):
            return "-"
        if row_name in _PCT_ROWS:
            return f"{v * 100:.1f}%"
        if row_name == "Median trades":
            return f"{v:.0f}"
        return f"{v:.2f}"
    return pd.DataFrame({c: [f(i, summary.at[i, c]) for i in summary.index]
                         for c in summary.columns}, index=summary.index)
