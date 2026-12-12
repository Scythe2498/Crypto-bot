"""Dashboard server: start a demo run over HTTP, watch it trade, stop it."""

import json
import sys
import threading
import time
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

import pandas as pd
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from tradebot.config import Config
from tradebot.web.server import BotRunner, make_handler


@pytest.fixture
def server(tmp_path):
    cfg = Config()
    cfg.paper.state_dir = str(tmp_path)
    runner = BotRunner(cfg, tmp_path)
    srv = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(runner))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_address[1]}", runner
    runner.stop()
    srv.shutdown()


def call(base, path, body=None):
    req = urllib.request.Request(base + path, method="POST" if body is not None else "GET",
                                 data=json.dumps(body).encode() if body is not None else None,
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read())


def test_page_served(server):
    base, _ = server
    with urllib.request.urlopen(base + "/") as r:
        assert b"Crypto Paper Trader" in r.read()


def test_demo_run_and_stop(server):
    base, runner = server
    code, st = call(base, "/api/start", {"coin": "ETH", "feed": "replay", "minutes": 5,
                                         "strategy": "buy_and_hold", "balance": 750, "speed": "max"})
    assert code == 200 and st["running"]
    for _ in range(100):
        _, st = call(base, "/api/state")
        if st["bot"] and st["bot"]["fills"]:
            break
        time.sleep(0.2)
    b = st["bot"]
    assert b["coin"] == "ETH" and b["interval"] == "5m" and b["wallet"]["start"] == 750
    assert b["fills"] and b["quote"] and b["coins"]
    for rng in ("LIVE", "1D", "1W", "ALL"):
        _, c = call(base, f"/api/chart?coin=ETH&feed=replay&range={rng}")
        assert c["points"], rng
    _, c = call(base, "/api/chart?coin=ETH&feed=replay&range=LIVE")
    assert len(c["bid"]) == len(c["ask"]) == len(c["points"]) and c["ask"][-1][1] > c["bid"][-1][1]
    _, c = call(base, "/api/chart?coin=ETH&feed=replay&range=1D")
    span = pd.Timestamp(c["points"][-1][0]) - pd.Timestamp(c["points"][0][0])
    assert span <= pd.Timedelta(days=1)
    code, st = call(base, "/api/start", {"coin": "BTC", "feed": "replay", "hours": 1})
    assert code == 400 and "Already running" in st["error"]
    _, st = call(base, "/api/stop", {})
    assert not st["running"]


@pytest.mark.parametrize("body,msg", [
    ({"coin": "BTC", "feed": "replay", "seconds": 5}, "at least 10 seconds"),
    ({"coin": "FOO", "feed": "replay", "hours": 1}, "Unsupported coin"),
    ({"coin": "BTC", "feed": "replay", "hours": -1}, "negative"),
    ({"coin": "BTC", "feed": "replay", "hours": 1, "balance": 5}, "at least $20"),
])
def test_bad_settings_rejected(server, body, msg):
    base, _ = server
    code, st = call(base, "/api/start", body)
    assert code == 400 and msg in st["error"]


def test_cross_site_requests_blocked(server):
    base, _ = server
    req = urllib.request.Request(base + "/api/stop", method="POST", data=b"{}",
                                 headers={"Origin": "https://evil.example"})
    with pytest.raises(urllib.error.HTTPError) as e:
        urllib.request.urlopen(req)
    assert e.value.code == 403


