"""Real exchange accounts: reading balances, and the (locked) path for real orders.

Reading: a read-only key is enough to see your cash and coins on Robinhood
(Crypto Trading API) and Coinbase (Advanced Trade API, "View" permission).

Real orders: every order goes through `RealBroker`, which refuses to do anything
unless ALL of these are true at the moment of the order:
  * config.toml has `allow_real_orders = true` under [live] (re-read before every order)
  * the scheduled bot's own "Real orders" switch is on
  * the buy is no larger than `max_order_usd`
Out of the box the first one is false, so nothing here can spend money.
"""

from __future__ import annotations

import base64
import json
import math
import secrets
import time
import tomllib
import urllib.error
import urllib.parse
import urllib.request
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path

import pandas as pd

from .feeds import (CLOCK, USER_AGENT, CoinbaseFeed, FeedError, Quote, RobinhoodFeed, clock_off_message,
                    server_time_from)

CONFIG_FILE = Path(__file__).resolve().parents[2] / "config.toml"
EXCHANGES = {"robinhood": "Robinhood", "coinbase": "Coinbase"}
CASH_CODES = {"USD", "USDC"}


class ExchangeError(Exception):
    def __init__(self, msg: str, code: int | None = None, server_time: float | None = None,
                 clock_off: bool = False):
        super().__init__(msg)
        self.code = code
        self.server_time = server_time
        self.clock_off = clock_off


class RealOrdersLocked(ExchangeError):
    pass


def real_orders_allowed(path: Path | None = None) -> bool:
    """The master lock, read fresh from config.toml every time (so re-locking takes effect at once)."""
    p = Path(path) if path else CONFIG_FILE
    try:
        with open(p, "rb") as f:
            return bool(tomllib.load(f).get("live", {}).get("allow_real_orders", False))
    except (OSError, tomllib.TOMLDecodeError):
        return False


def max_order_usd(path: Path | None = None) -> float:
    p = Path(path) if path else CONFIG_FILE
    try:
        with open(p, "rb") as f:
            return float(tomllib.load(f).get("live", {}).get("max_order_usd", 100.0))
    except (OSError, tomllib.TOMLDecodeError, ValueError):
        return 100.0


def _request(method: str, url: str, headers: dict, body: str = "", timeout: float = 15.0):
    data = body.encode() if body else None
    req = urllib.request.Request(url, data=data, method=method,
                                 headers={"User-Agent": USER_AGENT, "Accept": "application/json", **headers})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read().decode()
            return json.loads(raw) if raw.strip() else {}
    except urllib.error.HTTPError as e:
        text = e.read().decode(errors="replace")[:400]
        host = urllib.parse.urlparse(url).netloc
        if e.code in (401, 403) and "timestamp" in text.lower():
            st = server_time_from(e.headers)
            raise ExchangeError(clock_off_message(st), e.code, st, clock_off=True)
        if e.code in (401, 403):
            raise ExchangeError(f"{host} refused the key ({e.code}). Check that the key is active and has "
                                f"the needed permission. {text}", e.code)
        raise ExchangeError(f"{host} answered with an error ({e.code}): {text}", e.code)
    except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
        raise ExchangeError(f"Couldn't reach {urllib.parse.urlparse(url).netloc}: {e}")
    except json.JSONDecodeError as e:
        raise ExchangeError(f"Unexpected answer from {urllib.parse.urlparse(url).netloc}: {e}")


def _num(v, default: float = 0.0) -> float:
    if isinstance(v, dict):
        v = v.get("value")
    try:
        return float(v)
    except (TypeError, ValueError):
        return default


def _floor_to(x: float, step: float) -> float:
    if not step or step <= 0:
        return math.floor(x * 1e8) / 1e8
    n = math.floor(x / step + 1e-9)
    decimals = max(0, -int(math.floor(math.log10(step)))) if step < 1 else 0
    return round(n * step, decimals)


def _fmt(x: float) -> str:
    s = f"{x:.10f}".rstrip("0").rstrip(".")
    return s or "0"


# ------------------------------------------------------------------- results
@dataclass
class Holding:
    coin: str
    qty: float
    price: float | None = None
    value: float | None = None


@dataclass
class AccountBalance:
    exchange: str
    cash: float
    holdings: list[Holding] = field(default_factory=list)
    as_of: str = ""
    can_trade: bool | None = None   # None = the exchange doesn't say
    note: str = ""

    @property
    def coins_value(self) -> float:
        return sum(h.value or 0 for h in self.holdings)

    @property
    def total(self) -> float:
        return self.cash + self.coins_value

    def qty(self, coin: str) -> float:
        return sum(h.qty for h in self.holdings if h.coin == coin)

    def to_dict(self) -> dict:
        d = asdict(self)
        d.update(total=self.total, coins_value=self.coins_value, name=EXCHANGES.get(self.exchange, self.exchange))
        return d


