"""A small local web server for the dashboard.

It only listens on 127.0.0.1, so it's reachable from this computer and nowhere else.
Uses only Python's standard library.
"""

from __future__ import annotations

import copy
import json
import random
import threading
import time
import traceback
import webbrowser
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import pandas as pd

from ..config import Config
from ..live import credentials as creds
from ..live.feeds import (FEED_FEES, COINS, RANGES, CoinbaseFeed, FeedError, RobinhoodFeed,
                          downsample, make_feed)
from ..live.paper import PaperSettings, PaperTrader, wallet_dir
from ..pastdata import PERIODS, PastDataError, PastTest
from ..presets import PRESET_VERSION, preset_params
from ..strategies import make_strategy
from .. import system
from ..live.accounts import EXCHANGES, max_order_usd, real_orders_allowed
from .bots import BotManager

STATIC = Path(__file__).parent / "static"
STRATEGY_CHOICES = ["trend_team", "trend_crash", "trend_filter", "ma_crossover", "breakout", "buy_and_hold",
                    "crash_bounce"]
MIN_INTERVAL = 10
# Demo replay pace: (prices per step, pause per step in seconds): as fast as the dashboard can show
DEMO_PACE = (2000, 0.005)
RANGE_LABELS = {"LIVE": "Live", "1D": "Past day", "1W": "Past week", "1M": "Past month",
                "3M": "Past 3 months", "1Y": "Past year", "ALL": "All time"}


from ..coins import ALL_COINS, COIN_INFO, parse_coins  # noqa: E402