def test_robinhood_key_setup(server, tmp_path, monkeypatch):
    from tradebot.live import credentials, feeds

    monkeypatch.setattr(credentials, "ENV_FILE", tmp_path / ".env")
    base, _ = server
    _, st = call(base, "/api/rh")
    assert not st["has_key_pair"]

    code, st = call(base, "/api/rh/save", {"api_key": "rh-api-abc"})
    assert code == 400 and "key pair first" in st["error"]

    _, st = call(base, "/api/rh/generate", {})
    pub = st["public_key"]
    assert st["has_key_pair"] and len(pub) == 44 and not st["has_api_key"]
    code, st = call(base, "/api/rh/generate", {})
    assert code == 400  # won't silently replace an existing pair

    code, st = call(base, "/api/rh/save", {"api_key": "has spaces in it"})
    assert code == 400
    _, st = call(base, "/api/rh/save", {"api_key": "  rh-api-00000000-0000-0000-0000-00000000abcd "})
    assert st["has_api_key"] and st["api_key_masked"].endswith("abcd") and "warning" not in st
    _, st = call(base, "/api/rh/save", {"api_key": "not-a-robinhood-key-12345"})
    assert "warning" in st

    env = (tmp_path / ".env").read_text()
    assert f"RH_PUBLIC_KEY={pub}" in env and "RH_API_KEY=not-a-robinhood-key-12345" in env
    for path in ("/api/rh", "/api/state"):  # the private key is never sent to the browser
        _, st = call(base, path)
        priv = credentials.load_env()["RH_PRIVATE_KEY"]
        assert priv not in json.dumps(st)

    def fake_get(url, headers=None, timeout=10.0):
        assert headers["x-api-key"] == "not-a-robinhood-key-12345"
        return {"results": [{"price": "100", "bid_inclusive_of_sell_spread": "99",
                             "ask_inclusive_of_buy_spread": "101"}]}
    monkeypatch.setattr(feeds, "_http_get_json", fake_get)
    _, st = call(base, "/api/rh/test", {"coin": "DOGE"})
    assert st["ok"] and st["symbol"] == "DOGE-USD" and st["spread_pct"] == pytest.approx(0.02)

    seen = []

    def per_coin(url, headers=None, timeout=10.0):
        seen.append(url.split("symbol=")[1])
        return {"results": [{"price": "100", "bid_inclusive_of_sell_spread": "99",
                             "ask_inclusive_of_buy_spread": "101"}]}
    monkeypatch.setattr(feeds, "_http_get_json", per_coin)
    _, st = call(base, "/api/rh/test", {"coins": ["BTC", "ETH", "DOGE"]})  # checks each selected coin
    assert st["ok"] and seen == ["BTC-USD", "ETH-USD", "DOGE-USD"] and len(st["quotes"]) == 3
    seen.clear()
    _, st = call(base, "/api/rh/test", {"coin": "ALL"})  # 'ALL' = every coin
    assert st["ok"] and len(seen) == 9

    def bad_request(url, headers=None, timeout=10.0):
        raise feeds.FeedError('HTTP 400: {"type":"validation_error"}')
    monkeypatch.setattr(feeds, "_http_get_json", bad_request)
    _, st = call(base, "/api/rh/test", {"coin": "BTC"})
    assert not st["ok"] and st["error"].startswith("Robinhood answered with an error")

    def offline(url, headers=None, timeout=10.0):
        raise feeds.FeedError("<urlopen error no network>")
    monkeypatch.setattr(feeds, "_http_get_json", offline)
    _, st = call(base, "/api/rh/test", {})
    assert not st["ok"] and "Couldn't reach Robinhood" in st["error"]


def test_chart_history_for_live_feeds(server, monkeypatch):
    """1D/1W/... come from Coinbase candles at the right detail; bad ranges are rejected."""
    from tradebot.live import feeds
    feeds.CoinbaseFeed._range_cache.clear()
    seen = []

    def fake_get(url, headers=None, timeout=10.0):
        seen.append(url)
        g = int(url.split("granularity=")[1].split("&")[0])
        end = pd.Timestamp.now(tz="UTC").floor(f"{g}s")
        return [[int((end - pd.Timedelta(seconds=g * k)).timestamp()), 1, 3, 2, 2 + k % 5 * 0.01, 1] for k in range(300)]

    monkeypatch.setattr(feeds, "_http_get_json", fake_get)
    monkeypatch.setattr(feeds.time, "sleep", lambda s: None)
    base, _ = server
    _, c = call(base, "/api/chart?coin=BTC&feed=coinbase&range=1W")
    assert "granularity=3600" in seen[-1] and c["points"] and "Coinbase" in c["source"]
    n = len(seen)
    call(base, "/api/chart?coin=BTC&feed=coinbase&range=1W")
    assert len(seen) == n  # cached
    _, c = call(base, "/api/chart?coin=BTC&feed=coinbase&range=1D")
    assert "granularity=300" in seen[-1]
    code, c = call(base, "/api/chart?coin=BTC&feed=coinbase&range=5Y")
    assert code == 400


