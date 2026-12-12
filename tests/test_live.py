"""Checks for the live paper-trading pieces (no internet needed)."""

import base64
import json
import sys
from pathlib import Path

import pandas as pd
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from tradebot.config import Config
from tradebot.live import feeds
from tradebot.live.credentials import generate_keypair
from tradebot.live.feeds import CoinbaseFeed, ReplayFeed, RobinhoodFeed, format_interval, parse_interval
from tradebot.live.paper import PaperSettings, PaperTrader
from tradebot.strategies import make_strategy


def _feed():
    priv, pub = generate_keypair()
    return RobinhoodFeed("test-api-key", priv), pub


def test_signature_verifies_against_public_key():
    feed, pub = _feed()
    path = "/api/v1/crypto/marketdata/best_bid_ask/?symbol=BTC-USD"
    h = feed.sign(path, "GET", "", timestamp=1_700_000_000)
    assert h["x-api-key"] == "test-api-key"
    assert h["x-timestamp"] == "1700000000"
    msg = f"test-api-key1700000000{path}GET".encode()
    Ed25519PublicKey.from_public_bytes(base64.b64decode(pub)).verify(
        base64.b64decode(h["x-signature"]), msg)  # raises if wrong


def test_only_market_data_paths_allowed():
    feed, _ = _feed()
    with pytest.raises(RuntimeError, match="Blocked"):
        feed._get("/api/v1/crypto/trading/orders/")


def test_robinhood_quote_parsing(monkeypatch):
    feed, _ = _feed()
    seen = {}

    def fake_get(url, headers=None, timeout=10.0):
        seen["url"], seen["headers"] = url, headers
        return {"results": [{
            "symbol": "BTC-USD", "price": "95000.00",
            "bid_inclusive_of_sell_spread": "94800.00", "sell_spread": "0.002",
            "ask_inclusive_of_buy_spread": "95200.00", "buy_spread": "0.002",
            "timestamp": "2026-11-15T12:00:00Z"}]}

    monkeypatch.setattr(feeds, "_http_get_json", fake_get)
    q = feed.quote("BTC-USD")
    assert (q.bid, q.ask, q.mid) == (94800.0, 95200.0, 95000.0)
    assert seen["url"].startswith("https://trading.robinhood.com/api/v1/crypto/marketdata/best_bid_ask/")
    assert {"x-api-key", "x-timestamp", "x-signature"} <= set(seen["headers"])


def _trader(tmp_path, reset, seed=3, strategy=None):
    cfg = Config()
    settings = PaperSettings(symbol="BTC-USD", interval_seconds=900, history_bars=200)
    feed = ReplayFeed(bar_seconds=900, seed=seed, warmup_bars=200, live_bars=300)
    strat = strategy or make_strategy("ma_crossover", {"fast": 5, "slow": 20})
    return PaperTrader(cfg, settings, feed, strat, tmp_path, reset=reset, log=lambda m: None)


def test_buys_fill_at_ask_and_sells_at_bid(tmp_path):
    t = _trader(tmp_path, reset=True)
    quotes = {}
    orig = t.on_quote

    def spy(q):
        quotes[q.ts] = q
        orig(q)

    t.on_quote = spy
    t.run()
    assert t.ex.fills, "expected some simulated trades"
    for f in t.ex.fills:
        q = quotes[f.timestamp]
        assert f.price == pytest.approx(q.ask if f.side.value == "buy" else q.bid)


def test_account_survives_restart(tmp_path):
    t1 = _trader(tmp_path, reset=True)
    t1.run(max_ticks=1500)
    saved = json.loads((tmp_path / "state.json").read_text())
    t2 = _trader(tmp_path, reset=False)
    assert t2.ex.quote_balance == pytest.approx(saved["exchange"]["quote_balance"])
    assert t2.ex.base_balance == pytest.approx(saved["exchange"]["base_balance"])
    assert t2.bar_index == saved["bar_index"]
    assert t2.started_at == saved["started_at"]
    assert len(t2.fill_log) == len(t1.ex.fills)


def test_restart_with_different_strategy_refused(tmp_path):
    _trader(tmp_path, reset=True).run(max_ticks=50)
    with pytest.raises(SystemExit, match="different settings"):
        _trader(tmp_path, reset=False, strategy=make_strategy("breakout"))


def test_interval_parsing():
    assert parse_interval("1d6h") == 108000
    assert parse_interval("15m") == 900
    assert parse_interval("90s") == 90
    assert format_interval(108000) == "1d 6h"
    assert format_interval(3725) == "1h 2m 5s"


