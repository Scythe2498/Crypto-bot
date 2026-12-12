"""Turns results into readable summaries, CSV files and charts."""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pandas as pd

from .metrics import METRIC_LABELS, fmt


# ------------------------------------------------------------------- terminal
def summary_text(res, title: str | None = None) -> str:
    m = res.metrics
    lines = [title or f"Backtest: {res.strategy}"]
    d = res.data
    lines.append(f"Period: {d.index[0]:%Y-%m-%d} to {d.index[-1]:%Y-%m-%d}  "
                 f"({len(d):,} bars, {res.timeframe})")
    lines.append(f"Starting balance: {res.starting_balance:,.2f}")
    lines.append("-" * 52)
    width = max(len(v[0]) for v in METRIC_LABELS.values())
    for key, (label, kind) in METRIC_LABELS.items():
        lines.append(f"{label:<{width}}  {fmt(m.get(key), kind):>14}")
    if res.risk_events:
        lines.append("-" * 52)
        lines.append(f"Risk events ({len(res.risk_events)}), first few:")
        for e in res.risk_events[:5]:
            lines.append(f"  {e['timestamp']:%Y-%m-%d %H:%M}  {e['event']}: {e['detail']}")
    return "\n".join(lines)


def comparison_table(results: list) -> pd.DataFrame:
    rows = {}
    for res in results:
        rows[res.strategy] = {label: fmt(res.metrics.get(k), kind)
                              for k, (label, kind) in METRIC_LABELS.items()}
    return pd.DataFrame(rows)


# ---------------------------------------------------------------------- files
def save_backtest(res, out_dir: str | Path) -> Path:
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    pd.DataFrame({
        "close": res.data["close"],
        "equity": res.equity,
        "quote_balance": res.quote_balance,
        "base_balance": res.base_balance,
        "exposure": res.exposure,
    }).to_csv(out / "equity.csv")
    res.fills_frame().to_csv(out / "fills.csv", index=False)
    res.trades_frame().to_csv(out / "trades.csv", index=False)
    pd.DataFrame(res.risk_events).to_csv(out / "risk_events.csv", index=False)
    (out / "summary.json").write_text(json.dumps(
        {"strategy": res.strategy, **_jsonable(res.metrics)}, indent=2))
    (out / "summary.txt").write_text(summary_text(res) + "\n")
    plot_backtest(res, out / "chart.png")
    return out


def _jsonable(d: dict) -> dict:
    return {k: (None if isinstance(v, float) and not np.isfinite(v) else v) for k, v in d.items()}


# --------------------------------------------------------------------- charts
def _plt():
    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
        return plt
    except ImportError:
        return None


def plot_backtest(res, path: str | Path) -> None:
    plt = _plt()
    if plt is None:
        return
    d = res.data
    fb = res.first_trade_bar
    bh = res.starting_balance * d["close"] / d["close"].iloc[fb]
    bh.iloc[:fb] = res.starting_balance

    fig, axes = plt.subplots(3, 1, figsize=(12, 9), sharex=True,
                             gridspec_kw={"height_ratios": [3, 1, 2]})
    ax = axes[0]
    ax.plot(res.equity.index, res.equity, label=res.strategy, color="#2a6fdb", lw=1.4)
    ax.plot(bh.index, bh, label="Buy & hold", color="#999999", lw=1.0)
    ax.axhline(res.starting_balance, color="#cccccc", lw=0.8, ls="--")
    ax.set_ylabel("Account value")
    ax.set_title(f"{res.strategy}: account value vs buy & hold")
    ax.legend(loc="upper left", frameon=False)

    dd = res.equity / res.equity.cummax() - 1
    axes[1].fill_between(dd.index, dd * 100, 0, color="#d1495b", alpha=0.6)
    axes[1].set_ylabel("Drawdown %")

    ax = axes[2]
    ax.plot(d.index, d["close"], color="#444444", lw=0.8)
    fills = res.fills_frame()
    if not fills.empty:
        buys = fills[fills.side == "buy"]
        sells = fills[fills.side == "sell"]
        ax.scatter(buys.timestamp, buys.price, marker="^", color="#2a9d8f", s=18, label="buy", zorder=3)
        ax.scatter(sells.timestamp, sells.price, marker="v", color="#d1495b", s=18, label="sell", zorder=3)
        ax.legend(loc="upper left", frameon=False)
    ax.set_ylabel("Price")
    for a in axes:
        a.spines[["top", "right"]].set_visible(False)
    fig.tight_layout()
    fig.savefig(path, dpi=110)
    plt.close(fig)


def plot_comparison(results: list, path: str | Path) -> None:
    plt = _plt()
    if plt is None:
        return
    fig, ax = plt.subplots(figsize=(12, 5))
    for res in results:
        ax.plot(res.equity.index, res.equity, label=res.strategy, lw=1.2)
    ax.axhline(results[0].starting_balance, color="#cccccc", lw=0.8, ls="--")
    ax.set_title("Account value by strategy")
    ax.legend(frameon=False)
    ax.spines[["top", "right"]].set_visible(False)
    fig.tight_layout()
    fig.savefig(path, dpi=110)
    plt.close(fig)


def plot_montecarlo(runs: pd.DataFrame, path: str | Path) -> None:
    plt = _plt()
    if plt is None:
        return
    strategies = list(runs["strategy"].unique())
    fig, axes = plt.subplots(1, 2, figsize=(13, 5))
    data = [runs.loc[runs.strategy == s, "total_return"] * 100 for s in strategies]
    axes[0].boxplot(data, vert=False, showfliers=False)
    axes[0].set_yticks(range(1, len(strategies) + 1), strategies)
    axes[0].axvline(0, color="#999999", lw=0.8)
    axes[0].set_xlabel("Total return % (middle 50% in box, whiskers 1.5x IQR)")
    axes[0].set_title("Spread of outcomes across simulated markets")
    data = [runs.loc[runs.strategy == s, "max_drawdown"] * 100 for s in strategies]
    axes[1].boxplot(data, vert=False, showfliers=False)
    axes[1].set_yticks(range(1, len(strategies) + 1), strategies)
    axes[1].set_xlabel("Max drawdown %")
    axes[1].set_title("Worst peak-to-trough loss")
    for a in axes:
        a.spines[["top", "right"]].set_visible(False)
    fig.tight_layout()
    fig.savefig(path, dpi=110)
    plt.close(fig)