@dataclass
class OrderResult:
    order_id: str
    side: str
    qty: float
    price: float
    fee: float
    status: str


# ------------------------------------------------------------------ Robinhood
class RobinhoodAccount:
    name = "robinhood"
    BASE = "https://trading.robinhood.com"
    READ_PREFIXES = ("/api/v1/crypto/marketdata/", "/api/v1/crypto/trading/accounts/",
                     "/api/v1/crypto/trading/holdings/", "/api/v1/crypto/trading/orders/",
                     "/api/v1/crypto/trading/trading_pairs/")
    ORDER_PATH = "/api/v1/crypto/trading/orders/"

    def __init__(self, api_key: str, private_key_b64: str):
        self.prices = RobinhoodFeed(api_key, private_key_b64)   # also does the request signing
        self._pairs: dict[str, dict] = {}

    def _call(self, method: str, path: str, body: dict | None = None):
        if method == "GET" and not path.startswith(self.READ_PREFIXES):
            raise ExchangeError(f"Blocked: not an allowed read ({path})")
        if method == "POST" and path != self.ORDER_PATH:
            raise ExchangeError(f"Blocked: not an allowed action ({path})")
        if method not in ("GET", "POST"):
            raise ExchangeError(f"Blocked: {method}")
        text = json.dumps(body, separators=(",", ":")) if body is not None else ""
        try:
            return _request(method, self.BASE + path, self.prices.sign(path, method, text), text)
        except ExchangeError as e:
            if not (e.clock_off and e.server_time is not None):
                raise
            # the clock was off, so Robinhood refused it before doing anything; safe to resend
            CLOCK["offset"] = e.server_time - time.time()
            return _request(method, self.BASE + path, self.prices.sign(path, method, text), text)

    def balance(self) -> AccountBalance:
        acct = self._call("GET", "/api/v1/crypto/trading/accounts/")
        if isinstance(acct, dict) and acct.get("results"):
            acct = acct["results"][0]
        cash = _num(acct.get("buying_power"))
        holdings: list[Holding] = []
        path: str | None = "/api/v1/crypto/trading/holdings/"
        for _ in range(20):
            if not path:
                break
            d = self._call("GET", path)
            for r in d.get("results", []):
                qty = _num(r.get("total_quantity"))
                if qty > 0:
                    holdings.append(Holding(str(r.get("asset_code", "?")).upper(), qty))
            nxt = d.get("next")
            path = None
            if nxt:
                u = urllib.parse.urlparse(nxt)
                path = u.path + (f"?{u.query}" if u.query else "")
        for h in holdings:
            try:
                q = self.prices.quote(f"{h.coin}-USD")
                h.price, h.value = q.bid, h.qty * q.bid
            except (FeedError, SystemExit, ExchangeError):
                pass
        return AccountBalance("robinhood", cash, holdings, pd.Timestamp.now(tz="UTC").isoformat())

    def pair(self, symbol: str) -> dict:
        if symbol not in self._pairs:
            d = self._call("GET", f"/api/v1/crypto/trading/trading_pairs/?symbol={urllib.parse.quote(symbol)}")
            res = d.get("results") or []
            self._pairs[symbol] = res[0] if res else {}
        return self._pairs[symbol]

    def market_order(self, side: str, symbol: str, usd: float | None, qty: float | None, quote: Quote) -> dict:
        pair = self.pair(symbol)
        step = _num(pair.get("asset_increment"), 0) or 1e-8
        if qty is None:
            qty = usd / quote.ask
        qty = _floor_to(qty, step)
        min_size = _num(pair.get("min_order_size"), 0)
        if qty <= 0 or qty < min_size:
            raise ExchangeError(f"Order too small for Robinhood ({_fmt(qty)} {symbol}, minimum {_fmt(min_size)}).")
        body = {"client_order_id": str(uuid.uuid4()), "side": side, "type": "market", "symbol": symbol,
                "market_order_config": {"asset_quantity": _fmt(qty)}}
        return self._call("POST", self.ORDER_PATH, body)

    def order(self, order_id: str) -> dict:
        return self._call("GET", f"{self.ORDER_PATH}{urllib.parse.quote(order_id)}/")

    @staticmethod
    def parse_fill(o: dict) -> tuple[str, float, float, float]:
        """(status, filled qty, average price, fee) from a Robinhood order."""
        status = str(o.get("state") or o.get("status") or "").lower()
        qty = _num(o.get("filled_asset_quantity"))
        price = _num(o.get("average_price"))
        if (not qty or not price) and o.get("executions"):
            ex = o["executions"]
            qty = sum(_num(e.get("quantity")) for e in ex)
            price = sum(_num(e.get("quantity")) * _num(e.get("effective_price")) for e in ex) / qty if qty else 0.0
        return status, qty, price, 0.0   # Robinhood's cost is inside its prices