def _wait(base):
    for _ in range(100):
        _, st = call(base, "/api/state")
        if not st["running"]:
            return st
        time.sleep(0.1)
    raise AssertionError("test didn't finish")


def test_past_price_test_hourly_and_up(server, monkeypatch):
    from tradebot import pastdata
    monkeypatch.setattr(pastdata, "hourly_history",
                        lambda coin, top_up=True: pastdata.load_csv(pastdata.DATA_DIR / f"{coin}_USD_1h.csv.gz"))
    base, _ = server
    code, st = call(base, "/api/start", {"coin": "DOGE", "feed": "past", "hours": 4, "strategy": "trend_filter",
                                         "balance": 500, "period": "1Y", "cost": 1.9})
    assert code == 200
    st = _wait(base)
    b = st["bot"]
    assert st["error"] is None and b["status"].startswith("Test finished")
    span = pd.Timestamp(b["now"]) - pd.Timestamp(b["started_at"])
    assert pd.Timedelta(days=360) < span < pd.Timedelta(days=370)
    assert b["wallet"]["start"] == 500 and b["past"]["trades"] >= 1 and b["fills"]
    for rng in ("1W", "1M", "ALL"):
        _, c = call(base, f"/api/chart?coin=DOGE&feed=past&range={rng}")
        assert c["points"], rng
    _, c = call(base, "/api/chart?coin=DOGE&feed=past&range=ALL")
    assert c["fills"] and pd.Timestamp(c["points"][0][0]) >= pd.Timestamp(b["started_at"])


def test_past_price_test_seconds_explains_limit(server):
    base, _ = server
    call(base, "/api/start", {"coin": "BTC", "feed": "past", "strategy": "trend_filter", "cost": 1.9,
                              "seconds": 30, "period": "1W"})
    st = _wait(base)
    assert "1-minute detail" in (st["error"] or "")


def test_past_price_test_minute_history_offline(server, monkeypatch):
    """1-minute decisions over months use the bundled minute history: no internet needed."""
    from tradebot import pastdata
    real = pastdata.minute_history
    monkeypatch.setattr(pastdata, "minute_history", lambda coin, top_up=True: real(coin, top_up=False))
    pastdata._minute_cache.clear()
    base, _ = server
    call(base, "/api/start", {"coin": "DOGE", "feed": "past", "strategy": "ma_crossover", "cost": 0.2,
                              "minutes": 1, "period": "3M", "balance": 1000})
    st = _wait(base)
    assert st["error"] is None, st["error"]
    b = st["bot"]
    span = pd.Timestamp(b["now"]) - pd.Timestamp(b["started_at"])
    assert pd.Timedelta(days=90) < span < pd.Timedelta(days=92) and b["past"]["trades"] >= 0


