"""Price feeds for paper trading.

  * RobinhoodFeed: live best bid/ask from Robinhood's Crypto Trading API (needs an API key).
                   The bid/ask already include Robinhood's spread, so they're the prices
                   you would actually get there.
  * CoinbaseFeed:  live public bid/ask from Coinbase (no key needed). Also supplies the
                   candle history used to warm up strategies, since Robinhood's API has
                   no price-history endpoint.
  * ReplayFeed:    plays back a simulated market, for trying things out offline.

SAFETY: RobinhoodFeed refuses to call any URL outside the market-data endpoints, and
only ever sends GET requests. There is no order-placing code anywhere in this project.
"""

from __future__ import annotations

import base64
import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass

import numpy as np
import pandas as pd

from ..data import generate_synthetic

USER_AGENT = "tradebot-paper/0.3"
HISTORY_GRANULARITIES = (86400, 21600, 3600, 900, 300, 60)  # what Coinbase's candle API offers
MAX_HISTORY_REQUESTS = 20

from ..coins import SYMBOLS as COINS  # noqa: E402  symbol -> (demo start price, demo volatility)


class FeedError(Exception):
    """A temporary problem getting a price (network, rate limit). The loop retries."""


class FeedFinished(Exception):
    """The replay feed has run out of data."""


@dataclass
class Quote:
    ts: pd.Timestamp
    bid: float      # what you'd get selling now
    ask: float      # what you'd pay buying now
    mid: float

    @property
    def spread_pct(self) -> float:
        return (self.ask - self.bid) / self.mid if self.mid else 0.0


# ------------------------------------------------------------------- intervals
def parse_interval(text: str | int | float) -> int:
    """'15m' -> 900, '1d6h' -> 108000, '90s' -> 90, 3600 -> 3600."""
    if isinstance(text, (int, float)):
        return int(text)
    parts = re.findall(r"(\d+(?:\.\d+)?)\s*([smhd])", str(text).lower())
    if not parts:
        raise SystemExit(f"Can't read the interval {text!r}. Use e.g. 30s, 15m, 1h, 1d6h.")
    mult = {"s": 1, "m": 60, "h": 3600, "d": 86400}
    return int(sum(float(n) * mult[u] for n, u in parts))


def format_interval(seconds: int) -> str:
    out = []
    for unit, size in (("d", 86400), ("h", 3600), ("m", 60), ("s", 1)):
        if seconds >= size:
            n, seconds = divmod(seconds, size)
            out.append(f"{n}{unit}")
    return " ".join(out) or "0s"


class AccessDenied(FeedError):
    """The exchange refused the key. Treated as temporary (retried), but shown to the user."""


class ClockOff(AccessDenied):
    """Robinhood rejected the request's timestamp: this computer's clock is off."""

    def __init__(self, msg: str, server_time: float | None):
        super().__init__(msg)
        self.server_time = server_time


# Signed requests carry the time. If this computer's clock drifts, Robinhood refuses them
# ("Timestamp is invalid"); the offset below corrects for that, learned from Robinhood's own clock.
CLOCK = {"offset": 0.0}


def api_time() -> float:
    return time.time() + CLOCK["offset"]


def server_time_from(headers) -> float | None:
    """Seconds since 1970 from an HTTP Date header, if there is one."""
    from email.utils import parsedate_to_datetime
    try:
        d = headers.get("Date") if headers is not None else None
        return parsedate_to_datetime(d).timestamp() if d else None
    except (TypeError, ValueError, IndexError):
        return None


def clock_off_message(server_time: float | None) -> str:
    gap = f" (about {abs(server_time - time.time()):.0f} seconds {'behind' if server_time > time.time() else 'ahead'})" \
        if server_time else ""
    return (f"Robinhood says this computer's clock is off{gap}. The bot corrects for it automatically; if this "
            "keeps happening, sync the Windows clock: Settings > Time & language > Date & time > Sync now.")