# ------------------------------------------------------------------- Coinbase
class CoinbaseAccount:
    name = "coinbase"
    HOST = "api.coinbase.com"
    READ_PREFIXES = ("/api/v3/brokerage/accounts", "/api/v3/brokerage/key_permissions",
                     "/api/v3/brokerage/products/", "/api/v3/brokerage/orders/historical/")
    ORDER_PATH = "/api/v3/brokerage/orders"

    def __init__(self, key_name: str, private_key_pem: str):
        from cryptography.hazmat.primitives import serialization
        self.key_name = key_name
        self._key = serialization.load_pem_private_key(private_key_pem.encode(), password=None)
        self.prices = CoinbaseFeed()
        self._products: dict[str, dict] = {}

    def jwt(self, method: str, path: str, now: int | None = None) -> str:
        """ES256 JWT for one request, as Coinbase's Advanced Trade API expects."""
        from cryptography.hazmat.primitives import hashes
        from cryptography.hazmat.primitives.asymmetric import ec, utils

        now = int(now if now is not None else time.time())
        b64 = lambda b: base64.urlsafe_b64encode(b).rstrip(b"=").decode()  # noqa: E731
        header = {"alg": "ES256", "kid": self.key_name, "nonce": secrets.token_hex(), "typ": "JWT"}
        payload = {"sub": self.key_name, "iss": "cdp", "nbf": now, "exp": now + 120,
                   "uri": f"{method} {self.HOST}{path.split('?')[0]}"}
        signing_input = f"{b64(json.dumps(header).encode())}.{b64(json.dumps(payload).encode())}".encode()
        r, s = utils.decode_dss_signature(self._key.sign(signing_input, ec.ECDSA(hashes.SHA256())))
        return signing_input.decode() + "." + b64(r.to_bytes(32, "big") + s.to_bytes(32, "big"))

    def _call(self, method: str, path: str, body: dict | None = None):
        if method == "GET" and not path.startswith(self.READ_PREFIXES):
            raise ExchangeError(f"Blocked: not an allowed read ({path})")
        if method == "POST" and path != self.ORDER_PATH:
            raise ExchangeError(f"Blocked: not an allowed action ({path})")
        if method not in ("GET", "POST"):
            raise ExchangeError(f"Blocked: {method}")
        text = json.dumps(body) if body is not None else ""
        headers = {"Authorization": "Bearer " + self.jwt(method, path), "Content-Type": "application/json"}
        return _request(method, f"https://{self.HOST}{path}", headers, text)

    def permissions(self) -> dict:
        return self._call("GET", "/api/v3/brokerage/key_permissions")

    def balance(self) -> AccountBalance:
        cash, qty = 0.0, {}
        cursor = ""
        for _ in range(20):
            path = "/api/v3/brokerage/accounts?limit=250" + (f"&cursor={urllib.parse.quote(cursor)}" if cursor else "")
            d = self._call("GET", path)
            for a in d.get("accounts", []):
                code = str(a.get("currency", "")).upper()
                amount = _num(a.get("available_balance")) + _num(a.get("hold"))
                if amount <= 0:
                    continue
                if code in CASH_CODES:
                    cash += amount
                else:
                    qty[code] = qty.get(code, 0.0) + amount
            cursor = d.get("cursor") or ""
            if not d.get("has_next") or not cursor:
                break
        holdings = []
        for coin, n in qty.items():
            h = Holding(coin, n)
            try:
                q = self.prices.quote(f"{coin}-USD")
                h.price, h.value = q.bid, n * q.bid
            except (FeedError, SystemExit):
                pass
            holdings.append(h)
        can_trade = None
        try:
            can_trade = bool(self.permissions().get("can_trade"))
        except ExchangeError:
            pass
        return AccountBalance("coinbase", cash, holdings, pd.Timestamp.now(tz="UTC").isoformat(), can_trade)

    def product(self, symbol: str) -> dict:
        if symbol not in self._products:
            self._products[symbol] = self._call("GET", f"/api/v3/brokerage/products/{urllib.parse.quote(symbol)}")
        return self._products[symbol]

    def market_order(self, side: str, symbol: str, usd: float | None, qty: float | None, quote: Quote) -> dict:
        p = self.product(symbol)
        if usd is not None:
            size = _floor_to(usd, _num(p.get("quote_increment"), 0.01) or 0.01)
            if size < _num(p.get("quote_min_size"), 0):
                raise ExchangeError(f"Order too small for Coinbase (${size}).")
            config = {"market_market_ioc": {"quote_size": _fmt(size)}}
        else:
            size = _floor_to(qty, _num(p.get("base_increment"), 1e-8) or 1e-8)
            if size <= 0 or size < _num(p.get("base_min_size"), 0):
                raise ExchangeError(f"Order too small for Coinbase ({_fmt(size)} {symbol}).")
            config = {"market_market_ioc": {"base_size": _fmt(size)}}
        body = {"client_order_id": str(uuid.uuid4()), "product_id": symbol, "side": side.upper(),
                "order_configuration": config}
        d = self._call("POST", self.ORDER_PATH, body)
        if not d.get("success", False):
            err = d.get("error_response") or d.get("failure_reason") or d
            raise ExchangeError(f"Coinbase refused the order: {err}")
        return {"id": (d.get("success_response") or {}).get("order_id") or d.get("order_id")}

    def order(self, order_id: str) -> dict:
        return self._call("GET", f"/api/v3/brokerage/orders/historical/{urllib.parse.quote(order_id)}").get("order", {})

    @staticmethod
    def parse_fill(o: dict) -> tuple[str, float, float, float]:
        status = str(o.get("status", "")).lower()
        return status, _num(o.get("filled_size")), _num(o.get("average_filled_price")), _num(o.get("total_fees"))


