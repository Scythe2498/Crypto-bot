"""Scheduled bots: the + tabs on the dashboard.

Each bot has a name, coins, an interval, a strategy, an exchange (Robinhood or Coinbase)
and a dollar amount. It trades on that exchange's live prices, in the background, and keeps
running across restarts: when the dashboard starts (for example when you sign in to Windows)
every bot that was running starts again.

Money is SIMULATED unless the bot's Real orders switch is on AND config.toml unlocks real
orders (see tradebot/live/accounts.py).

Saved under bots/<id>/: bot.json (settings) and one folder per coin (wallet, fills, log).
"""

from __future__ import annotations

import json
import re
import shutil
import threading
import time
import traceback
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path

import pandas as pd

from ..coins import COIN_INFO, parse_coins
from ..config import Config
from ..live import credentials as creds
from ..live.accounts import (EXCHANGES, ExchangeError, RealBroker, account_for, max_order_usd,
                             real_orders_allowed)
from ..live.feeds import FEED_FEES, make_feed
from ..live.paper import PaperSettings, PaperTrader
from ..presets import preset_params
from ..strategies import make_strategy

STRATEGIES = ["trend_team", "trend_crash", "trend_filter", "ma_crossover", "breakout", "buy_and_hold",
              "crash_bounce"]
MIN_INTERVAL = 60          # background bots decide at most once a minute
WALLET_FILES = ("state.json", "fills.csv", "trades.csv", "equity.csv", "log.txt")
ACCOUNT_REFRESH = 60.0     # seconds between account balance checks


@dataclass
class BotSpec:
    id: str
    name: str
    coins: list[str] = field(default_factory=lambda: ["BTC"])
    interval_seconds: int = 86400
    strategy: str = "trend_team"
    exchange: str = "robinhood"
    amount: float = 0.0         # dollars this bot manages (split equally between its coins)
    real: bool = False          # real orders (also needs allow_real_orders = true in config.toml)
    enabled: bool = False       # running; started again automatically when the dashboard starts
    created_at: str = ""

    def trading_key(self) -> tuple:
        return (tuple(self.coins), self.interval_seconds, self.strategy, self.exchange, self.real)


def connected(exchange: str) -> bool:
    env = creds.load_env()
    if exchange == "robinhood":
        return bool(env.get("RH_PRIVATE_KEY") and env.get("RH_API_KEY"))
    if exchange == "coinbase":
        return bool(env.get("CB_API_KEY_NAME") and env.get("CB_API_PRIVATE_KEY"))
    return False


# ------------------------------------------------------------------ accounts
class AccountCache:
    """Real account balances, refreshed in the background so the dashboard never waits on them."""

    def __init__(self, reader=account_for):
        self.reader = reader
        self.data: dict[str, dict] = {}
        self._busy: set[str] = set()
        self._lock = threading.Lock()

    def get(self, exchange: str, refresh: bool = False, wait: float = 0.0) -> dict:
        with self._lock:
            cur = self.data.get(exchange)
            stale = not cur or time.time() - cur.get("_t", 0) > ACCOUNT_REFRESH
            start = (refresh or stale) and exchange not in self._busy
            if start:
                self._busy.add(exchange)
        if start:
            t = threading.Thread(target=self._fetch, args=(exchange,), daemon=True)
            t.start()
            if wait:
                t.join(wait)
        with self._lock:
            out = dict(self.data.get(exchange) or {"exchange": exchange, "loading": True})
        out["refreshing"] = exchange in self._busy
        out["age"] = time.time() - out["_t"] if "_t" in out else None
        out.pop("_t", None)
        return out

    def _fetch(self, exchange: str) -> None:
        try:
            if not connected(exchange):
                d = {"exchange": exchange, "error": f"{EXCHANGES[exchange]} isn't connected yet. "
                                                    "Set it up in Settings → Connections."}
            else:
                d = self.reader(exchange).balance().to_dict()
        except (ExchangeError, SystemExit, Exception) as e:  # noqa: BLE001 - shown to the user
            d = {"exchange": exchange, "error": str(e).splitlines()[0] if str(e) else type(e).__name__}
        d["_t"] = time.time()
        with self._lock:
            old = self.data.get(exchange)
            if d.get("error") and old and not old.get("error"):   # keep the last good numbers visible
                d = {**old, "error": d["error"], "_t": d["_t"]}
            self.data[exchange] = d
            self._busy.discard(exchange)


