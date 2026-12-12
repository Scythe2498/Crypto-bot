"""Strategy registry. To add your own, subclass Strategy and add it to STRATEGIES."""

from .base import Strategy
from .builtin import BuyAndHold, MACrossover, RSIReversion, Breakout, TrendFilter, SwingTrader, DipScalper, Combined, TrendTeam
from .shortterm import Bounce, OpenMomentum, BigDays, EveningHours, ShortTermTeam, CrashBounce, TrendCrash

STRATEGIES: dict[str, type[Strategy]] = {
    cls.name: cls for cls in (BuyAndHold, MACrossover, RSIReversion, Breakout, TrendFilter, SwingTrader, DipScalper, Combined, TrendTeam,
                              Bounce, OpenMomentum, BigDays, EveningHours, ShortTermTeam, CrashBounce, TrendCrash)
}


def make_strategy(name: str, params: dict | None = None) -> Strategy:
    try:
        cls = STRATEGIES[name]
    except KeyError:
        raise ValueError(f"Unknown strategy {name!r}. Available: {', '.join(STRATEGIES)}")
    return cls(**(params or {}))


__all__ = ["Strategy", "STRATEGIES", "make_strategy"]