def account_for(exchange: str):
    """The account reader for an exchange, from the keys saved in .env."""
    from . import credentials as creds
    if exchange == "robinhood":
        return RobinhoodAccount(*creds.robinhood_credentials())
    if exchange == "coinbase":
        return CoinbaseAccount(*creds.coinbase_credentials())
    raise ValueError(f"Unknown exchange {exchange}")


# -------------------------------------------------------------- real orders
DONE = {"filled", "canceled", "cancelled", "failed", "rejected", "expired"}


class RealBroker:
    """Places real market orders and reports what actually filled. Locked unless config allows it."""

    def __init__(self, account, log=print, wait_seconds: float = 30.0, config_path: Path | None = None,
                 sleep=time.sleep):
        self.account = account
        self.log = log
        self.wait_seconds = wait_seconds
        self.config_path = config_path
        self._sleep = sleep

    def _check_unlocked(self) -> None:
        if not real_orders_allowed(self.config_path):
            raise RealOrdersLocked("Real orders are locked (config.toml: allow_real_orders = false). "
                                   "Nothing was sent to the exchange.")

    def buy(self, symbol: str, usd: float, quote: Quote) -> OrderResult:
        self._check_unlocked()
        cap = max_order_usd(self.config_path)
        if usd > cap:
            raise ExchangeError(f"Buy of ${usd:,.2f} is above the max_order_usd safety limit (${cap:,.2f}). "
                                "Not sent. Raise the limit in config.toml if you meant it.")
        return self._place("buy", symbol, usd, None, quote)

    def sell(self, symbol: str, qty: float, quote: Quote) -> OrderResult:
        self._check_unlocked()
        return self._place("sell", symbol, None, qty, quote)

    def _place(self, side: str, symbol: str, usd: float | None, qty: float | None, quote: Quote) -> OrderResult:
        placed = self.account.market_order(side, symbol, usd, qty, quote)
        oid = str(placed.get("id") or placed.get("order_id") or "")
        status, filled, price, fee = self.account.parse_fill(placed) if placed else ("", 0, 0, 0)
        deadline = time.monotonic() + self.wait_seconds
        while oid and status not in DONE and time.monotonic() < deadline:
            self._sleep(1.0)
            try:
                status, filled, price, fee = self.account.parse_fill(self.account.order(oid))
            except ExchangeError as e:
                self.log(f"  (checking order {oid}: {e})")
        if filled <= 0:
            raise ExchangeError(f"The {side} order {oid or '(no id)'} didn't fill (status: {status or 'unknown'}).")
        if status not in DONE:
            self.log(f"  order {oid} still '{status}' after {self.wait_seconds:.0f}s; booking the "
                     f"{_fmt(filled)} filled so far")
        return OrderResult(oid, side, filled, price, fee, status)