def test_all_three_coins_past(server, monkeypatch):
    from tradebot import pastdata
    monkeypatch.setattr(pastdata, "hourly_history",
                        lambda coin, top_up=True: pastdata.load_csv(pastdata.DATA_DIR / f"{coin}_USD_1h.csv.gz"))
    base, _ = server
    call(base, "/api/start", {"coins": ["BTC", "ETH", "DOGE"], "feed": "past", "hours": 4, "strategy": "trend_filter",
                              "balance": 900, "period": "1Y", "cost": 1.9})
    st = _wait(base)
    b = st["bot"]
    assert st["error"] is None and b["coin"] == "ALL" and len(b["per_coin"]) == 3
    assert [r["start"] for r in b["per_coin"]] == [300, 300, 300]
    assert b["wallet"]["start"] == pytest.approx(900)
    assert b["wallet"]["total"] == pytest.approx(sum(r["total"] for r in b["per_coin"]))
    assert {f["coin"] for f in b["fills"]} == {"BTC", "ETH", "DOGE"}
    assert b["equity"] and b["past"]["trades"] > 0
    for coin in ("BTC", "ETH", "DOGE"):  # each coin has its own chart
        _, c = call(base, f"/api/chart?coin={coin}&feed=past&range=ALL")
        assert c["points"] and c["fills"]


def test_all_three_coins_demo(server):
    base, _ = server
    call(base, "/api/start", {"coins": ["BTC", "ETH", "DOGE"], "feed": "replay", "minutes": 1, "strategy": "trend_team",
                              "balance": 600, "speed": "max"})
    for _ in range(100):
        _, st = call(base, "/api/state")
        b = st["bot"]
        if b and all(r["total"] for r in b["per_coin"]):
            break
        time.sleep(0.2)
    assert st["running"] and len(b["per_coin"]) == 3 and b["wallet"]["start"] == pytest.approx(600)
    call(base, "/api/stop", {})
    _, st = call(base, "/api/state")
    assert not st["running"]


def test_removed_strategies_are_rejected(server):
    base, _ = server
    for name in ("combined", "dip_scalper", "rsi_reversion", "swing"):
        code, st = call(base, "/api/start", {"coin": "BTC", "feed": "past", "strategy": name, "days": 1})
        assert code == 400 and "Unknown strategy" in st["error"]


def test_trend_team_past_all_three(server, monkeypatch):
    from tradebot import pastdata
    monkeypatch.setattr(pastdata, "hourly_history",
                        lambda coin, top_up=True: pastdata.load_csv(pastdata.DATA_DIR / f"{coin}_USD_1h.csv.gz"))
    base, _ = server
    call(base, "/api/start", {"coins": ["BTC", "ETH", "DOGE"], "feed": "past", "days": 1, "strategy": "trend_team",
                              "balance": 1000, "period": "2Y", "cost": 1.9})
    st = _wait(base)
    assert st["error"] is None and st["bot"]["strategy"] == "trend_team" and len(st["bot"]["per_coin"]) == 3



def test_coin_list_and_any_combination(server, monkeypatch):
    from tradebot import pastdata
    monkeypatch.setattr(pastdata, "hourly_history",
                        lambda coin, top_up=True: pastdata.load_csv(pastdata.DATA_DIR / f"{coin}_USD_1h.csv.gz"))
    base, _ = server
    with urllib.request.urlopen(base + "/api/coins") as r:
        coins = json.loads(r.read())
    assert [c["coin"] for c in coins] == ["BTC", "ETH", "DOGE", "SOL", "XRP", "ADA", "BCH", "ZEC", "BNB"]
    call(base, "/api/start", {"coins": ["SOL", "XRP"], "feed": "past", "days": 1, "strategy": "trend_team",
                              "balance": 1000, "period": "1Y", "cost": 1.9})
    st = _wait(base)
    assert st["error"] is None and [r["coin"] for r in st["bot"]["per_coin"]] == ["SOL", "XRP"]
    assert [r["start"] for r in st["bot"]["per_coin"]] == [500, 500]
    call(base, "/api/start", {"coins": ["ZEC"], "feed": "past", "days": 1, "strategy": "trend_team",
                              "balance": 1000, "period": "1Y", "cost": 1.9})
    st = _wait(base)
    assert st["error"] is None and st["bot"]["coin"] == "ZEC" and not st["bot"].get("per_coin")
    code, st = call(base, "/api/start", {"coins": [], "coin": "FOO", "feed": "past", "days": 1})
    assert code == 400