# ---------------------------------------------------------------------- bots
class ScheduledBot:
    def __init__(self, cfg: Config, folder: Path, spec: BotSpec):
        self.cfg = cfg
        self.folder = folder
        self.spec = spec
        self.traders: dict[str, PaperTrader] = {}
        self.threads: list[threading.Thread] = []
        self.stop_event = threading.Event()
        self.errors: dict[str, str] = {}
        self.lock = threading.RLock()

    @property
    def running(self) -> bool:
        return any(t.is_alive() for t in self.threads)

    def save_spec(self) -> None:
        self.folder.mkdir(parents=True, exist_ok=True)
        tmp = self.folder / "bot.tmp"
        tmp.write_text(json.dumps(asdict(self.spec), indent=2))
        for attempt in range(8):
            try:
                tmp.replace(self.folder / "bot.json")
                return
            except PermissionError:
                time.sleep(0.05 * (attempt + 1))

    def coin_dir(self, coin: str) -> Path:
        return self.folder / coin

    def has_wallet(self) -> bool:
        return any((self.coin_dir(c) / "state.json").exists() for c in self.spec.coins)

    def saved_wallets(self) -> dict[str, dict]:
        out = {}
        for c in self.spec.coins:
            p = self.coin_dir(c) / "state.json"
            if p.exists():
                try:
                    out[c] = json.loads(p.read_text())
                except (OSError, json.JSONDecodeError):
                    pass
        return out

    def holding_coins(self) -> bool:
        if self.traders:
            return any(t.ex.in_position for t in self.traders.values())
        return any(s["exchange"]["base_balance"] > 0 for s in self.saved_wallets().values())

    def erase_wallet(self) -> None:
        for c in list(COIN_INFO):
            d = self.coin_dir(c)
            if d.is_dir():
                shutil.rmtree(d, ignore_errors=True)
        self.traders = {}

    # ------------------------------------------------------------- running
    def start(self) -> None:
        sp = self.spec
        with self.lock:
            if self.running:
                return
            self.traders, self.threads, self.errors = {}, [], {}
            self.stop_event = threading.Event()
            broker = None
            if sp.real:
                if not real_orders_allowed():
                    raise ValueError("Real orders are locked in config.toml (allow_real_orders = false). "
                                     "Turn this bot's Real orders switch off, or unlock them first.")
                broker = RealBroker(account_for(sp.exchange), log=lambda m: None)
            per_coin = sp.amount / len(sp.coins)
            for coin in sp.coins:
                symbol = f"{coin}-USD"
                strategy = make_strategy(sp.strategy, preset_params(sp.strategy, sp.interval_seconds))
                settings = PaperSettings(symbol=symbol, interval_seconds=sp.interval_seconds,
                                         starting_balance=per_coin, fee_rate=FEED_FEES.get(sp.exchange, 0.0),
                                         history_bars=self.cfg.paper.history_bars)
                feed = make_feed(sp.exchange, sp.interval_seconds, symbol)
                trader = PaperTrader(self.cfg, settings, feed, strategy, self.coin_dir(coin),
                                     log=lambda m: None, broker=broker)
                self.traders[coin] = trader
            for coin in self.traders:
                t = threading.Thread(target=self._run, args=(coin,), daemon=True, name=f"bot-{sp.id}-{coin}")
                self.threads.append(t)
                t.start()

    def _run(self, coin: str) -> None:
        trader = self.traders[coin]
        try:
            trader.run(stop_event=self.stop_event)
        except SystemExit as e:
            self.errors[coin], trader.status = str(e), "Error"
        except Exception as e:  # noqa: BLE001
            self.errors[coin], trader.status = f"{type(e).__name__}: {e}", "Error"
            traceback.print_exc()

    def stop(self) -> None:
        self.stop_event.set()
        for t in self.threads:
            t.join(timeout=20)

    # ------------------------------------------------------------- views
    def ensure_view(self) -> None:
        """A stopped bot (e.g. after a restart) still shows its saved wallet, trades and log."""
        if self.traders or self.running or not self.has_wallet():
            return
        sp = self.spec
        views = {}
        for coin in sp.coins:
            if not (self.coin_dir(coin) / "state.json").exists():
                continue
            strategy = make_strategy(sp.strategy, preset_params(sp.strategy, sp.interval_seconds))
            settings = PaperSettings(symbol=f"{coin}-USD", interval_seconds=sp.interval_seconds,
                                     starting_balance=max(sp.amount / len(sp.coins), 1.0))
            try:
                t = PaperTrader(self.cfg, settings, _OfflineFeed(sp.exchange), strategy, self.coin_dir(coin),
                                log=lambda m: None)
            except (SystemExit, Exception):  # noqa: BLE001 - an unreadable wallet just isn't shown
                continue
            t.status = "Stopped"
            views[coin] = t
        self.traders = views

    def error(self) -> str | None:
        if not self.errors:
            return None
        if len(self.errors) == 1 and len(self.spec.coins) == 1:
            return next(iter(self.errors.values()))
        return "\n".join(f"{c}: {e}" for c, e in self.errors.items())

    def snapshot(self) -> dict | None:
        if not self.traders:
            return None
        if len(self.traders) == 1:
            return next(iter(self.traders.values())).snapshot()
        from .server import combine_snapshots
        return combine_snapshots(self.traders)

    def summary(self) -> dict:
        sp = self.spec
        total = start = None
        if self.traders:
            snaps = [t.snapshot() for t in self.traders.values()]
            ws = [s["wallet"] for s in snaps if s.get("wallet")]
            if ws:
                total, start = sum(w["total"] for w in ws), sum(w["start"] for w in ws)
        else:
            saved = self.saved_wallets()
            if saved:
                start = sum(s["exchange"]["starting_balance"] for s in saved.values())
                total = sum(s["exchange"]["quote_balance"] + s["exchange"]["base_balance"] * (s.get("last_bid") or 0)
                            for s in saved.values())
        return {"id": sp.id, "name": sp.name, "running": self.running, "enabled": sp.enabled, "real": sp.real,
                "exchange": sp.exchange, "coins": sp.coins, "error": bool(self.errors),
                "total": total, "pnl_pct": (total / start - 1) if total is not None and start else None}


