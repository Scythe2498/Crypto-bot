"""Scheduled bots, account reading, and the locked real-order path."""

import base64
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
from tradebot.live import accounts, credentials
from tradebot.live.accounts import (AccountBalance, CoinbaseAccount, ExchangeError, Holding, RealBroker,
                                    RealOrdersLocked, RobinhoodAccount)
from tradebot.live.credentials import generate_keypair
from tradebot.live.feeds import FeedError, Quote
from tradebot.live.paper import PaperSettings, PaperTrader
from tradebot.strategies import make_strategy
from tradebot.web import bots as botsmod
from tradebot.web.bots import BotManager
from tradebot.web.server import BotRunner, make_handler


# ------------------------------------------------------------------ the lock
def test_real_order_code_lives_in_one_place_and_ships_locked():
    for py in (ROOT / "tradebot").rglob("*.py"):
        if py.name == "accounts.py":
            continue
        text = py.read_text()
        assert "/trading/orders" not in text and "/brokerage/orders" not in text, py
        if 'method="POST"' in text or "method='POST'" in text:   # only to the dashboard on this computer
            assert "127.0.0.1" in text and "robinhood.com" not in text and "coinbase.com" not in text, py
    raw = (ROOT / "config.toml").read_text()
    assert "allow_real_orders = false" in raw
    assert accounts.real_orders_allowed(ROOT / "config.toml") is False


def _cfg_file(tmp_path, allow: bool, cap: float = 100.0) -> Path:
    p = tmp_path / "config.toml"
    p.write_text(f"[live]\nallow_real_orders = {'true' if allow else 'false'}\nmax_order_usd = {cap}\n")
    return p


class FakeExchangeAccount:
    """Pretends to be Robinhood/Coinbase: records orders and fills them at a fixed price."""

    name = "robinhood"

    def __init__(self, price=100.0, fee=0.0, fail=False):
        self.price, self.fee, self.fail = price, fee, fail
        self.orders = []

    def market_order(self, side, symbol, usd, qty, quote):
        if self.fail:
            raise ExchangeError("robinhood refused the key (403)")
        qty = qty if qty is not None else round(usd / self.price, 6)
        self.orders.append((side, symbol, usd, qty))
        return {"id": f"o{len(self.orders)}", "state": "open"}

    def order(self, oid):
        side, symbol, usd, qty = self.orders[int(oid[1:]) - 1]
        return {"id": oid, "state": "filled", "filled_asset_quantity": str(qty), "average_price": str(self.price)}

    parse_fill = staticmethod(RobinhoodAccount.parse_fill)


Q = Quote(pd.Timestamp("2026-11-17", tz="UTC"), 99.0, 101.0, 100.0)


def test_broker_refuses_while_locked(tmp_path):
    acct = FakeExchangeAccount()
    broker = RealBroker(acct, config_path=_cfg_file(tmp_path, False), sleep=lambda s: None)
    with pytest.raises(RealOrdersLocked):
        broker.buy("BTC-USD", 50, Q)
    with pytest.raises(RealOrdersLocked):
        broker.sell("BTC-USD", 0.1, Q)
    assert acct.orders == []   # nothing ever reached the exchange


def test_broker_caps_buys_but_not_sells(tmp_path):
    acct = FakeExchangeAccount()
    broker = RealBroker(acct, config_path=_cfg_file(tmp_path, True, cap=40), sleep=lambda s: None)
    with pytest.raises(ExchangeError, match="max_order_usd"):
        broker.buy("BTC-USD", 50, Q)
    assert acct.orders == []
    r = broker.sell("BTC-USD", 2.0, Q)
    assert (r.side, r.qty, r.price, r.status) == ("sell", 2.0, 100.0, "filled")


def _trader(tmp_path, broker):
    cfg = Config()
    s = make_strategy("buy_and_hold", {})
    st = PaperSettings(symbol="BTC-USD", interval_seconds=60, starting_balance=50.0)
    feed = type("F", (), {"name": "robinhood", "realtime": True})()
    return PaperTrader(cfg, st, feed, s, tmp_path / "w", log=lambda m: None, broker=broker)