def _http_get_json(url: str, headers: dict | None = None, timeout: float = 10.0):
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, **(headers or {})}, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode())
    except urllib.error.HTTPError as e:
        body = e.read().decode(errors="replace")[:300]
        if e.code in (401, 403):
            if "timestamp" in body.lower():
                st = server_time_from(e.headers)
                raise ClockOff(clock_off_message(st), st)
            raise AccessDenied(f"Access denied ({e.code}) by {urllib.parse.urlparse(url).netloc}: {body} "
                               "Check the API key in .env and that the key has market-data permission.")
        raise FeedError(f"HTTP {e.code}: {body}")
    except (urllib.error.URLError, TimeoutError, ConnectionError, json.JSONDecodeError) as e:
        raise FeedError(str(e))


def choose_granularity(bar_seconds: int, span_seconds: float, max_candles: int) -> int:
    """Pick the most detailed candle size that covers `span_seconds` in at most `max_candles` candles.

    Prefers sizes that divide the interval evenly (exact bars); otherwise the bars are filled in
    from coarser candles, which is plenty for warming up long averages.
    """
    asc = sorted(HISTORY_GRANULARITIES)
    exact = [g for g in asc if bar_seconds % g == 0 and span_seconds / g <= max_candles]
    if exact:
        return exact[0]
    return next((g for g in asc if span_seconds / g <= max_candles), asc[-1])


def to_interval(candles: pd.DataFrame, g: int, bar_seconds: int,
                start: pd.Timestamp, end: pd.Timestamp) -> pd.DataFrame:
    """Turn candles of `g` seconds into bars of `bar_seconds`, for bar starts in [start, end)."""
    if candles.empty:
        return candles
    agg = {"open": "first", "high": "max", "low": "min", "close": "last", "volume": "sum"}
    if bar_seconds % g == 0:
        out = candles if bar_seconds == g else candles.resample(
            f"{bar_seconds}s", origin="epoch", label="left", closed="left").agg(agg).dropna()
    else:
        # finer bars than the candles: carry each candle's closing price forward onto the bar grid
        closes = candles["close"].copy()
        closes.index = closes.index + pd.Timedelta(seconds=g)          # known at the candle's end
        grid = pd.date_range(start, end, freq=f"{bar_seconds}s", inclusive="left")
        if len(grid) == 0:
            return _empty_history()
        at = grid + pd.Timedelta(seconds=bar_seconds)                  # each bar's close time
        vals = closes.reindex(closes.index.union(at)).sort_index().ffill().reindex(at).to_numpy()
        out = pd.DataFrame({"open": vals, "high": vals, "low": vals, "close": vals, "volume": 0.0},
                           index=grid).dropna()
        out.index.name = "timestamp"
    return out[(out.index >= start) & (out.index < end)]


def _empty_history() -> pd.DataFrame:
    return pd.DataFrame(columns=["open", "high", "low", "close", "volume"],
                        index=pd.DatetimeIndex([], tz="UTC", name="timestamp"), dtype=float)


# ------------------------------------------------------------------ chart ranges
# Like the Robinhood app. (time span, Coinbase candle size used to draw it, seconds to cache)
RANGES = {
    "1D": (86400, 300, 60),
    "1W": (7 * 86400, 3600, 300),
    "1M": (30 * 86400, 3600, 600),
    "3M": (90 * 86400, 21600, 1800),
    "1Y": (365 * 86400, 86400, 3600),
    "ALL": (None, 86400, 3600),
}
ALL_MAX_DAYS = 2400


def downsample(df: pd.DataFrame, max_points: int = 600) -> pd.DataFrame:
    if len(df) <= max_points:
        return df
    step = int(np.ceil(len(df) / max_points))
    out = df.iloc[::step]
    return out if out.index[-1] == df.index[-1] else pd.concat([out, df.iloc[[-1]]])