class BotRunner:
    """Runs the bot for one coin, or for all three at once (one wallet per coin)."""

    def __init__(self, cfg: Config, root: Path):
        self.cfg = cfg
        self.root = root
        self.traders: dict[str, object] = {}       # coin -> PaperTrader or PastTest
        self.threads: list[threading.Thread] = []
        self.stop_event = threading.Event()
        self.errors: dict[str, str] = {}
        self.lock = threading.Lock()
        self.multi = False

    # kept for code that expects a single bot
    @property
    def trader(self):
        return next(iter(self.traders.values()), None)

    @property
    def error(self) -> str | None:
        if not self.errors:
            return None
        if len(self.errors) == 1 and not self.multi:
            return next(iter(self.errors.values()))
        return "\n".join(f"{c}: {e}" for c, e in self.errors.items())

    @property
    def running(self) -> bool:
        return any(t.is_alive() for t in self.threads)

    def _wallet_root(self) -> Path:
        p = Path(self.cfg.paper.state_dir)
        return p if p.is_absolute() else self.root / p

    def parse(self, body: dict) -> tuple[str, PaperSettings, str]:
        """Settings for one coin (the first, when 'ALL' is picked). See coins_for()."""
        coin = parse_coins(body)[0]
        symbol = f"{coin}-USD"
        feed = body.get("feed", "robinhood")
        if feed not in FEED_FEES and feed != "past":
            raise ValueError(f"Unknown price source {feed}")
        secs = 0
        for key, mult in (("days", 86400), ("hours", 3600), ("minutes", 60), ("seconds", 1)):
            v = body.get(key) or 0
            try:
                v = float(v)
            except (TypeError, ValueError):
                raise ValueError(f"{key} must be a number")
            if v < 0:
                raise ValueError(f"{key} can't be negative")
            secs += v * mult
        secs = int(round(secs))
        if secs < MIN_INTERVAL:
            raise ValueError(f"The interval must add up to at least {MIN_INTERVAL} seconds")
        strategy = body.get("strategy", "trend_team")
        if strategy not in STRATEGY_CHOICES:
            raise ValueError(f"Unknown strategy {strategy}")
        try:
            balance = float(body.get("balance") or 1000)
        except ValueError:
            raise ValueError("Wallet amount must be a number")
        if balance < 20:
            raise ValueError("Start the wallet with at least $20")
        settings = PaperSettings(symbol=symbol, interval_seconds=secs, starting_balance=balance,
                                 fee_rate=FEED_FEES.get(feed, 0.0), history_bars=self.cfg.paper.history_bars)
        return feed, settings, strategy

    def coins_for(self, body: dict) -> list[str]:
        return parse_coins(body)

    def _per_coin(self, body: dict):
        """Yield (coin, feed, settings, strategy name) for each coin, splitting the wallet for 'ALL'."""
        feed, base, strategy = self.parse(body)
        coins = self.coins_for(body)
        for coin in coins:
            st = copy.copy(base)
            st.symbol = f"{coin}-USD"
            st.starting_balance = base.starting_balance / len(coins)
            yield coin, feed, st, strategy

    @staticmethod
    def _mode(body: dict) -> str:
        mode = str(body.get("short_term", "auto")).lower()
        if mode not in ("auto", "on", "off"):
            raise ValueError("Short-term trading must be auto, on or off")
        return mode

    def _make_strategy(self, name: str, interval_seconds: int, body: dict):
        return make_strategy(name, preset_params(name, interval_seconds, self._mode(body)))

    def _folder(self, feed, settings, strategy, body=None):
        key = strategy if strategy != "combined" else f"combined-{self._mode(body or {})}"
        return wallet_dir(self._wallet_root(), feed, settings.symbol, settings.interval_seconds,
                          f"{key}_{PRESET_VERSION}")

    def preview(self, body: dict) -> dict:
        """What would happen if Run were pressed: saved wallets? current cost of trading?"""
        out = {"wallet_exists": False, "spread_pct": None, "price": None, "error": None, "per_coin": []}
        totals, starts, errors = 0.0, 0.0, []
        for coin, feed, settings, strategy in self._per_coin(body):
            row = {"coin": coin, "spread_pct": None}
            if feed == "past":
                out["spread_pct"] = self._cost(body)
                continue
            state = self._folder(feed, settings, strategy, body) / "state.json"
            if state.exists() and feed != "replay":
                s = json.loads(state.read_text())
                ex = s["exchange"]
                out["wallet_exists"] = True
                starts += ex["starting_balance"]
                totals += ex["quote_balance"] + ex["base_balance"] * (s.get("last_bid") or 0)
            if feed == "replay":
                row["spread_pct"] = 0.002
            else:
                try:
                    q = make_feed(feed, settings.interval_seconds, settings.symbol).quote(settings.symbol)
                    row["spread_pct"] = q.spread_pct + 2 * settings.fee_rate
                    out["price"] = q.mid
                except (FeedError, SystemExit, Exception) as e:  # noqa: BLE001 - shown to the user
                    errors.append(str(e).splitlines()[0])
            out["per_coin"].append(row)
        spreads = [r["spread_pct"] for r in out["per_coin"] if r["spread_pct"] is not None]
        if spreads and out["spread_pct"] is None:
            out["spread_pct"] = max(spreads) if len(spreads) == 1 else sum(spreads) / len(spreads)
        if errors:
            out["error"] = errors[0]
        if out["wallet_exists"]:
            out.update(saved_start=starts, saved_total=totals)
        return out

    def start(self, body: dict) -> None:
        with self.lock:
            if self.running:
                raise ValueError("Already running. Press Stop first.")
            jobs = list(self._per_coin(body))
            self.traders, self.threads, self.errors = {}, [], {}
            self.multi = len(jobs) > 1
            self.stop_event = threading.Event()
            if jobs[0][1] == "past":
                return self._start_past(body, jobs)
            per_step, delay = DEMO_PACE
            # every demo run gets a new made-up market unless a seed is given
            seed = int(body["seed"]) if body.get("seed") not in (None, "") else random.randrange(1_000_000_000)
            for n, (coin, feed_name, settings, strategy_name) in enumerate(jobs):
                strategy = self._make_strategy(strategy_name, settings.interval_seconds, body)
                feed = make_feed(feed_name, settings.interval_seconds, settings.symbol, seed=seed + n,
                                 replay_opts={"warmup_bars": strategy.warmup + 10, "live_days": None})
                reset = bool(body.get("fresh")) or feed_name == "replay"
                self.traders[coin] = PaperTrader(self.cfg, settings, feed, strategy,
                                                 self._folder(feed_name, settings, strategy_name, body),
                                                 reset=reset and feed_name != "replay", log=lambda m: None,
                                                 persist=feed_name != "replay")
            if jobs[0][1] != "replay":
                per_step, delay = 1, 0.0
            for coin, trader in self.traders.items():
                t = threading.Thread(target=self._run, args=(coin, delay, per_step), daemon=True)
                self.threads.append(t)
                t.start()

    @staticmethod
    def _cost(body: dict) -> float:
        try:
            pct = float(body.get("cost", 1.9))
        except (TypeError, ValueError):
            raise ValueError("Trading cost must be a number, e.g. 1.9")
        if not 0 <= pct <= 20:
            raise ValueError("Trading cost should be between 0% and 20%")
        return pct / 100

    def _start_past(self, body: dict, jobs: list) -> None:
        period = str(body.get("period", "1Y")).upper()
        if period not in PERIODS:
            raise ValueError(f"Unknown test period {period}")
        cost = self._cost(body)
        tests = []
        for coin, _, settings, strategy_name in jobs:
            strategy = self._make_strategy(strategy_name, settings.interval_seconds, body)
            test = PastTest(coin, settings.interval_seconds, strategy, period, cost)
            cfg = copy.deepcopy(self.cfg)
            cfg.account.starting_balance = settings.starting_balance
            self.traders[coin] = test
            tests.append((coin, test, cfg))

        def work():
            for coin, test, cfg in tests:
                try:
                    test.run(cfg)
                except PastDataError as e:
                    self.errors[coin], test.status = str(e), "Error"
                except Exception as e:  # noqa: BLE001
                    self.errors[coin], test.status = f"{type(e).__name__}: {e}", "Error"
                    traceback.print_exc()

        t = threading.Thread(target=work, daemon=True)
        self.threads.append(t)
        t.start()

    def _run(self, coin: str, delay: float, per_step: int) -> None:
        trader = self.traders[coin]
        try:
            trader.run(stop_event=self.stop_event, tick_delay=delay, ticks_per_step=per_step)
        except SystemExit as e:
            self.errors[coin] = str(e)
            trader.status = "Error"
        except Exception as e:  # noqa: BLE001
            self.errors[coin] = f"{type(e).__name__}: {e}"
            trader.status = "Error"
            traceback.print_exc()

    def stop(self) -> None:
        self.stop_event.set()
        for t in self.threads:
            t.join(timeout=20)

    def reset(self, body: dict) -> None:
        if self.running:
            raise ValueError("Stop the bot before resetting the wallet.")
        for coin, feed, settings, strategy in self._per_coin(body):
            folder = self._folder(feed, settings, strategy, body)
            for f in ("state.json", "fills.csv", "trades.csv", "equity.csv", "log.txt"):
                (folder / f).unlink(missing_ok=True)

    def state(self) -> dict:
        if not self.traders:
            snap = None
        elif not self.multi:
            snap = self.trader.snapshot()
        else:
            snap = combine_snapshots(self.traders)
        return {"running": self.running, "error": self.error, "bot": snap, "min_interval": MIN_INTERVAL}