def test_real_fill_is_booked_at_the_exchange_price(tmp_path):
    acct = FakeExchangeAccount(price=102.5)
    t = _trader(tmp_path, RealBroker(acct, config_path=_cfg_file(tmp_path, True), sleep=lambda s: None))
    done, ok = t._rebalance(1.0, Q)
    assert ok and "REAL order" in done[0]
    assert acct.orders[0][0] == "buy" and acct.orders[0][2] == pytest.approx(50.0)
    assert t.ex.base_balance == pytest.approx(round(50 / 102.5, 6))
    assert t.ex.fills[-1].price == 102.5
    done, ok = t._rebalance(0.0, Q)
    assert ok and acct.orders[-1][0] == "sell" and t.ex.base_balance == 0


def test_failed_real_order_books_nothing_and_retries(tmp_path):
    t = _trader(tmp_path, RealBroker(FakeExchangeAccount(fail=True), config_path=_cfg_file(tmp_path, True),
                                     sleep=lambda s: None))
    done, ok = t._rebalance(1.0, Q)
    assert not ok and "order failed" in done[0]
    assert t.ex.base_balance == 0 and t.ex.quote_balance == 50 and not t.ex.fills
    assert "403" in t.last_order_error
    assert any("NOT done" in line for line in t.log_lines)


def test_locked_broker_inside_trader_spends_nothing(tmp_path):
    t = _trader(tmp_path, RealBroker(FakeExchangeAccount(), config_path=_cfg_file(tmp_path, False),
                                     sleep=lambda s: None))
    done, ok = t._rebalance(1.0, Q)
    assert not ok and "locked" in t.last_order_error and t.ex.quote_balance == 50


# ------------------------------------------------------------ account readers
def test_robinhood_account_and_order_requests(monkeypatch):
    priv, _ = generate_keypair()
    acct = RobinhoodAccount("rh-api-test", priv)
    calls = []

    def fake_request(method, url, headers, body="", timeout=15.0):
        calls.append((method, url, body))
        path = url.split("trading.robinhood.com")[1]
        if path.startswith("/api/v1/crypto/trading/accounts/"):
            return {"account_number": "1", "buying_power": "250.50", "buying_power_currency": "USD"}
        if path.startswith("/api/v1/crypto/trading/holdings/"):
            return {"next": None, "results": [{"asset_code": "DOGE", "total_quantity": "1000"},
                                              {"asset_code": "BTC", "total_quantity": "0"}]}
        if path.startswith("/api/v1/crypto/trading/trading_pairs/"):
            return {"results": [{"symbol": "DOGE-USD", "asset_increment": "0.01", "min_order_size": "1"}]}
        if path == "/api/v1/crypto/trading/orders/":
            return {"id": "abc", "state": "open"}
        raise AssertionError(path)

    monkeypatch.setattr(accounts, "_request", fake_request)
    monkeypatch.setattr(acct.prices, "quote", lambda s: Quote(pd.Timestamp.now(tz="UTC"), 0.2, 0.21, 0.205))
    bal = acct.balance()
    assert bal.cash == 250.5 and [(h.coin, h.qty) for h in bal.holdings] == [("DOGE", 1000.0)]
    assert bal.total == pytest.approx(250.5 + 200)
    acct.market_order("buy", "DOGE-USD", 10.0, None, Quote(pd.Timestamp.now(tz="UTC"), 0.2, 0.3, 0.25))
    method, url, body = calls[-1]
    sent = json.loads(body)
    assert method == "POST" and sent["type"] == "market" and sent["side"] == "buy"
    assert sent["market_order_config"]["asset_quantity"] == "33.33"   # $10 / $0.30, floored to 0.01
    with pytest.raises(ExchangeError, match="Blocked"):
        acct._call("GET", "/api/v2/anything/")
    with pytest.raises(ExchangeError, match="Blocked"):
        acct._call("POST", "/api/v1/crypto/trading/orders/cancel/")


def _ec_key():
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    k = ec.generate_private_key(ec.SECP256R1())
    pem = k.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.TraditionalOpenSSL,
                          serialization.NoEncryption()).decode()
    return k, pem


