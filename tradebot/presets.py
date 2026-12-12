"""Recommended strategy settings for the dashboard, from the optimizer (see STRATEGY_RESULTS.md).

Settings are in DAYS, then converted to the bot's interval, so a strategy watches the same
stretch of time whether it decides every hour or every day. Tested on real BTC/ETH/DOGE
history with Robinhood-level costs (1.9% per buy+sell).

Bump PRESET_VERSION when these change: paper wallets are stored per preset version, so an
old wallet is never resumed with different settings (old wallets stay on disk untouched).
"""

from __future__ import annotations

PRESET_VERSION = "v3"


def _bars(days: float, interval_seconds: int) -> int:
    return max(2, round(days * 86400 / interval_seconds))


SHORT_TERM = ("trend_crash", "crash_bounce", "bounce", "open_momentum", "big_days", "evening_hours", "short_term_team")


def _short_term(name: str, interval_seconds: int) -> dict:
    """The short-term strategies, as published (not tuned). Hours scale to the interval."""
    h = lambda hours: max(1, round(hours * 3600 / interval_seconds))  # noqa: E731
    p = {
        "bounce": {"lookback": h(2), "z": 2.5, "hold": h(2), "vol_bars": h(24 * 7)},
        "open_momentum": {"first_minutes": 30, "last_minutes": 30},
        "big_days": {"k": 1.0, "days": 30},
        "evening_hours": {"start_hour": 21, "end_hour": 23, "trend_bars": 0},
    }
    if name == "trend_crash":
        return {"bar_seconds": interval_seconds, "trend": preset_params("trend_team", 86400),
                "crash": {"drop": 0.15, "lookback": h(24), "target": 0.10, "hold": h(72)}}
    if name == "crash_bounce":
        return {"drop": 0.15, "lookback": h(24), "target": 0.10, "hold": h(72)}
    if name == "short_term_team":
        return {"bar_seconds": interval_seconds, "vote": "any", **p}
    if name == "bounce":
        return p["bounce"]
    return {"bar_seconds": interval_seconds, **p[name]}


def preset_params(name: str, interval_seconds: int, short_term: str = "auto", vote: str = "any") -> dict:
    b = lambda d: _bars(d, interval_seconds)  # noqa: E731
    if name in SHORT_TERM:
        return _short_term(name, interval_seconds)
    if name == "trend_filter":
        return {"ma": b(50), "band": 0.02, "use_ema": False}
    if name == "ma_crossover":
        return {"fast": b(10 / 3), "slow": b(50), "use_ema": False}
    if name == "breakout":
        return {"entry": b(33), "exit": b(17)}
    if name == "rsi_reversion":
        # RSI doesn't scale with time the same way; tuned on 1-day decisions
        return {"period": 14, "oversold": 25, "overbought": 70, "trend_filter": 0}
    if name == "trend_team":
        return {"ma": b(50), "band": 0.02, "fast": b(10 / 3), "slow": b(50), "entry": b(33), "exit": b(17),
                "vote": vote, "market_filter": True, "vol_target": 0.5, "vol_days": 60,
                "bars_per_day": 86400 / interval_seconds}
    if name == "combined":
        return {"ma": b(50), "band": 0.02, "core": 0.74, "lookback": max(1, round(3600 / interval_seconds)),
                "drop_up": 0.04, "drop_down": 0.04, "target": 0.02, "stop": 0.006,
                "short_term": short_term, "max_cost": 0.006}
    if name == "dip_scalper":
        return {"lookback": max(1, round(3600 / interval_seconds)), "drop": 0.04, "target": 0.02, "stop": 0.01}
    if name == "swing":
        return {"drop": 0.12, "target": 0.20, "lookback": b(4), "trend": b(33)}
    return {}