def combine_snapshots(traders: dict) -> dict:
    """One dashboard view of several coins: wallets added up, plus a row per coin."""
    snaps = {c: t.snapshot() for c, t in traders.items()}
    first = next(iter(snaps.values()))
    wallets = {c: s["wallet"] for c, s in snaps.items() if s["wallet"]}
    start = sum(w["start"] for w in wallets.values())
    total = sum(w["total"] for w in wallets.values())
    holds = [w["buy_hold_pct"] for w in wallets.values() if w["buy_hold_pct"] is not None]

    # combined wallet value over time: each coin's value carried forward, then added up
    series = []
    for c, t in traders.items():
        es = t.equity_series()
        if es is not None and len(es):
            series.append(es.rename(c))
    equity, max_dd = [], None
    if series:
        df = pd.concat(series, axis=1).sort_index().ffill()
        for c in df.columns:  # before a coin's first point it still has its starting money
            df[c] = df[c].fillna(wallets.get(c, {}).get("start", 0))
        tot = df.sum(axis=1)
        max_dd = float(-(tot / tot.cummax() - 1).min())
        tot = downsample(tot.to_frame("v"), 600)["v"]
        equity = [[t.isoformat(), float(v)] for t, v in tot.items()]

    statuses = {c: s["status"] for c, s in snaps.items()}
    unfinished = [f"{c}: {st}" for c, st in statuses.items() if not st.startswith(("Running", "Test finished"))]
    status = unfinished[0] if unfinished else first["status"]
    fills = sorted((dict(f, coin=c) for c, s in snaps.items() for f in s["fills"]), key=lambda f: f["time"])
    per_coin = []
    for c, s in snaps.items():
        w = s["wallet"] or {}
        per_coin.append({"coin": c, "start": w.get("start"), "total": w.get("total"),
                         "pnl_pct": w.get("pnl_pct"), "hold_pct": w.get("buy_hold_pct"),
                         "trades": s["n_fills"], "in_position": w.get("in_position"),
                         "price": (s["quote"] or {}).get("mid"), "spread_pct": (s["quote"] or {}).get("spread_pct"),
                         "coins_gain": (s["coins"] or {}).get("gain_pct"), "status": s["status"]})
    out = dict(first)
    out.update({
        "status": status, "coin": "ALL", "multi": True, "per_coin": per_coin,
        "short_term": first.get("short_term"),
        "quote": None, "coins": None,
        "next_decision_at": min((s["next_decision_at"] for s in snaps.values() if s["next_decision_at"]), default=None),
        "now": max((s["now"] for s in snaps.values() if s["now"]), default=None),
        "wallet": {"start": start, "cash": sum(w["cash"] for w in wallets.values()),
                   "coin_qty": None, "coin_value": sum(w["coin_value"] for w in wallets.values()),
                   "total": total, "pnl": total - start, "pnl_pct": total / start - 1 if start else 0,
                   "buy_hold_pct": sum(holds) / len(holds) if holds else None,
                   "in_position": any(w["in_position"] for w in wallets.values()),
                   "holding": sum(1 for w in wallets.values() if w["in_position"]),
                   "fees": sum(w["fees"] for w in wallets.values())},
        "equity": equity, "n_fills": sum(s["n_fills"] for s in snaps.values()), "fills": fills[-300:],
        "log": [f"[{c}] {line}" for c, s in snaps.items() for line in s["log"][-20:]],
    })
    if first.get("past"):
        past = dict(first["past"])
        past.update(trades=sum((s.get("past") or {}).get("trades") or 0 for s in snaps.values()),
                    wins=sum((s.get("past") or {}).get("wins") or 0 for s in snaps.values()),
                    max_drawdown=max_dd)
        if any((s.get("past") or {}).get("trades") is None for s in snaps.values()):
            past["trades"] = None
        out["past"] = past
    return out


