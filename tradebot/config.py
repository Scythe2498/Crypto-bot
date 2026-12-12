"""Loads settings from config.toml into typed objects, with sensible defaults."""

from __future__ import annotations

import tomllib
from dataclasses import dataclass, field, fields
from pathlib import Path


@dataclass
class AccountConfig:
    starting_balance: float = 1000.0
    base_currency: str = "BTC"
    quote_currency: str = "USDT"


@dataclass
class CostConfig:
    fee_rate: float = 0.001        # 0.1% per trade, typical spot taker fee
    slippage_bps: float = 5.0      # 0.05% worse than the reference price
    min_order_value: float = 10.0  # exchanges reject tiny orders


@dataclass
class RiskConfig:
    max_position_pct: float = 0.95      # most of the account allowed in the coin
    stop_loss_pct: float = 0.05         # 0 disables
    take_profit_pct: float = 0.0        # 0 disables
    daily_loss_limit_pct: float = 0.05  # 0 disables; sells and pauses until next day
    max_drawdown_pct: float = 0.30      # 0 disables; sells and stops for good
    cooldown_bars: int = 24             # bars to wait after a stop-loss before re-entering


@dataclass
class DataConfig:
    source: str = "synthetic"   # "synthetic" or "csv"
    csv_path: str = ""
    timeframe: str = "1h"
    bars: int = 8760            # synthetic only: 8760 hourly bars = 1 year
    start_price: float = 60000.0
    seed: int | None = 42


@dataclass
class MonteCarloConfig:
    runs: int = 200
    method: str = "synthetic"   # "synthetic" or "bootstrap" (resamples a CSV)
    block_bars: int = 48        # bootstrap block length
    strategies: list[str] = field(default_factory=lambda: [
        "buy_and_hold", "ma_crossover", "rsi_reversion", "breakout"])
    workers: int = 0            # 0 = use all CPU cores


@dataclass
class PaperConfig:
    feed: str = "robinhood"        # "robinhood", "coinbase" or "replay"
    symbol: str = "BTC-USD"
    timeframe: str = "15m"         # candle size the strategy works on
    poll_seconds: float = 15.0     # how often to fetch a fresh price
    starting_balance: float = 1000.0
    fee_rate: float = 0.0          # Robinhood's cost is already inside its bid/ask
    slippage_bps: float = 0.0
    strategy: str = ""             # blank = use [strategy] name
    history_bars: int = 500        # candles loaded at startup to warm up indicators
    state_dir: str = "paper"


@dataclass
class LiveConfig:
    """Scheduled bots that trade on a real exchange account (the + tabs on the dashboard)."""
    allow_real_orders: bool = False   # the master lock: while false, no tab can place a real order
    max_order_usd: float = 100.0      # a single real buy is never larger than this (sells are never capped)


@dataclass
class Config:
    account: AccountConfig = field(default_factory=AccountConfig)
    costs: CostConfig = field(default_factory=CostConfig)
    risk: RiskConfig = field(default_factory=RiskConfig)
    data: DataConfig = field(default_factory=DataConfig)
    montecarlo: MonteCarloConfig = field(default_factory=MonteCarloConfig)
    paper: PaperConfig = field(default_factory=PaperConfig)
    live: LiveConfig = field(default_factory=LiveConfig)
    strategy: str = "ma_crossover"
    strategy_params: dict[str, dict] = field(default_factory=dict)
    output_dir: str = "results"

    def params_for(self, name: str) -> dict:
        return dict(self.strategy_params.get(name, {}))


def _fill(cls, raw: dict | None):
    raw = raw or {}
    known = {f.name for f in fields(cls)}
    unknown = set(raw) - known
    if unknown:
        raise ValueError(f"Unknown setting(s) in [{cls.__name__}]: {', '.join(sorted(unknown))}")
    return cls(**raw)


def load_config(path: str | Path | None) -> Config:
    if path is None or not Path(path).exists():
        return Config()
    with open(path, "rb") as f:
        raw = tomllib.load(f)
    data = _fill(DataConfig, raw.get("data"))
    if data.seed is not None and data.seed < 0:
        data.seed = None
    return Config(
        account=_fill(AccountConfig, raw.get("account")),
        costs=_fill(CostConfig, raw.get("costs")),
        risk=_fill(RiskConfig, raw.get("risk")),
        data=data,
        montecarlo=_fill(MonteCarloConfig, raw.get("montecarlo")),
        paper=_fill(PaperConfig, raw.get("paper")),
        live=_fill(LiveConfig, raw.get("live")),
        strategy=raw.get("strategy", {}).get("name", "ma_crossover"),
        strategy_params=raw.get("strategies", {}),
        output_dir=raw.get("output", {}).get("dir", "results"),
    )