def test_coinbase_jwt_is_valid_es256():
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import ec, utils
    k, pem = _ec_key()
    a = CoinbaseAccount("organizations/o/apiKeys/k", pem)
    token = a.jwt("GET", "/api/v3/brokerage/accounts?limit=250", now=1_800_000_000)
    h, p, sig = token.split(".")
    unb64 = lambda x: base64.urlsafe_b64decode(x + "=" * (-len(x) % 4))  # noqa: E731
    header, payload, raw = json.loads(unb64(h)), json.loads(unb64(p)), unb64(sig)
    assert header["alg"] == "ES256" and header["kid"] == "organizations/o/apiKeys/k"
    assert payload["uri"] == "GET api.coinbase.com/api/v3/brokerage/accounts"
    assert payload["exp"] - payload["nbf"] == 120 and payload["iss"] == "cdp"
    der = utils.encode_dss_signature(int.from_bytes(raw[:32], "big"), int.from_bytes(raw[32:], "big"))
    k.public_key().verify(der, f"{h}.{p}".encode(), ec.ECDSA(hashes.SHA256()))   # raises if invalid


def test_coinbase_balance(monkeypatch):
    _, pem = _ec_key()
    a = CoinbaseAccount("organizations/o/apiKeys/k", pem)

    def fake_request(method, url, headers, body="", timeout=15.0):
        assert headers["Authorization"].startswith("Bearer ")
        if "/key_permissions" in url:
            return {"can_view": True, "can_trade": False}
        return {"accounts": [
            {"currency": "USD", "available_balance": {"value": "40.25"}, "hold": {"value": "0"}},
            {"currency": "USDC", "available_balance": {"value": "9.75"}, "hold": {"value": "0"}},
            {"currency": "ETH", "available_balance": {"value": "0.5"}, "hold": {"value": "0.1"}},
            {"currency": "SOL", "available_balance": {"value": "0"}, "hold": {"value": "0"}}],
            "has_next": False, "cursor": ""}

    monkeypatch.setattr(accounts, "_request", fake_request)
    monkeypatch.setattr(a.prices, "quote", lambda s: Quote(pd.Timestamp.now(tz="UTC"), 3000, 3010, 3005))
    bal = a.balance()
    assert bal.cash == 50.0 and [(h.coin, h.qty) for h in bal.holdings] == [("ETH", pytest.approx(0.6))]
    assert bal.total == pytest.approx(50 + 0.6 * 3000) and bal.can_trade is False


# ------------------------------------------------------------- credentials
def test_env_keeps_every_key(tmp_path):
    env = tmp_path / ".env"
    priv, pub = generate_keypair()
    credentials.write_env(priv, pub, api_key="rh-api-1", path=env)
    _, pem = _ec_key()
    blob = json.dumps({"name": "organizations/o/apiKeys/k", "privateKey": pem})
    assert credentials.save_coinbase_key(blob, path=env) == "organizations/o/apiKeys/k"
    credentials.save_api_key("rh-api-2", path=env)        # saving Robinhood must not wipe Coinbase
    vals = credentials.load_env(env)
    assert vals["RH_API_KEY"] == "rh-api-2" and vals["CB_API_KEY_NAME"] == "organizations/o/apiKeys/k"
    name, secret = credentials.coinbase_credentials(env)
    assert secret.strip() == pem.strip()
    with pytest.raises(ValueError, match="ECDSA"):
        credentials.save_coinbase_key(json.dumps({"name": "x", "privateKey": "abc"}), path=env)


# --------------------------------------------------------------- bot manager
class FakeFeed:
    realtime = True

    def __init__(self, name):
        self.name = name
        self.n = 0

    def history(self, symbol, bar_seconds, bars):
        idx = pd.date_range(end=pd.Timestamp.now(tz="UTC").floor("60s") - pd.Timedelta(minutes=1),
                            periods=bars, freq=f"{bar_seconds}s", name="timestamp")
        return pd.DataFrame({"open": 100.0, "high": 101.0, "low": 99.0, "close": 100.0, "volume": 0.0}, index=idx)

    def quote(self, symbol):
        self.n += 1
        return Quote(pd.Timestamp.now(tz="UTC"), 99.5, 100.5, 100.0)


class FakeReader:
    def __init__(self, ex):
        self.ex = ex

    def balance(self):
        return AccountBalance(self.ex, 500.0, [Holding("BTC", 0.01, 90000, 900)], pd.Timestamp.now(tz="UTC").isoformat())


