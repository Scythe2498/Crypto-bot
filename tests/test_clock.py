"""Robinhood refuses requests whose timestamp is off by more than ~30 s. The bot must correct for a
drifting computer clock by itself, and a refused key must not stop a bot (it retries)."""

import json
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from tradebot.live import accounts, feeds
from tradebot.live.accounts import RobinhoodAccount
from tradebot.live.credentials import generate_keypair
from tradebot.live.feeds import AccessDenied, ClockOff, FeedError, RobinhoodFeed

SKEW = 120.0   # the "server" clock runs two minutes ahead of this computer


class FakeRobinhood(BaseHTTPRequestHandler):
    refuse_key = False
    send_date = True

    def log_message(self, *a):
        pass

    def date_time_string(self, timestamp=None):
        return super().date_time_string(time.time() + SKEW)

    def _reply(self, code, payload):
        body = json.dumps(payload).encode()
        self.send_response_only(code)
        self.send_header("Server", "fake")
        if self.send_date:
            self.send_header("Date", self.date_time_string())
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _check(self):
        if self.refuse_key:
            self._reply(401, {"errors": [{"detail": "Invalid API key"}]})
            return False
        ts = float(self.headers.get("x-timestamp", 0))
        if abs(ts - (time.time() + SKEW)) > 30:
            self._reply(401, {"type": "client_error", "errors": [{"detail": "Timestamp is invalid."}]})
            return False
        return True

    def do_GET(self):
        if not self._check():
            return
        if "best_bid_ask" in self.path:
            self._reply(200, {"results": [{"symbol": "BTC-USD", "price": "100", "bid_inclusive_of_sell_spread": "99",
                                           "ask_inclusive_of_buy_spread": "101"}]})
        elif "/trading/accounts/" in self.path:
            self._reply(200, {"account_number": "1", "buying_power": "75.00"})
        elif "/trading/holdings/" in self.path:
            self._reply(200, {"results": [], "next": None})
        else:
            self._reply(404, {})


@pytest.fixture
def server(monkeypatch):
    feeds.CLOCK["offset"] = 0.0
    FakeRobinhood.refuse_key, FakeRobinhood.send_date = False, True
    srv = ThreadingHTTPServer(("127.0.0.1", 0), FakeRobinhood)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    monkeypatch.setattr(RobinhoodFeed, "BASE", base)
    monkeypatch.setattr(RobinhoodAccount, "BASE", base)
    yield base
    srv.shutdown()
    feeds.CLOCK["offset"] = 0.0


def test_price_check_corrects_a_drifting_clock(server):
    priv, _ = generate_keypair()
    feed = RobinhoodFeed("rh-api-test", priv)
    q = feed.quote("BTC-USD")                       # first try is refused, the retry works
    assert (q.bid, q.ask) == (99.0, 101.0)
    assert feeds.CLOCK["offset"] == pytest.approx(SKEW, abs=2)
    feed.quote("BTC-USD")                           # and later requests are right the first time


def test_account_reading_and_orders_share_the_correction(server):
    priv, _ = generate_keypair()
    acct = RobinhoodAccount("rh-api-test", priv)
    bal = acct.balance()
    assert bal.cash == 75.0
    assert feeds.CLOCK["offset"] == pytest.approx(SKEW, abs=2)


def test_without_robinhoods_clock_it_explains_and_retries_later(server):
    FakeRobinhood.send_date = False
    priv, _ = generate_keypair()
    with pytest.raises(ClockOff) as e:
        RobinhoodFeed("rh-api-test", priv).quote("BTC-USD")
    assert "clock is off" in str(e.value) and "Sync now" in str(e.value)
    assert isinstance(e.value, FeedError)            # temporary: the trader retries, the bot keeps running


def test_a_refused_key_is_temporary_not_fatal(server):
    FakeRobinhood.refuse_key = True
    priv, _ = generate_keypair()
    with pytest.raises(AccessDenied) as e:
        RobinhoodFeed("rh-api-test", priv).quote("BTC-USD")
    assert isinstance(e.value, FeedError) and "Access denied (401)" in str(e.value)


def test_trader_keeps_running_through_refusals(tmp_path):
    """A refused price check is logged and retried; the bot doesn't stop."""
    import pandas as pd
    from tradebot.config import Config
    from tradebot.live.feeds import Quote
    from tradebot.live.paper import PaperSettings, PaperTrader
    from tradebot.strategies import make_strategy

    class Flaky:
        name, realtime = "robinhood", True
        n = 0

        def history(self, symbol, bar_seconds, bars):
            idx = pd.date_range(end=pd.Timestamp.now(tz="UTC").floor("60s"), periods=5, freq="60s")
            return pd.DataFrame({"open": 1.0, "high": 1.0, "low": 1.0, "close": 1.0, "volume": 0.0}, index=idx)

        def quote(self, symbol):
            self.n += 1
            if self.n <= 2:
                raise ClockOff("Robinhood says this computer's clock is off.", None)
            return Quote(pd.Timestamp.now(tz="UTC"), 0.99, 1.01, 1.0)

    feed = Flaky()
    st = PaperSettings(symbol="BTC-USD", interval_seconds=60, starting_balance=100.0, poll_seconds=0.01)
    t = PaperTrader(Config(), st, feed, make_strategy("buy_and_hold", {}), tmp_path, log=lambda m: None, persist=False)
    stop = threading.Event()
    th = threading.Thread(target=t.run, kwargs={"stop_event": stop, "max_ticks": 2}, daemon=True)
    th.start()
    th.join(10)
    assert not th.is_alive() and feed.n >= 4
    assert any("clock is off" in line for line in t.log_lines)