class _OfflineFeed:
    """Stands in for the price feed when a stopped bot is only being looked at."""

    realtime = True

    def __init__(self, name: str):
        self.name = name

    def quote(self, symbol):
        from ..live.feeds import FeedError
        raise FeedError("not running")

    history = range_history = quote


class BotManager:
    def __init__(self, cfg: Config, root: Path, accounts: AccountCache | None = None):
        self.cfg = cfg
        self.dir = Path(root) / "bots"
        self.bots: dict[str, ScheduledBot] = {}
        self.accounts = accounts or AccountCache()
        self.lock = threading.RLock()
        self.on_change = lambda: None   # e.g. keep the Windows sign-in start in step with the bots
        self.load()

    # --------------------------------------------------------------- storage
    def load(self) -> None:
        if not self.dir.exists():
            return
        for f in sorted(self.dir.glob("*/bot.json")):
            try:
                d = json.loads(f.read_text())
                spec = BotSpec(**{k: v for k, v in d.items() if k in BotSpec.__dataclass_fields__})
            except (OSError, json.JSONDecodeError, TypeError):
                continue
            self.bots[spec.id] = ScheduledBot(self.cfg, f.parent, spec)

    def get(self, bot_id: str) -> ScheduledBot:
        b = self.bots.get(bot_id)
        if not b:
            raise ValueError("That bot doesn't exist (it may have been deleted).")
        return b

    def list(self) -> list[dict]:
        return [b.summary() for b in sorted(self.bots.values(), key=lambda b: b.spec.created_at)]

    # --------------------------------------------------------------- editing
    def create(self, body: dict | None = None) -> ScheduledBot:
        body = body or {}
        with self.lock:
            n = len(self.bots) + 1
            names = {b.spec.name for b in self.bots.values()}
            while f"Bot {n}" in names:
                n += 1
            bot_id = uuid.uuid4().hex[:10]
            spec = BotSpec(id=bot_id, name=f"Bot {n}", created_at=pd.Timestamp.now(tz="UTC").isoformat())
            bot = ScheduledBot(self.cfg, self.dir / bot_id, spec)
            self.bots[bot_id] = bot
            if body:
                self._apply(bot, body, new=True)
            bot.save_spec()
        self.on_change()
        return bot

    def update(self, bot_id: str, body: dict) -> ScheduledBot:
        with self.lock:
            bot = self.get(bot_id)
            self._apply(bot, body)
            bot.save_spec()
        self.on_change()
        return bot

    def _apply(self, bot: ScheduledBot, body: dict, new: bool = False) -> None:
        sp = bot.spec
        if "name" in body:
            name = re.sub(r"\s+", " ", str(body["name"])).strip()[:40]
            if not name:
                raise ValueError("Give the bot a name.")
            sp.name = name
        trading = {k for k in ("coins", "coin", "days", "hours", "minutes", "seconds", "strategy", "exchange",
                               "amount", "real") if k in body}
        if not trading:
            return
        if bot.running:
            raise ValueError("Stop the bot before changing its settings (renaming is fine while it runs).")
        new_spec = BotSpec(**asdict(sp))
        if "coins" in body or "coin" in body:
            new_spec.coins = parse_coins(body)
        if any(k in body for k in ("days", "hours", "minutes", "seconds")):
            secs = 0.0
            for key, mult in (("days", 86400), ("hours", 3600), ("minutes", 60), ("seconds", 1)):
                try:
                    v = float(body.get(key) or 0)
                except (TypeError, ValueError):
                    raise ValueError(f"{key} must be a number")
                if v < 0:
                    raise ValueError(f"{key} can't be negative")
                secs += v * mult
            if secs < MIN_INTERVAL:
                raise ValueError(f"Scheduled bots decide at most once a minute; make the interval at least "
                                 f"{MIN_INTERVAL} seconds.")
            new_spec.interval_seconds = int(round(secs))
        if "strategy" in body:
            if body["strategy"] not in STRATEGIES:
                raise ValueError(f"Unknown strategy {body['strategy']}")
            new_spec.strategy = body["strategy"]
        if "exchange" in body:
            if body["exchange"] not in EXCHANGES:
                raise ValueError(f"Unknown exchange {body['exchange']}")
            new_spec.exchange = body["exchange"]
        if "amount" in body:
            try:
                amt = round(float(body["amount"] or 0), 2)
            except (TypeError, ValueError):
                raise ValueError("The amount must be a number")
            if amt < 0:
                raise ValueError("The amount can't be negative")
            new_spec.amount = amt
        if "real" in body:
            want = bool(body["real"])
            if want and not sp.real:
                if not real_orders_allowed():
                    raise ValueError("Real orders are locked. To unlock them, set allow_real_orders = true "
                                     "under [live] in config.toml, then restart the dashboard.")
                if str(body.get("confirm", "")).strip().upper() != "REAL":
                    raise ValueError("Type REAL to confirm this bot may spend real money.")
            new_spec.real = want

        if new_spec.trading_key() != sp.trading_key() and bot.has_wallet() and not new:
            if not body.get("fresh"):
                raise ValueError("FRESH_NEEDED: This bot already has a wallet. Changing its coins, interval, "
                                 "strategy, exchange or real/simulated money starts a fresh wallet.")
            if sp.real and bot.holding_coins():
                raise ValueError("This bot holds real coins. Stop it after it sells (or sell them yourself) "
                                 "before starting it over with new settings.")
            bot.erase_wallet()
        if new_spec.amount != sp.amount and bot.has_wallet() and new_spec.trading_key() == sp.trading_key():
            if not body.get("fresh"):
                raise ValueError("FRESH_NEEDED: The amount is set when the wallet starts. Changing it "
                                 "starts a fresh wallet.")
            if sp.real and bot.holding_coins():
                raise ValueError("This bot holds real coins; it can't start over until it has sold them.")
            bot.erase_wallet()
        bot.spec = new_spec

    def reset(self, bot_id: str) -> ScheduledBot:
        bot = self.get(bot_id)
        if bot.running:
            raise ValueError("Stop the bot before erasing its wallet.")
        if bot.spec.real and bot.holding_coins():
            raise ValueError("This bot holds real coins. Erasing its wallet would make it forget them; "
                             "let it sell first (or sell them yourself and then erase).")
        bot.erase_wallet()
        bot.errors = {}
        return bot

    def delete(self, bot_id: str, confirm: bool = False) -> None:
        with self.lock:
            bot = self.get(bot_id)
            if bot.spec.real and bot.holding_coins() and not confirm:
                raise ValueError("HOLDING: This bot holds real coins. Deleting it leaves them in your account "
                                 "(nothing is sold).")
            bot.stop()
            shutil.rmtree(bot.folder, ignore_errors=True)
            del self.bots[bot_id]
        self.on_change()

    # --------------------------------------------------------------- running
    def start(self, bot_id: str) -> ScheduledBot:
        bot = self.get(bot_id)
        sp = bot.spec
        if bot.running:
            return bot
        if not connected(sp.exchange):
            raise ValueError(f"{EXCHANGES[sp.exchange]} isn't connected. Set it up in Settings → Connections.")
        if not bot.has_wallet():
            if sp.amount < 20 * len(sp.coins):
                raise ValueError(f"Set an amount of at least ${20 * len(sp.coins)} "
                                 f"($20 per coin) for this bot to manage.")
            if sp.real:
                acct = self.accounts.get(sp.exchange, refresh=True, wait=20)
                if acct.get("error") or "cash" not in acct:
                    raise ValueError("Couldn't read your account to check there's enough cash: "
                                     + str(acct.get("error", "no answer yet, try again")))
                reserved = sum(sum(t.ex.quote_balance for t in b.traders.values())
                               for b in self.bots.values()
                               if b is not bot and b.running and b.spec.real and b.spec.exchange == sp.exchange)
                if sp.amount > acct["cash"] - reserved + 1e-6:
                    raise ValueError(f"Not enough cash: this bot needs ${sp.amount:,.2f}; your "
                                     f"{EXCHANGES[sp.exchange]} account has ${acct['cash']:,.2f} available"
                                     + (f" (${reserved:,.2f} already set aside by other real bots)." if reserved else "."))
        bot.errors = {}
        bot.start()
        sp.enabled = True
        bot.save_spec()
        self.on_change()
        return bot

    def stop(self, bot_id: str) -> ScheduledBot:
        bot = self.get(bot_id)
        bot.spec.enabled = False
        bot.save_spec()
        bot.stop()
        self.on_change()
        return bot

    def autostart(self, log=print) -> None:
        """Start every bot that was running when the dashboard last shut down."""
        for bot in list(self.bots.values()):
            if bot.spec.enabled and not bot.running:
                try:
                    bot.start()
                    log(f"Started bot '{bot.spec.name}'")
                except (ValueError, SystemExit, ExchangeError, Exception) as e:  # noqa: BLE001
                    bot.errors["start"] = str(e)
                    log(f"Couldn't start bot '{bot.spec.name}': {e}")

    def stop_all(self) -> None:
        for bot in self.bots.values():
            bot.stop_event.set()
        for bot in self.bots.values():
            bot.stop()

    # --------------------------------------------------------------- views
    def state(self, bot_id: str) -> dict:
        bot = self.get(bot_id)
        sp = bot.spec
        bot.ensure_view()
        saved = bot.saved_wallets()
        return {
            "running": bot.running,
            "error": bot.error(),
            "bot": bot.snapshot(),
            "spec": asdict(sp),
            "has_wallet": bool(saved) or bool(bot.traders),
            "holding": bot.holding_coins(),
            "connected": connected(sp.exchange),
            "account": self.accounts.get(sp.exchange),
            "real_unlocked": real_orders_allowed(),
            "max_order_usd": max_order_usd(),
            "min_interval": MIN_INTERVAL,
        }