@pytest.fixture
def manager(tmp_path, monkeypatch):
    monkeypatch.setattr(botsmod, "connected", lambda ex: True)
    monkeypatch.setattr(botsmod, "make_feed", lambda name, secs, symbol: FakeFeed(name))
    cfg = Config()
    m = BotManager(cfg, tmp_path, accounts=botsmod.AccountCache(reader=FakeReader))
    yield m
    m.stop_all()


def test_create_edit_and_lock_rules(manager):
    bot = manager.create()
    sp = bot.spec
    assert sp.name == "Bot 1" and sp.coins == ["BTC"] and not sp.real and sp.amount == 0
    manager.update(sp.id, {"name": "  My   DOGE bot ", "coins": ["DOGE", "ETH"], "minutes": 5, "days": 0,
                           "amount": 300, "exchange": "coinbase", "strategy": "trend_team"})
    sp = manager.get(sp.id).spec
    assert (sp.name, sp.coins, sp.interval_seconds, sp.amount, sp.exchange) == ("My DOGE bot", ["DOGE", "ETH"], 300, 300.0, "coinbase")
    with pytest.raises(ValueError, match="once a minute"):
        manager.update(sp.id, {"days": 0, "minutes": 0, "seconds": 30})
    with pytest.raises(ValueError, match="locked"):
        manager.update(sp.id, {"real": True, "confirm": "REAL"})   # config.toml defaults to locked
    assert json.loads((bot.folder / "bot.json").read_text())["name"] == "My DOGE bot"
    manager2 = BotManager(Config(), bot.folder.parent.parent)       # settings survive a restart
    assert manager2.get(sp.id).spec.coins == ["DOGE", "ETH"]


def test_start_runs_in_background_and_resumes(manager, tmp_path):
    bot = manager.create({"coins": ["BTC"], "strategy": "buy_and_hold", "days": 0, "minutes": 1, "amount": 100})
    manager.update(bot.spec.id, {"amount": 10})
    with pytest.raises(ValueError, match="at least"):
        manager.start(bot.spec.id)
    manager.update(bot.spec.id, {"amount": 100})
    manager.start(bot.spec.id)
    assert bot.running and bot.spec.enabled
    for _ in range(50):
        if bot.traders["BTC"].status == "Running":
            break
        time.sleep(0.1)
    st = manager.state(bot.spec.id)
    assert st["running"] and st["bot"]["wallet"]["start"] == 100 and not st["bot"]["real"]
    with pytest.raises(ValueError, match="Stop the bot"):
        manager.update(bot.spec.id, {"coins": ["ETH"]})
    manager.update(bot.spec.id, {"name": "renamed while running"})   # renaming is fine
    # pretend it traded, then restart the whole app: the bot starts again by itself
    t = bot.traders["BTC"]
    with t.lock:
        t._rebalance(1.0, Quote(pd.Timestamp.now(tz="UTC"), 99.5, 100.5, 100.0))
        t.save()
    manager.stop_all()
    bot.spec.enabled = True
    bot.save_spec()
    m2 = BotManager(Config(), tmp_path, accounts=manager.accounts)
    m2.autostart(log=lambda m: None)
    b2 = m2.get(bot.spec.id)
    assert b2.running and b2.traders["BTC"].ex.in_position and len(b2.traders["BTC"].fill_log) == 1
    for _ in range(50):
        lines = list(b2.traders["BTC"].log_lines)
        if any("Resuming" in line for line in lines):
            break
        time.sleep(0.1)
    assert any("New simulated wallet" in line for line in lines)        # the log from before the restart
    assert any("Resuming saved simulated wallet" in line for line in lines)
    m2.stop(bot.spec.id)
    assert not b2.spec.enabled
    m3 = BotManager(Config(), tmp_path, accounts=manager.accounts)   # stopped bots still show their wallet
    st = m3.state(bot.spec.id)
    assert not st["running"] and st["has_wallet"] and st["bot"]["n_fills"] == 1