def test_coinbase_history_combines_candles(monkeypatch):
    """A 1d6h interval should be built from 6-hour candles, aligned the same way live candles are."""
    now = pd.Timestamp.now(tz="UTC").floor("21600s")
    fake = [[int((now - pd.Timedelta(hours=6 * k)).timestamp()), 90, 110, 100, 100 + k % 3, 1.0]
            for k in range(1, 300)]  # [time, low, high, open, close, volume], newest first

    def fake_get(url, headers=None, timeout=10.0):
        assert "granularity=" in url
        out, fake[:] = fake[:300], fake[300:]
        return out

    monkeypatch.setattr(feeds, "_http_get_json", fake_get)
    monkeypatch.setattr(feeds.time, "sleep", lambda s: None)
    df = CoinbaseFeed().history("BTC-USD", 108000, 40)
    assert 0 < len(df) <= 40
    secs = (df.index - pd.Timestamp(0, tz="UTC")).total_seconds()
    epoch_aligned = secs % 108000 == 0
    assert epoch_aligned.all()
    assert (df.index < pd.Timestamp.now(tz="UTC").floor("108000s")).all()


def _fake_coinbase(monkeypatch, calls=None):
    """Serve made-up candles for any granularity/time window, like Coinbase's candle endpoint."""
    import urllib.parse as up

    def fake_get(url, headers=None, timeout=10.0):
        q = dict(up.parse_qsl(up.urlparse(url).query))
        if calls is not None:
            calls.append(int(q["granularity"]))
        g = int(q["granularity"])
        start = pd.Timestamp(q["start"]).ceil(f"{g}s")
        end = pd.Timestamp(q["end"])
        times = pd.date_range(start, end, freq=f"{g}s", inclusive="left")[-300:]
        rows = []
        for t in times[::-1]:  # newest first, like Coinbase
            p = 100 + (t.timestamp() / 3600) % 24
            rows.append([int(t.timestamp()), p - 1, p + 1, p, p, 1.0])
        return rows

    monkeypatch.setattr(feeds, "_http_get_json", fake_get)
    monkeypatch.setattr(feeds.time, "sleep", lambda s: None)


def test_long_warmup_on_short_interval_loads_instantly(monkeypatch):
    """A 50-day average with 1-minute decisions needs 72,000 bars: filled from coarser candles."""
    calls = []
    _fake_coinbase(monkeypatch, calls)
    h = CoinbaseFeed().history("BTC-USD", 60, 72_010)
    assert len(h) == 72_010 and len(calls) <= 25
    assert (h.index[1] - h.index[0]) == pd.Timedelta(minutes=1)
    assert h.index[-1] == pd.Timestamp.now(tz="UTC").floor("60s") - pd.Timedelta(minutes=1)


def test_seconds_interval_also_gets_history(monkeypatch):
    _fake_coinbase(monkeypatch)
    h = CoinbaseFeed().history("DOGE-USD", 30, 500)
    assert len(h) == 500 and (h.index[1] - h.index[0]) == pd.Timedelta(seconds=30)


def test_sub_minute_interval_warms_up_from_live_prices(tmp_path):
    cfg = Config()
    settings = PaperSettings(symbol="DOGE-USD", interval_seconds=30, history_bars=200)

    class NoHistory(ReplayFeed):
        def history(self, symbol, bar_seconds, bars):
            super().history(symbol, bar_seconds, bars)
            return feeds._empty_history()

    t = PaperTrader(cfg, settings, NoHistory(bar_seconds=30, symbol="DOGE-USD", live_bars=200),
                    make_strategy("ma_crossover", {"fast": 5, "slow": 20}), tmp_path, reset=True,
                    log=lambda m: None)
    t.run(max_ticks=60)
    assert len(t.history) < t.bars_needed and not t.ex.fills  # still collecting prices
    t2 = PaperTrader(cfg, settings, NoHistory(bar_seconds=30, symbol="DOGE-USD", live_bars=200),
                     make_strategy("ma_crossover", {"fast": 5, "slow": 20}), tmp_path, reset=True,
                     log=lambda m: None)
    t2.run()
    assert t2.status == "Stopped" and len(t2.history) > 21


def test_demo_market_has_one_price_per_minute():
    f = ReplayFeed(bar_seconds=900, symbol="ETH-USD", warmup_bars=60, live_bars=20)
    hist = f.history("ETH-USD", 900, 60)
    assert len(hist) == 60 and (hist.index[1] - hist.index[0]) == pd.Timedelta(minutes=15)
    q1, q2 = f.quote("ETH-USD"), f.quote("ETH-USD")
    assert q2.ts - q1.ts == pd.Timedelta(minutes=1)
    assert q1.ts.floor("900s") == hist.index[-1] + pd.Timedelta(minutes=15)  # live picks up right after history
    week = f.range_history("ETH-USD", "1W", upto=q2.ts)
    assert week.index[-1] <= q2.ts and (week.index[1] - week.index[0]) == pd.Timedelta(minutes=1)