# ---------------------------------------------------------------------- Coinbase
class CoinbaseFeed:
    name = "coinbase"
    realtime = True
    BASE = "https://api.exchange.coinbase.com"
    _range_cache: dict = {}   # shared across instances: (symbol, range) -> (fetched_at, df)

    def quote(self, symbol: str) -> Quote:
        d = _http_get_json(f"{self.BASE}/products/{symbol}/ticker")
        bid, ask = float(d["bid"]), float(d["ask"])
        return Quote(pd.Timestamp.now(tz="UTC"), bid, ask, (bid + ask) / 2)

    def candles(self, symbol: str, granularity: int, start: pd.Timestamp, end: pd.Timestamp,
                max_requests: int = MAX_HISTORY_REQUESTS) -> pd.DataFrame:
        """Candles between start and end, newest batch first (Coinbase returns at most 300 per request)."""
        g = granularity
        rows: list[list] = []
        for _ in range(max_requests):
            if end <= start:
                break
            s = max(start, end - pd.Timedelta(seconds=g * 300))
            q = urllib.parse.urlencode({"granularity": g, "start": s.isoformat(), "end": end.isoformat()})
            batch = _http_get_json(f"{self.BASE}/products/{symbol}/candles?{q}")
            if not batch:
                break  # nothing older (e.g. before the coin was listed)
            rows.extend(batch)
            end = s
            time.sleep(0.25)  # stay well under public rate limits
        if not rows:
            return _empty_history()
        df = pd.DataFrame(rows, columns=["time", "low", "high", "open", "close", "volume"])
        df.index = pd.to_datetime(df.pop("time"), unit="s", utc=True)
        df.index.name = "timestamp"
        return df[~df.index.duplicated()].sort_index()[["open", "high", "low", "close", "volume"]].astype(float)

    def history(self, symbol: str, bar_seconds: int, bars: int) -> pd.DataFrame:
        """The last `bars` completed bars of `bar_seconds` each, so a strategy can decide right away.

        Uses the most detailed Coinbase candles that fit in a few requests; long look-backs on short
        intervals (e.g. a 50-day average with 1-minute decisions) are filled in from coarser candles.
        """
        end = pd.Timestamp.now(tz="UTC").floor(f"{bar_seconds}s")
        return self.bars_between(symbol, bar_seconds, end - pd.Timedelta(seconds=bars * bar_seconds), end,
                                 max_candles=300 * MAX_HISTORY_REQUESTS).tail(bars)

    def bars_between(self, symbol: str, bar_seconds: int, start: pd.Timestamp, end: pd.Timestamp,
                     max_candles: int, exact_only: bool = False) -> pd.DataFrame:
        span = (end - start).total_seconds()
        g = choose_granularity(bar_seconds, span, max_candles)
        if exact_only and bar_seconds % g:
            raise ValueError("too much detail requested")
        candles = self.candles(symbol, g, start - pd.Timedelta(seconds=2 * g), end,
                               max_requests=int(np.ceil(max_candles / 300)) + 2)
        return to_interval(candles, g, bar_seconds, start, end)

    def range_history(self, symbol: str, rng: str) -> pd.DataFrame:
        """Price history for a chart range (1D, 1W, ...). Cached briefly to stay polite to the API."""
        span, g, ttl = RANGES[rng]
        key = (symbol, rng)
        hit = self._range_cache.get(key)
        if hit and time.time() - hit[0] < ttl:
            return hit[1]
        end = pd.Timestamp.now(tz="UTC")
        start = end - pd.Timedelta(seconds=span if span else ALL_MAX_DAYS * 86400)
        df = self.candles(symbol, g, start, end, max_requests=10)
        self._range_cache[key] = (time.time(), df)
        return df


