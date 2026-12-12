"""Performance statistics for a backtest."""

from __future__ import annotations

import numpy as np
import pandas as pd

from .data import bars_per_year

# Plain-English labels and formats, used by the reports.
METRIC_LABELS = {
    "final_equity": ("Final balance", "money"),
    "total_return": ("Total return", "pct"),
    "buy_hold_return": ("Buy & hold return (same period)", "pct"),
    "excess_return": ("Beat buy & hold by", "pct"),
    "cagr": ("Annualized return", "pct"),
    "ann_volatility": ("Annualized volatility", "pct"),
    "sharpe": ("Sharpe ratio", "num"),
    "sortino": ("Sortino ratio", "num"),
    "max_drawdown": ("Max drawdown", "pct"),
    "max_dd_days": ("Longest drawdown (days)", "num1"),
    "calmar": ("Calmar ratio", "num"),
    "n_trades": ("Round-trip trades", "int"),
    "win_rate": ("Win rate", "pct"),
    "avg_win": ("Average win", "pct"),
    "avg_loss": ("Average loss", "pct"),
    "profit_factor": ("Profit factor", "num"),
    "expectancy": ("Avg profit per trade", "money"),
    "avg_hold_hours": ("Avg time in trade (hours)", "num1"),
    "exposure": ("Time in market", "pct"),
    "total_fees": ("Fees paid", "money"),
    "fees_pct_of_start": ("Fees as % of starting balance", "pct"),
    "stops_hit": ("Stop-losses hit", "int"),
    "risk_halts": ("Risk-limit halts", "int"),
}


def compute_metrics(res) -> dict:
    eq = res.equity
    start = res.starting_balance
    ppy = bars_per_year(res.timeframe)

    rets = eq.pct_change().dropna()
    years = len(eq) / ppy
    total_return = eq.iloc[-1] / start - 1
    cagr = (eq.iloc[-1] / start) ** (1 / years) - 1 if years > 0 and eq.iloc[-1] > 0 else -1.0

    vol = rets.std() * np.sqrt(ppy)
    sharpe = rets.mean() / rets.std() * np.sqrt(ppy) if rets.std() > 0 else 0.0
    downside = rets[rets < 0]
    dstd = np.sqrt((downside**2).sum() / len(rets)) if len(rets) else 0
    sortino = rets.mean() / dstd * np.sqrt(ppy) if dstd > 0 else 0.0

    peak = eq.cummax()
    dd = eq / peak - 1
    max_dd = -dd.min()
    # longest stretch below a previous peak
    underwater = dd < 0
    groups = (~underwater).cumsum()
    longest = 0.0
    if underwater.any():
        spans = eq.index.to_series()[underwater].groupby(groups[underwater]).agg(["first", "last"])
        longest = ((spans["last"] - spans["first"]).max() / pd.Timedelta(days=1))
    calmar = cagr / max_dd if max_dd > 0 else 0.0

    closes = res.data["close"]
    fb = min(res.first_trade_bar, len(closes) - 1)
    buy_hold = closes.iloc[-1] / closes.iloc[fb] - 1

    trades = res.trades
    pnl_pcts = np.array([t.pnl_pct for t in trades]) if trades else np.array([])
    pnls = np.array([t.pnl for t in trades]) if trades else np.array([])
    wins, losses = pnl_pcts[pnl_pcts > 0], pnl_pcts[pnl_pcts <= 0]
    gross_win, gross_loss = pnls[pnls > 0].sum(), -pnls[pnls <= 0].sum()

    return {
        "final_equity": float(eq.iloc[-1]),
        "total_return": float(total_return),
        "buy_hold_return": float(buy_hold),
        "excess_return": float(total_return - buy_hold),
        "cagr": float(cagr),
        "ann_volatility": float(vol),
        "sharpe": float(sharpe),
        "sortino": float(sortino),
        "max_drawdown": float(max_dd),
        "max_dd_days": float(longest),
        "calmar": float(calmar),
        "n_trades": len(trades),
        "win_rate": float(len(wins) / len(trades)) if trades else 0.0,
        "avg_win": float(wins.mean()) if len(wins) else 0.0,
        "avg_loss": float(losses.mean()) if len(losses) else 0.0,
        "profit_factor": float(gross_win / gross_loss) if gross_loss > 0 else (float("inf") if gross_win > 0 else 0.0),
        "expectancy": float(pnls.mean()) if len(pnls) else 0.0,
        "avg_hold_hours": float(np.mean([t.duration / pd.Timedelta(hours=1) for t in trades])) if trades else 0.0,
        "exposure": float(res.exposure.iloc[fb:].gt(0.01).mean()),
        "total_fees": float(res.total_fees),
        "fees_pct_of_start": float(res.total_fees / start),
        "stops_hit": sum(1 for f in res.fills if f.reason == "stop_loss"),
        "risk_halts": sum(1 for e in res.risk_events if e["event"] in ("daily_loss_limit", "max_drawdown")),
    }


def fmt(value, kind: str) -> str:
    if value is None or (isinstance(value, float) and np.isnan(value)):
        return "-"
    if kind == "pct":
        return f"{value * 100:.2f}%"
    if kind == "money":
        return f"{value:,.2f}"
    if kind == "int":
        return f"{int(value)}"
    if kind == "num1":
        return f"{value:.1f}"
    if value == float("inf"):
        return "inf"
    return f"{value:.2f}"