def test_coins_vs_holding(tmp_path):
    t = _trader(tmp_path, reset=True)
    t.run()
    snap = t.snapshot()
    c, q = snap["coins"], snap["quote"]
    assert c["held_coins"] == pytest.approx(t.ex.starting_balance / t.start_ask)
    expected = t.ex.base_balance + t.ex.quote_balance / q["ask"]
    assert c["wallet_coins"] == pytest.approx(expected)
    # same story told two ways: coin gain matches dollar result relative to holding (up to the spread)
    rel = (1 + snap["wallet"]["pnl_pct"]) / (1 + snap["wallet"]["buy_hold_pct"]) - 1
    assert c["gain_pct"] == pytest.approx(rel, abs=0.01)


def test_locked_wallet_file_does_not_crash(tmp_path, monkeypatch):
    """Windows antivirus/indexers can lock state.json for a moment: retry, never crash."""
    import pathlib
    real_replace = pathlib.Path.replace
    calls = {"n": 0}

    def flaky_replace(self, target):
        calls["n"] += 1
        if calls["n"] % 3 != 0:  # fail 2 of every 3 attempts
            raise PermissionError(5, "Access is denied")
        return real_replace(self, target)

    monkeypatch.setattr(pathlib.Path, "replace", flaky_replace)
    t = _trader(tmp_path, reset=True)
    t.run()  # would raise PermissionError before the fix
    assert (tmp_path / "state.json").exists() and calls["n"] > 3


def test_wallet_file_locked_for_good_still_runs(tmp_path, monkeypatch):
    import pathlib
    monkeypatch.setattr(pathlib.Path, "replace", lambda self, target: (_ for _ in ()).throw(PermissionError(5, "denied")))
    monkeypatch.setattr("tradebot.live.paper.time.sleep", lambda s: None)
    t = _trader(tmp_path, reset=True)
    t.run(max_ticks=400)
    assert any("couldn't save" in line for line in t.log_lines)


def test_demo_runs_write_nothing_to_disk(tmp_path):
    cfg = Config()
    settings = PaperSettings(symbol="BTC-USD", interval_seconds=60, history_bars=100)
    t = PaperTrader(cfg, settings, ReplayFeed(bar_seconds=60, seed=1, warmup_bars=100, live_bars=500),
                    make_strategy("dip_scalper", {"lookback": 60}), tmp_path / "demo", reset=True,
                    log=lambda m: None, persist=False)
    t.run()
    assert not (tmp_path / "demo").exists()
    assert t.snapshot()["wallet"]["total"] > 0


def test_live_eth_watches_btc_for_market_signal(tmp_path, monkeypatch):
    """ETH on a live feed loads BTC history at start and adds BTC's live price at each decision."""
    _fake_coinbase(monkeypatch)
    from tradebot.presets import preset_params
    requested = []

    class Feed(CoinbaseFeed):
        realtime = False
        n = 0

        def quote(self, symbol):
            requested.append(symbol)
            self.n += 1
            if self.n > 40:
                raise feeds.FeedFinished()
            t = pd.Timestamp("2026-11-16 10:00", tz="UTC") + pd.Timedelta(seconds=30 * self.n)
            return feeds.Quote(t, 99.9, 100.1, 100.0)

    settings = PaperSettings(symbol="ETH-USD", interval_seconds=60, history_bars=100)
    st = make_strategy("trend_team", preset_params("trend_team", 60))
    t = PaperTrader(Config(), settings, Feed(), st, tmp_path, reset=True, log=lambda m: None)
    t.run()
    assert t.market is not None and len(t.market) > 1000
    assert "BTC-USD" in requested and "ETH-USD" in requested
    assert any("also watching BTC" in line for line in t.log_lines)


def test_warmup_falls_back_to_bundled_history(tmp_path, monkeypatch):
    """If Coinbase has no past prices for a coin (e.g. BNB), use the history bundled in data/."""
    from tradebot.presets import preset_params

    class NoHistoryFeed(CoinbaseFeed):
        realtime = False
        n = 0

        def history(self, symbol, bar_seconds, bars):
            raise feeds.FeedError("HTTP 404: NotFound")

        def quote(self, symbol):
            self.n += 1
            if self.n > 3:
                raise feeds.FeedFinished()
            return feeds.Quote(pd.Timestamp.now(tz="UTC"), 589.0, 591.0, 590.0)

    monkeypatch.setattr("tradebot.live.paper.threading.Event.wait", lambda self, t=None: False)
    settings = PaperSettings(symbol="BNB-USD", interval_seconds=86400)
    st = make_strategy("trend_team", preset_params("trend_team", 86400))
    t = PaperTrader(Config(), settings, NoHistoryFeed(), st, tmp_path, reset=True, log=lambda m: None)
    t.run()
    assert len(t.history) > st.warmup
    assert any("bundled price history" in line for line in t.log_lines)