# --------------------------------------------------------------------- Robinhood
class RobinhoodFeed:
    """Read-only client for Robinhood's best bid/ask endpoint."""

    name = "robinhood"
    realtime = True
    BASE = "https://trading.robinhood.com"
    ALLOWED_PREFIX = "/api/v1/crypto/marketdata/"

    def __init__(self, api_key: str, private_key_b64: str):
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

        raw = base64.b64decode(private_key_b64)
        if len(raw) == 64:      # some tools export seed + public key; the seed is the first half
            raw = raw[:32]
        if len(raw) != 32:
            raise SystemExit("RH_PRIVATE_KEY in .env doesn't look like an Ed25519 private key.")
        self.api_key = api_key
        self._sk = Ed25519PrivateKey.from_private_bytes(raw)
        self._history = CoinbaseFeed()

    def sign(self, path: str, method: str = "GET", body: str = "", timestamp: int | None = None) -> dict:
        """Headers for a signed request: Ed25519 over api_key + timestamp + path + method + body."""
        ts = str(int(timestamp if timestamp is not None else api_time()))
        msg = f"{self.api_key}{ts}{path}{method}{body}".encode()
        sig = base64.b64encode(self._sk.sign(msg)).decode()
        return {"x-api-key": self.api_key, "x-timestamp": ts, "x-signature": sig,
                "Content-Type": "application/json; charset=utf-8"}

    def _get(self, path: str):
        if not path.startswith(self.ALLOWED_PREFIX):
            raise RuntimeError(f"Blocked: this bot only reads market data, refused {path}")
        try:
            return _http_get_json(self.BASE + path, headers=self.sign(path, "GET"))
        except ClockOff as e:
            if e.server_time is None:
                raise
            CLOCK["offset"] = e.server_time - time.time()     # use Robinhood's clock from now on
            return _http_get_json(self.BASE + path, headers=self.sign(path, "GET"))

    def quote(self, symbol: str) -> Quote:
        d = self._get(f"{self.ALLOWED_PREFIX}best_bid_ask/?symbol={urllib.parse.quote(symbol)}")
        results = d.get("results") or []
        if not results:
            raise FeedError(f"Robinhood returned no quote for {symbol}: {d}")
        r = results[0]
        bid = float(r["bid_inclusive_of_sell_spread"])
        ask = float(r["ask_inclusive_of_buy_spread"])
        mid = float(r.get("price") or (bid + ask) / 2)
        return Quote(pd.Timestamp.now(tz="UTC"), bid, ask, mid)

    def history(self, symbol: str, bar_seconds: int, bars: int) -> pd.DataFrame:
        # Robinhood's API has no candle history; Coinbase's public USD candles track it closely.
        return self._history.history(symbol, bar_seconds, bars)

    def range_history(self, symbol: str, rng: str) -> pd.DataFrame:
        return self._history.range_history(symbol, rng)