# ------------------------------------------------------------------ charts
class Charts:
    """Price data for the chart's LIVE / 1D / 1W / 1M / 3M / 1Y / ALL buttons."""

    WATCH_EVERY = 3.0   # seconds between price checks when watching LIVE without the bot running

    def __init__(self, runner: BotRunner, manager: "BotManager | None" = None):
        self.runner = runner
        self.manager = manager
        self.history = CoinbaseFeed()
        self.watch: dict[tuple, deque] = {}
        self._watch_last: dict[tuple, float] = {}
        self._feeds: dict[str, object] = {}

    def _trader_for(self, coin: str, feed: str, bot: str | None = None):
        if bot:
            b = self.manager.bots.get(bot) if self.manager else None
            t = b.traders.get(coin) if b else None
            return t if t and t.feed.name == feed else None
        t = self.runner.traders.get(coin)
        if t and t.feed.name == feed:
            return t
        return None

    def _watch_quote(self, coin: str, feed: str) -> list[tuple]:
        """Without the bot running, LIVE still works: check the price every few seconds while the chart is open."""
        key = (coin, feed)
        buf = self.watch.setdefault(key, deque(maxlen=1200))
        if time.time() - self._watch_last.get(key, 0) >= self.WATCH_EVERY:
            self._watch_last[key] = time.time()
            if feed not in self._feeds:
                self._feeds[feed] = make_feed(feed, 3600, f"{coin}-USD")
            q = self._feeds[feed].quote(f"{coin}-USD")
            buf.append((q.ts, q.bid, q.ask, q.mid))
        return list(buf)

    def get(self, coin: str, feed: str, rng: str, bot: str | None = None) -> dict:
        coin, rng = coin.upper(), rng.upper()
        if f"{coin}-USD" not in COINS:
            raise ValueError(f"Unsupported coin {coin}")
        if rng != "LIVE" and rng not in RANGES:
            raise ValueError(f"Unknown range {rng}")
        trader = self._trader_for(coin, feed, bot)
        out = {"coin": coin, "range": rng, "label": RANGE_LABELS[rng], "points": [], "bid": [], "ask": [],
               "fills": [], "note": None, "source": None}

        if feed == "past":
            if not trader or trader.result is None:
                out["note"] = "Press Run to test on past prices." if not trader else trader.status
                return out
            if rng == "LIVE":
                out["note"] = "LIVE isn't used for past-price tests. Pick a range, or ALL for the whole test."
                return out
            df = trader.price_frame()
            span = RANGES[rng][0]
            if span:
                df = df[df.index > df.index[-1] - pd.Timedelta(seconds=span)]
            df = downsample(df, 700)
            out["points"] = [[t.isoformat(), float(c)] for t, c in zip(df.index, df["close"])]
            out["source"] = trader.source
            out["label"] = {"ALL": "Whole test"}.get(rng, RANGE_LABELS[rng])
        elif rng == "LIVE":
            if trader:
                ticks = trader.recent_ticks()
            elif feed == "replay":
                out["note"] = "Press Run to start the demo market."
                return out
            else:
                try:
                    ticks = self._watch_quote(coin, feed)
                except (FeedError, SystemExit) as e:
                    out["note"] = f"Can't get live {feed} prices: {str(e).splitlines()[0]}"
                    return out
                out["note"] = None if len(ticks) > 1 else "Collecting live prices… (updates every few seconds)"
            idx = list(range(len(ticks)))
            if len(ticks) > 800:  # keep the chart light
                step = -(-len(ticks) // 800)
                idx = list(range(0, len(ticks), step)) + [len(ticks) - 1]
            out["points"] = [[ticks[i][0].isoformat(), ticks[i][3]] for i in idx]
            out["bid"] = [[ticks[i][0].isoformat(), ticks[i][1]] for i in idx]
            out["ask"] = [[ticks[i][0].isoformat(), ticks[i][2]] for i in idx]
            out["source"] = f"{feed} live prices" if feed != "replay" else "demo market"
        else:
            if feed == "replay":
                if not trader or not trader.last_quote:
                    out["note"] = "Press Run to start the demo market."
                    return out
                df = trader.feed.range_history(f"{coin}-USD", rng, upto=trader.last_quote.ts)
                out["source"] = "demo market, one price per simulated minute"
            else:
                try:
                    df = self.history.range_history(f"{coin}-USD", rng)
                except FeedError as e:
                    out["note"] = f"Can't load price history: {e}"
                    return out
                out["source"] = "price history from Coinbase public data" + (
                    "; latest prices from Robinhood" if trader and feed == "robinhood" else "")
                if trader:  # stitch on the bot's newer live prices so the chart reaches "now"
                    ticks = [t for t in trader.recent_ticks() if df.empty or t[0] > df.index[-1]]
                    if ticks:
                        extra = pd.DataFrame({"close": [t[3] for t in ticks]},
                                             index=pd.DatetimeIndex([t[0] for t in ticks]))
                        df = pd.concat([df[["close"]], extra])
            df = downsample(df, 600)
            out["points"] = [[t.isoformat(), float(c)] for t, c in zip(df.index, df["close"])]

        if trader and out["points"]:
            start, end = pd.Timestamp(out["points"][0][0]), pd.Timestamp(out["points"][-1][0])
            out["fills"] = trader.fills_between(start, end + pd.Timedelta(minutes=1))
        if len(out["points"]) > 1:
            first, last = out["points"][0][1], out["points"][-1][1]
            out["change"], out["change_pct"] = last - first, last / first - 1
        return out


# ------------------------------------------------------------- Robinhood setup
def rh_status() -> dict:
    env = creds.load_env()
    api = env.get("RH_API_KEY", "")
    return {"has_key_pair": bool(env.get("RH_PRIVATE_KEY")),
            "public_key": env.get("RH_PUBLIC_KEY", ""),   # safe to show; the private key never is
            "has_api_key": bool(api),
            "api_key_masked": creds.mask(api) if api else ""}


def rh_generate(body: dict) -> dict:
    if creds.load_env().get("RH_PRIVATE_KEY"):
        if not body.get("replace"):
            raise ValueError("A key pair already exists.")
        if str(body.get("confirm", "")).strip().upper() != "REPLACE":
            raise ValueError("Type REPLACE to confirm. Your current Robinhood API key will stop working.")
    priv, pub = creds.generate_keypair()
    creds.write_env(priv, pub, api_key="")  # a new key pair needs a new API key from Robinhood
    return rh_status()


def rh_save(body: dict) -> dict:
    key = str(body.get("api_key", ""))
    creds.save_api_key(key)
    out = rh_status()
    if not key.strip().startswith("rh-"):
        out["warning"] = "Saved, but Robinhood API keys usually start with \"rh-api-\". Double-check you copied the right one."
    return out


def rh_test(body: dict) -> dict:
    """Fetch a live quote for the selected coin (or each coin, for 'All 3') to prove the key works."""
    try:
        coins = parse_coins(body)
    except ValueError:
        coins = ["BTC"]
    out = rh_status()
    try:
        feed = RobinhoodFeed(*creds.robinhood_credentials())
        quotes = []
        for c in coins:
            q = feed.quote(f"{c}-USD")
            quotes.append({"symbol": f"{c}-USD", "bid": q.bid, "ask": q.ask, "spread_pct": q.spread_pct})
        first = quotes[0]
        out.update(ok=True, quotes=quotes, symbol=first["symbol"], bid=first["bid"], ask=first["ask"],
                   spread_pct=first["spread_pct"])
    except (FeedError, SystemExit, Exception) as e:  # noqa: BLE001 - shown to the user
        msg = str(e).splitlines()[0] if str(e) else type(e).__name__
        if "clock is off" in msg:
            pass
        elif msg.startswith("Access denied"):
            msg = ("Robinhood rejected the key. Check that the API key matches the public key shown "
                   "above, that it's still active, and that it has read permission. (" + msg + ")")
        elif isinstance(e, FeedError) and msg.startswith("HTTP "):
            msg = "Robinhood answered with an error: " + msg
        elif isinstance(e, FeedError):
            msg = "Couldn't reach Robinhood. Check your internet connection. (" + msg + ")"
        out.update(ok=False, error=msg)
    return out


def cb_status() -> dict:
    env = creds.load_env()
    name = env.get("CB_API_KEY_NAME", "")
    return {"connected": bool(name and env.get("CB_API_PRIVATE_KEY")),
            "key_name": (name[:22] + "…" + name[-6:]) if len(name) > 32 else name}


def account_test(exchange: str, accounts) -> dict:
    """Read the real account once, right now, to prove the key works."""
    d = accounts.get(exchange, refresh=True, wait=25)
    if d.get("refreshing") and "cash" not in d and not d.get("error"):
        return {"ok": False, "error": "No answer yet; try again in a moment."}
    if d.get("error"):
        return {"ok": False, "error": d["error"], "account": d if "cash" in d else None}
    return {"ok": True, "account": d}


def system_info(root: Path, background: bool) -> dict:
    from .. import __version__
    return {"version": __version__, "autostart": system.autostart_status(root), "background": background,
            "real_unlocked": real_orders_allowed(), "max_order_usd": max_order_usd(),
            "robinhood": rh_status(), "coinbase": cb_status()}


def make_handler(runner: BotRunner, charts: "Charts | None" = None, manager: "BotManager | None" = None,
                 background: bool = False, shutdown=None):
    manager = manager or BotManager(runner.cfg, runner.root)
    charts = charts or Charts(runner, manager)
    charts.manager = charts.manager or manager
    root = Path(runner.root)

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):  # keep the console quiet
            pass

        def _send(self, code: int, body: bytes, ctype: str) -> None:
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _json(self, obj, code: int = 200) -> None:
            self._send(code, json.dumps(obj, default=str).encode(), "application/json")

        def do_GET(self):
            if self.path in ("/", "/index.html"):
                return self._send(200, (STATIC / "index.html").read_bytes(), "text/html; charset=utf-8")
            if self.path == "/api/ping":
                return self._json({"app": system.APP_NAME, "root": str(root.resolve()), "background": background})
            if self.path == "/api/state":
                return self._json({**runner.state(), "tabs": manager.list()})
            if self.path == "/api/rh":
                return self._json(rh_status())
            if self.path == "/api/system":
                return self._json(system_info(root, background))
            if self.path.startswith("/api/bots/"):
                try:
                    return self._json({**manager.state(self.path.split("/")[3]), "tabs": manager.list()})
                except ValueError as e:
                    return self._json({"error": str(e), "tabs": manager.list()}, 404)
            if self.path == "/api/coins":
                return self._json([{"coin": c, "name": v[0], "note": v[3]} for c, v in COIN_INFO.items()])
            url = urlparse(self.path)
            if url.path == "/api/account":
                q = {k: v[0] for k, v in parse_qs(url.query).items()}
                ex = q.get("exchange", "robinhood")
                if ex not in EXCHANGES:
                    return self._json({"error": "unknown exchange"}, 400)
                return self._json(manager.accounts.get(ex, refresh=q.get("refresh") == "1"))
            if url.path == "/api/chart":
                q = {k: v[0] for k, v in parse_qs(url.query).items()}
                try:
                    return self._json(charts.get(q.get("coin", "BTC"), q.get("feed", "robinhood"),
                                                 q.get("range", "1D"), q.get("bot") or None))
                except (ValueError, SystemExit) as e:
                    return self._json({"error": str(e)}, 400)
            self._send(404, b"not found", "text/plain")

        def do_POST(self):
            # Only accept requests from the dashboard itself
            origin = self.headers.get("Origin")
            host = self.headers.get("Host", "")
            if origin and not origin.endswith("//" + host):
                return self._json({"error": "forbidden"}, 403)
            length = int(self.headers.get("Content-Length") or 0)
            try:
                body = json.loads(self.rfile.read(length) or b"{}")
            except json.JSONDecodeError:
                return self._json({"error": "bad request"}, 400)
            try:
                if self.path == "/api/start":
                    runner.start(body)
                elif self.path == "/api/stop":
                    runner.stop()
                elif self.path == "/api/reset":
                    runner.reset(body)
                elif self.path == "/api/preview":
                    return self._json(runner.preview(body))
                elif self.path == "/api/rh/generate":
                    return self._json(rh_generate(body))
                elif self.path == "/api/rh/save":
                    return self._json(rh_save(body))
                elif self.path == "/api/rh/test":
                    out = rh_test(body)
                    if out.get("ok"):
                        out["account"] = account_test("robinhood", manager.accounts)
                    return self._json(out)
                elif self.path == "/api/cb/save":
                    creds.save_coinbase_key(str(body.get("text", "")), str(body.get("secret", "")))
                    manager.accounts.get("coinbase", refresh=True)
                    return self._json(cb_status())
                elif self.path == "/api/cb/test":
                    return self._json(account_test("coinbase", manager.accounts))
                elif self.path == "/api/autostart":
                    system.set_pref(root, "autostart", bool(body.get("on")))
                    system.sync_autostart(root, bool(manager.bots))
                    return self._json(system_info(root, background))
                elif self.path == "/api/shutdown":
                    if shutdown is None:
                        return self._json({"error": "Shut down isn't available here; close the window instead."}, 400)
                    threading.Thread(target=shutdown, daemon=True).start()
                    return self._json({"ok": True})
                elif self.path == "/api/bots/new":
                    bot = manager.create(body)
                    return self._json({**manager.state(bot.spec.id), "tabs": manager.list()})
                elif self.path.startswith("/api/bots/"):
                    parts = self.path.split("/")
                    if len(parts) != 5:
                        return self._json({"error": "not found"}, 404)
                    bot_id, action = parts[3], parts[4]
                    if action == "save":
                        manager.update(bot_id, body)
                    elif action == "start":
                        manager.start(bot_id)
                    elif action == "stop":
                        manager.stop(bot_id)
                    elif action == "reset":
                        manager.reset(bot_id)
                    elif action == "delete":
                        manager.delete(bot_id, confirm=bool(body.get("confirm")))
                        return self._json({"ok": True, "tabs": manager.list()})
                    else:
                        return self._json({"error": "not found"}, 404)
                    return self._json({**manager.state(bot_id), "tabs": manager.list()})
                else:
                    return self._json({"error": "not found"}, 404)
            except (ValueError, SystemExit) as e:
                return self._json({"error": str(e)}, 400)
            return self._json(runner.state())

    return Handler