def test_changing_settings_needs_fresh_wallet(manager):
    bot = manager.create({"coins": ["BTC"], "amount": 100, "days": 0, "minutes": 1})
    manager.start(bot.spec.id)
    time.sleep(0.3)
    manager.stop(bot.spec.id)
    assert bot.has_wallet()
    with pytest.raises(ValueError, match="FRESH_NEEDED"):
        manager.update(bot.spec.id, {"strategy": "breakout"})
    with pytest.raises(ValueError, match="FRESH_NEEDED"):
        manager.update(bot.spec.id, {"amount": 200})
    manager.update(bot.spec.id, {"strategy": "breakout", "fresh": True})
    assert not bot.has_wallet() and bot.spec.strategy == "breakout"
    manager.delete(bot.spec.id)
    assert not bot.folder.exists() and bot.spec.id not in manager.bots


def test_real_bot_checks_cash_and_unlock(manager, monkeypatch):
    bot = manager.create({"coins": ["BTC"], "amount": 100})
    monkeypatch.setattr(botsmod, "real_orders_allowed", lambda: True)
    with pytest.raises(ValueError, match="Type REAL"):
        manager.update(bot.spec.id, {"real": True})
    manager.update(bot.spec.id, {"real": True, "confirm": "real", "amount": 600})
    assert bot.spec.real
    monkeypatch.setattr(botsmod, "account_for", lambda ex: FakeExchangeAccount())
    with pytest.raises(ValueError, match="Not enough cash"):
        manager.start(bot.spec.id)                       # the fake account has $500 cash
    monkeypatch.setattr(botsmod, "real_orders_allowed", lambda: False)
    manager.update(bot.spec.id, {"amount": 400})
    with pytest.raises(ValueError, match="locked"):
        manager.start(bot.spec.id)                       # re-locked: a real bot can't start


# ------------------------------------------------------------------ server
@pytest.fixture
def server(tmp_path, manager):
    cfg = Config()
    cfg.paper.state_dir = str(tmp_path)
    runner = BotRunner(cfg, tmp_path)
    srv = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(runner, manager=manager))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_address[1]}"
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


def test_bot_routes(server):
    code, st = call(server, "/api/bots/new", {})
    assert code == 200 and st["spec"]["name"] == "Bot 1" and len(st["tabs"]) == 1
    bid = st["spec"]["id"]
    code, st = call(server, f"/api/bots/{bid}/save", {"name": "Night shift", "amount": 50, "days": 0, "hours": 1})
    assert code == 200 and st["spec"]["name"] == "Night shift" and st["tabs"][0]["name"] == "Night shift"
    code, st = call(server, f"/api/bots/{bid}/start", {})
    assert code == 200 and st["running"]
    code, st = call(server, "/api/state")
    assert st["tabs"][0]["running"]
    code, st = call(server, f"/api/bots/{bid}/stop", {})
    assert code == 200 and not st["running"]
    code, acct = call(server, "/api/account?exchange=robinhood&refresh=1")
    assert code == 200
    time.sleep(0.3)
    code, acct = call(server, "/api/account?exchange=robinhood")
    assert acct["cash"] == 500 and acct["total"] == 1400
    code, info = call(server, "/api/system")
    assert info["real_unlocked"] is False and "autostart" in info
    code, ping = call(server, "/api/ping")
    assert ping["app"] == "CryptoPaperTrader"
    code, r = call(server, f"/api/bots/{bid}/delete", {})
    assert code == 200 and r["tabs"] == []
    code, r = call(server, f"/api/bots/{bid}")
    assert code == 404
    code, r = call(server, "/api/shutdown", {})
    assert code == 400            # only the background dashboard can be shut down from the page


def test_replacing_robinhood_key_needs_typed_confirmation(server, monkeypatch, tmp_path):
    env = tmp_path / ".env"
    monkeypatch.setattr(credentials, "ENV_FILE", env)
    priv, pub = generate_keypair()
    credentials.write_env(priv, pub, api_key="rh-api-x", path=env)
    code, r = call(server, "/api/rh/generate", {"replace": True})
    assert code == 400 and "REPLACE" in r["error"]
    assert credentials.load_env(env)["RH_PRIVATE_KEY"] == priv
    code, r = call(server, "/api/rh/generate", {"replace": True, "confirm": "REPLACE"})
    assert code == 200 and credentials.load_env(env)["RH_PRIVATE_KEY"] != priv