# ------------------------------------------------------------------------ Replay
class ReplayFeed:
    """Replays a made-up market with one price per simulated minute. For trying things out offline.

    The bot still decides at whatever interval you chose; this just controls how detailed
    the price movement is (and so what stop-losses and the chart see).

    live_days=None (the dashboard demo) never ends: a new month of prices is made as the old
    one plays out, continuing from the last price. Only the last month or two are kept at
    one-price-per-minute detail; older prices are kept as hourly candles for the chart.
    """

    name = "replay"
    realtime = False
    MAX_TICKS = 400_000
    CHUNK_DAYS = 30

    def __init__(self, bar_seconds: int = 900, symbol: str = "BTC-USD", seed: int | None = 7,
                 spread_pct: float = 0.002, warmup_bars: int = 60, live_bars: int | None = None,
                 live_days: float | None = 30.0):
        start_price, vol = COINS.get(symbol, (100.0, 1.0))
        self._vol, self._seed = vol, seed
        self.endless = live_bars is None and live_days is None
        tick = 60 if bar_seconds >= 60 and bar_seconds % 60 == 0 else next(
            d for d in range(max(1, min(60, bar_seconds // 4)), 0, -1) if bar_seconds % d == 0)
        if self.endless:
            live_bars = max(1, int(self.CHUNK_DAYS * 86400 / bar_seconds))
        live_bars = live_bars or max(150, int(live_days * 86400 / bar_seconds))
        warm_ticks = max(warmup_bars * bar_seconds, 7 * 86400) // tick  # at least a week of past prices
        live_ticks = live_bars * bar_seconds // tick
        while warm_ticks + live_ticks > self.MAX_TICKS:  # very long intervals: use coarser steps
            tick *= 2
            warm_ticks, live_ticks = warm_ticks // 2, live_ticks // 2
        self.tick_seconds = tick
        self.bar_seconds = bar_seconds
        self._chunk_ticks = max(live_ticks, 1)
        self._coarse_step = max(3600, tick)
        start = pd.Timestamp("2026-01-01", tz="UTC").floor(f"{max(bar_seconds, tick)}s")
        df = generate_synthetic(bars=warm_ticks + live_ticks, bar_hours=tick / 3600, start_price=start_price,
                                seed=seed, start=start.isoformat(), vol_scale=vol, substeps=4)
        df = df[["open", "high", "low", "close", "volume"]]
        self._warm = df.iloc[:warm_ticks]
        self._split = warm_ticks
        self._coarse = df.iloc[:0]          # older played prices, as hourly candles
        self._chunks = 0
        self._half = spread_pct / 2
        self._set_fine(df, warm_ticks)

    def _set_fine(self, fine: pd.DataFrame, pos: int) -> None:
        self._df = fine
        self._closes = fine["close"].to_numpy()
        # each tick is the price at the END of its simulated minute
        self._times = fine.index + pd.Timedelta(seconds=self.tick_seconds) - pd.Timedelta(milliseconds=1)
        self._pos = pos

    def _roll(self) -> None:
        """Endless demo: archive older minutes as hourly candles and make the next month."""
        fine = self._df
        cut = fine.index[max(0, len(fine) - self._chunk_ticks)].floor(f"{self._coarse_step}s")
        old, recent = fine[fine.index < cut], fine[fine.index >= cut]
        if len(old):
            agg = old.resample(f"{self._coarse_step}s").agg(
                {"open": "first", "high": "max", "low": "min", "close": "last", "volume": "sum"}).dropna()
            self._coarse = agg if self._coarse.empty else pd.concat([self._coarse, agg])
        self._chunks += 1
        step = pd.Timedelta(seconds=self.tick_seconds)
        nxt = generate_synthetic(bars=self._chunk_ticks, bar_hours=self.tick_seconds / 3600,
                                 start_price=float(fine["close"].iloc[-1]),
                                 seed=None if self._seed is None else self._seed * 1000 + self._chunks,
                                 start=(fine.index[-1] + step).isoformat(), vol_scale=self._vol, substeps=4)
        self._set_fine(pd.concat([recent, nxt[["open", "high", "low", "close", "volume"]]]), len(recent))

    def history(self, symbol: str, bar_seconds: int, bars: int) -> pd.DataFrame:
        warm = self._warm
        end = (warm.index[-1] + pd.Timedelta(seconds=self.tick_seconds)).floor(f"{bar_seconds}s")
        return to_interval(warm, self.tick_seconds, bar_seconds,
                           end - pd.Timedelta(seconds=bars * bar_seconds), end).tail(bars)

    def quote(self, symbol: str) -> Quote:
        if self._pos >= len(self._closes):
            if not self.endless:
                raise FeedFinished()
            self._roll()
        mid = float(self._closes[self._pos])
        ts = self._times[self._pos]
        self._pos += 1
        return Quote(ts, mid * (1 - self._half), mid * (1 + self._half), mid)

    def range_history(self, symbol: str, rng: str, upto: pd.Timestamp | None = None) -> pd.DataFrame:
        """The demo market's own price history up to the current simulated moment."""
        span = RANGES[rng][0]
        played = self._df.iloc[: self._pos]
        if not self._coarse.empty:
            played = pd.concat([self._coarse, played])
        if upto is not None:
            played = played[played.index <= upto]
        if played.empty:
            return played
        if span:
            played = played[played.index > played.index[-1] - pd.Timedelta(seconds=span)]
        return played


# --------------------------------------------------------------------- factory
FEED_FEES = {"robinhood": 0.0, "coinbase": 0.006, "replay": 0.0}  # Robinhood's cost is in its prices


def make_feed(name: str, bar_seconds: int, symbol: str = "BTC-USD", seed: int | None = 7,
              replay_opts: dict | None = None):
    if name == "robinhood":
        from .credentials import robinhood_credentials
        return RobinhoodFeed(*robinhood_credentials())
    if name == "coinbase":
        return CoinbaseFeed()
    if name == "replay":
        return ReplayFeed(bar_seconds=bar_seconds, symbol=symbol, seed=seed, **(replay_opts or {}))
    raise SystemExit(f"Unknown feed {name!r}. Use robinhood, coinbase or replay.")