def serve(cfg: Config, root: Path, port: int = 8765, open_browser: bool = True, background: bool = False) -> None:
    if system.running_port(root) is not None:
        port = system.running_port(root)
        print(f"The dashboard is already running at http://127.0.0.1:{port}/")
        if open_browser:
            webbrowser.open(f"http://127.0.0.1:{port}/")
        return
    if not system.acquire_instance_lock(root):
        print("Another copy of the dashboard is already starting or running for this folder; not starting a second one.")
        return
    runner = BotRunner(cfg, root)
    manager = BotManager(cfg, root)
    manager.on_change = lambda: system.sync_autostart(root, bool(manager.bots))
    server = None
    stopping = threading.Event()

    def shutdown():
        if stopping.is_set():
            return
        stopping.set()
        print("Shutting down: saving wallets...")
        runner.stop()
        manager.stop_all()
        server.shutdown()

    for p in range(port, port + 20):
        try:
            server = ThreadingHTTPServer(("127.0.0.1", p), make_handler(runner, manager=manager,
                                                                        background=background, shutdown=shutdown))
            port = p
            break
        except OSError:
            continue
    if server is None:
        raise SystemExit("Couldn't find a free port for the dashboard.")
    system.write_info(root, port)
    url = f"http://127.0.0.1:{port}/"
    print(f"Dashboard running at {url}" + (" (background)" if background else ""))
    if not background:
        print("Keep this window open while you use it. Close it (or press Ctrl+C) to shut down.")
    manager.autostart()
    manager.on_change()
    if open_browser:
        threading.Timer(0.8, lambda: webbrowser.open(url)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        if not stopping.is_set():
            print("Shutting down, saving wallets...")
            runner.stop()
            manager.stop_all()
        server.server_close()
        system.clear_info(root)
