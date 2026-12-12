"""Price data: simulated markets, CSV files, and (on your own machine) exchange downloads.

Every function returns a DataFrame indexed by UTC timestamp with the columns
open, high, low, close, volume.
"""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd

OHLCV = ["open", "high", "low", "close", "volume"]

_TIMEFRAMES = {
    "1m": 1 / 60, "5m": 5 / 60, "15m": 0.25, "30m": 0.5,
    "1h": 1, "2h": 2, "4h": 4, "6h": 6, "12h": 12, "1d": 24,
}

# Market "moods" the simulator switches between: (annual drift, annual volatility).
# Roughly in line with how BTC has behaved: big up-trends, sharp down-trends,
# and long sideways stretches.
REGIMES = {
    "bull": (0.90, 0.55),
    "bear": (-0.70, 0.75),
    "chop": (0.00, 0.45),
}


def timeframe_hours(tf: str) -> float:
    try:
        return _TIMEFRAMES[tf]
    except KeyError:
        raise ValueError(f"Unsupported timeframe {tf!r}. Use one of {list(_TIMEFRAMES)}")


def bars_per_year(tf: str) -> float:
    return 8760 / timeframe_hours(tf)


# --------------------------------------------------------------------- synthetic
def generate_synthetic(
    bars: int = 8760,
    timeframe: str = "1h",
    start_price: float = 60000.0,
    seed: int | None = None,
    start: str = "2025-01-01",
    mean_regime_days: float = 30.0,
    tail_df: float = 4.0,
    substeps: int = 12,
    bar_hours: float | None = None,
    vol_scale: float = 1.0,
) -> pd.DataFrame:
    """Simulate a crypto-like market.

    Prices follow a random walk whose trend and volatility switch between
    bull, bear and sideways regimes. Moves are drawn from a fat-tailed
    distribution, so sudden large candles happen about as often as they do in
    real crypto. Each bar is built from several sub-steps so highs and lows
    are realistic (which matters for stop-losses).
    """
    rng = np.random.default_rng(seed)
    hrs = bar_hours if bar_hours else timeframe_hours(timeframe)

    names = list(REGIMES)
    p_switch = hrs / (mean_regime_days * 24)
    switches = rng.random(bars) < p_switch
    regime_idx = np.empty(bars, dtype=int)
    current = rng.integers(len(names))
    for i in range(bars):
        if switches[i]:
            current = rng.integers(len(names))
        regime_idx[i] = current
    mu = np.array([REGIMES[n][0] for n in names])[regime_idx]
    sigma = np.array([REGIMES[n][1] for n in names])[regime_idx] * vol_scale

    dt = hrs / 8760 / substeps
    z = rng.standard_t(tail_df, size=(bars, substeps)) / np.sqrt(tail_df / (tail_df - 2))
    log_ret = (mu - 0.5 * sigma**2)[:, None] * dt + sigma[:, None] * np.sqrt(dt) * z
    path = start_price * np.exp(np.cumsum(log_ret.ravel())).reshape(bars, substeps)

    close = path[:, -1]
    open_ = np.concatenate([[start_price], close[:-1]])
    high = np.maximum(open_, path.max(axis=1))
    low = np.minimum(open_, path.min(axis=1))
    bar_move = np.abs(np.log(close / open_))
    volume = rng.lognormal(mean=3.0, sigma=0.5, size=bars) * (1 + 40 * bar_move)

    idx = pd.date_range(start=start, periods=bars, freq=pd.Timedelta(hours=hrs), tz="UTC")
    df = pd.DataFrame(
        {"open": open_, "high": high, "low": low, "close": close, "volume": volume}, index=idx
    )
    df["regime"] = np.array(names)[regime_idx]
    df.index.name = "timestamp"
    return df


def bootstrap_from(df: pd.DataFrame, seed: int | None = None, block_bars: int = 48,
                   bars: int | None = None) -> pd.DataFrame:
    """Build a new price path by stitching together random chunks of real history.

    Each bar's open/high/low/close is kept relative to the previous close, so
    the shape of real candles and short-term patterns inside each chunk are
    preserved, while the overall path is new. Useful for asking "would this
    strategy have worked if history had played out in a different order?"
    """
    rng = np.random.default_rng(seed)
    bars = bars or len(df) - 1
    prev_close = df["close"].shift(1)
    rel = df[["open", "high", "low", "close"]].div(prev_close, axis=0).iloc[1:].to_numpy()
    vol = df["volume"].iloc[1:].to_numpy()
    n = len(rel)
    block_bars = max(1, min(block_bars, n))

    picks = []
    while sum(len(p) for p in picks) < bars:
        s = rng.integers(0, n - block_bars + 1)
        picks.append(np.arange(s, s + block_bars))
    order = np.concatenate(picks)[:bars]
    r = rel[order]

    start = float(df["close"].iloc[0])
    closes = start * np.cumprod(r[:, 3])
    prevs = np.concatenate([[start], closes[:-1]])
    ohlc = r * prevs[:, None]
    ohlc[:, 1] = np.maximum(ohlc[:, 1], ohlc[:, [0, 3]].max(axis=1))
    ohlc[:, 2] = np.minimum(ohlc[:, 2], ohlc[:, [0, 3]].min(axis=1))

    step = df.index[1] - df.index[0]
    idx = pd.date_range(start=df.index[0] + step, periods=bars, freq=step)
    out = pd.DataFrame(ohlc, index=idx, columns=["open", "high", "low", "close"])
    out["volume"] = vol[order]
    out.index.name = "timestamp"
    return out


# --------------------------------------------------------------------------- csv
def load_csv(path: str | Path) -> pd.DataFrame:
    """Load OHLCV candles from a CSV.

    Expects a time column (timestamp / time / date / datetime, as ISO text or
    Unix seconds/milliseconds) plus open, high, low, close and optionally volume.
    """
    df = pd.read_csv(path)
    df.columns = [c.strip().lower() for c in df.columns]
    time_col = next((c for c in ("timestamp", "time", "date", "datetime", "open_time") if c in df.columns), None)
    if time_col is None:
        raise ValueError(f"{path}: no timestamp column found (columns: {list(df.columns)})")
    t = df[time_col]
    if pd.api.types.is_numeric_dtype(t):
        unit = "ms" if t.iloc[0] > 1e11 else "s"
        idx = pd.to_datetime(t, unit=unit, utc=True)
    else:
        idx = pd.to_datetime(t, utc=True)
    missing = [c for c in ("open", "high", "low", "close") if c not in df.columns]
    if missing:
        raise ValueError(f"{path}: missing column(s) {missing}")
    if "volume" not in df.columns:
        df["volume"] = 0.0
    out = df[OHLCV].astype(float)
    out.index = pd.DatetimeIndex(idx, name="timestamp")
    out = out[~out.index.duplicated()].sort_index().dropna()
    return out


def save_csv(df: pd.DataFrame, path: str | Path) -> None:
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    df[OHLCV].to_csv(path, index_label="timestamp")


# ------------------------------------------------------------------- exchanges
def download_ohlcv(exchange_id: str, symbol: str, timeframe: str, since: str,
                   until: str | None = None) -> pd.DataFrame:
    """Download historical candles from an exchange using ccxt (public data, no API key).

    Run this on your own machine; it needs internet access and `pip install ccxt`.
    """
    try:
        import ccxt  # type: ignore
    except ImportError as e:
        raise SystemExit("Downloading needs ccxt: pip install ccxt") from e

    ex = getattr(ccxt, exchange_id)({"enableRateLimit": True})
    since_ms = int(pd.Timestamp(since, tz="UTC").timestamp() * 1000)
    until_ms = int(pd.Timestamp(until, tz="UTC").timestamp() * 1000) if until else None
    step_ms = int(timeframe_hours(timeframe) * 3_600_000)
    rows: list[list] = []
    while True:
        batch = ex.fetch_ohlcv(symbol, timeframe=timeframe, since=since_ms, limit=1000)
        if not batch:
            break
        rows.extend(batch)
        last = batch[-1][0]
        if (until_ms and last >= until_ms) or len(batch) < 2:
            break
        since_ms = last + step_ms
    df = pd.DataFrame(rows, columns=["timestamp"] + OHLCV)
    if until_ms:
        df = df[df["timestamp"] <= until_ms]
    df.index = pd.to_datetime(df.pop("timestamp"), unit="ms", utc=True)
    df.index.name = "timestamp"
    return df[~df.index.duplicated()].sort_index()
