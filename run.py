#!/usr/bin/env python3
"""Command line for the simulation framework. Nothing here places real orders.

Examples:
  python run.py backtest                          # default strategy on a simulated market
  python run.py backtest -s breakout --seed 7     # another strategy, another market
  python run.py compare                           # all strategies side by side
  python run.py montecarlo --runs 300             # hundreds of simulated markets
  python run.py download --symbol BTC/USDT        # real history (on your machine)
  python run.py backtest --csv data/BTC_USDT_1h.csv
  python run.py montecarlo --csv data/BTC_USDT_1h.csv   # reshuffled real history
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

import pandas as pd

from tradebot.config import load_config
from tradebot.data import download_ohlcv, generate_synthetic, load_csv, save_csv
from tradebot.engine import Backtester
from tradebot.metrics import compute_metrics
from tradebot.montecarlo import format_summary, run_montecarlo, summarize
from tradebot.report import (comparison_table, plot_comparison, plot_montecarlo,
                             save_backtest, summary_text)
from tradebot.strategies import STRATEGIES, make_strategy

ROOT = Path(__file__).resolve().parent


def get_data(cfg, args):
    csv = args.csv or (cfg.data.csv_path if cfg.data.source == "csv" else None)
    if csv:
        df = load_csv(csv)
        print(f"Loaded {len(df):,} bars from {csv}")
        return df, Path(csv).stem
    seed = args.seed if args.seed is not None else cfg.data.seed
    df = generate_synthetic(bars=cfg.data.bars, timeframe=cfg.data.timeframe,
                            start_price=cfg.data.start_price, seed=seed)
    print(f"Simulated market: {len(df):,} {cfg.data.timeframe} bars (seed {seed})")
    return df, f"synthetic_seed{seed}"


def run_one(cfg, name, df):
    strat = make_strategy(name, cfg.params_for(name))
    res = Backtester(cfg).run(strat, df)
    res.metrics = compute_metrics(res)
    return res


def stamp():
    return time.strftime("%Y%m%d-%H%M%S")


# --------------------------------------------------------------------- commands
def cmd_backtest(cfg, args):
    df, label = get_data(cfg, args)
    name = args.strategy or cfg.strategy
    res = run_one(cfg, name, df)
    print()
    print(summary_text(res))
    out = save_backtest(res, Path(cfg.output_dir) / f"backtest_{name}_{label}_{stamp()}")
    print(f"\nSaved: {out}/ (chart.png, trades.csv, fills.csv, equity.csv, summary.json)")


def cmd_compare(cfg, args):
    df, label = get_data(cfg, args)
    names = args.strategies.split(",") if args.strategies else list(STRATEGIES)
    results = [run_one(cfg, n, df) for n in names]
    table = comparison_table(results)
    print()
    with pd.option_context("display.max_colwidth", 40, "display.width", 200):
        print(table.to_string())
    out = Path(cfg.output_dir) / f"compare_{label}_{stamp()}"
    out.mkdir(parents=True, exist_ok=True)
    table.to_csv(out / "comparison.csv")
    plot_comparison(results, out / "comparison.png")
    for res in results:
        save_backtest(res, out / res.strategy.split("(")[0])
    print(f"\nSaved: {out}/")


def cmd_montecarlo(cfg, args):
    if args.runs:
        cfg.montecarlo.runs = args.runs
    if args.strategies:
        cfg.montecarlo.strategies = args.strategies.split(",")
    if args.workers is not None:
        cfg.montecarlo.workers = args.workers
    source = None
    csv = args.csv or (cfg.data.csv_path if cfg.montecarlo.method == "bootstrap" else None)
    if csv:
        source = load_csv(csv)
        print(f"Bootstrapping {cfg.montecarlo.runs} paths from {len(source):,} real bars in {csv}")
    else:
        print(f"Simulating {cfg.montecarlo.runs} markets of {cfg.data.bars:,} "
              f"{cfg.data.timeframe} bars each")
    print(f"Strategies: {', '.join(cfg.montecarlo.strategies)}")

    t0 = time.time()

    def progress(done, total):
        if done == total or done % max(1, total // 20) == 0:
            print(f"\r  {done}/{total} markets done ({time.time() - t0:.0f}s)", end="", flush=True)

    runs = run_montecarlo(cfg, source_df=source, progress=progress)
    print()
    summary = summarize(runs)
    print()
    with pd.option_context("display.width", 200):
        print(format_summary(summary).to_string())

    out = Path(cfg.output_dir) / f"montecarlo_{stamp()}"
    out.mkdir(parents=True, exist_ok=True)
    runs.to_csv(out / "all_runs.csv", index=False)
    summary.to_csv(out / "summary.csv")
    format_summary(summary).to_csv(out / "summary_formatted.csv")
    plot_montecarlo(runs, out / "distribution.png")
    print(f"\nSaved: {out}/ (summary.csv, all_runs.csv, distribution.png)")


def cmd_download(cfg, args):
    df = download_ohlcv(args.exchange, args.symbol, args.timeframe, args.since, args.until)
    out = args.out or f"data/{args.symbol.replace('/', '_')}_{args.timeframe}.csv"
    save_csv(df, out)
    print(f"Saved {len(df):,} bars to {out}")


def cmd_generate(cfg, args):
    seed = args.seed if args.seed is not None else cfg.data.seed
    df = generate_synthetic(bars=cfg.data.bars, timeframe=cfg.data.timeframe,
                            start_price=cfg.data.start_price, seed=seed)
    out = args.out or f"data/synthetic_seed{seed}.csv"
    save_csv(df, out)
    print(f"Saved {len(df):,} simulated bars to {out}")


def _paper_setup(cfg, args):
    """Turn config.toml [paper] plus command-line overrides into settings, a strategy and a wallet folder."""
    from tradebot.live.feeds import FEED_FEES, parse_interval
    from tradebot.live.paper import PaperSettings, wallet_dir

    feed_name = getattr(args, "feed", None) or cfg.paper.feed
    secs = parse_interval(getattr(args, "timeframe", None) or cfg.paper.timeframe)
    symbol = (getattr(args, "symbol", None) or cfg.paper.symbol).upper()
    name = getattr(args, "strategy", None) or cfg.paper.strategy or cfg.strategy
    fee = cfg.paper.fee_rate if feed_name != "coinbase" or cfg.paper.fee_rate else FEED_FEES["coinbase"]
    settings = PaperSettings(symbol=symbol, interval_seconds=secs,
                             starting_balance=args.balance or cfg.paper.starting_balance,
                             fee_rate=fee, poll_seconds=cfg.paper.poll_seconds or None,
                             history_bars=cfg.paper.history_bars)
    root = Path(cfg.paper.state_dir)
    root = root if root.is_absolute() else ROOT / root
    from tradebot.presets import PRESET_VERSION
    return feed_name, settings, name, wallet_dir(root, feed_name, symbol, secs, f"{name}_{PRESET_VERSION}")


def cmd_paper(cfg, args):
    from tradebot.live.feeds import make_feed
    from tradebot.live.paper import PaperTrader

    from tradebot.presets import preset_params
    feed_name, settings, name, folder = _paper_setup(cfg, args)
    strategy = make_strategy(name, preset_params(name, settings.interval_seconds))
    feed = make_feed(feed_name, settings.interval_seconds, settings.symbol, seed=args.seed)
    reset = args.reset or feed_name == "replay"   # replays always start fresh
    trader = PaperTrader(cfg, settings, feed, strategy, folder, reset=reset)
    trader.run()
    print()
    print(trader.status_text())


def cmd_paper_status(cfg, args):
    from tradebot.live.feeds import FeedError, make_feed
    from tradebot.live.paper import status_text_from_state

    feed_name, settings, name, folder = _paper_setup(cfg, args)
    quote = None
    if args.live and (folder / "state.json").exists() and feed_name != "replay":
        try:
            quote = make_feed(feed_name, settings.interval_seconds, settings.symbol).quote(settings.symbol)
        except (FeedError, SystemExit) as e:
            print(f"(couldn't fetch a live price: {e}; showing last saved)")
    print(status_text_from_state(folder / "state.json", quote))
    print(f"\nDetails: {folder}  (fills.csv, trades.csv, equity.csv, log.txt)")


def cmd_rh_keygen(cfg, args):
    from tradebot.live.credentials import ENV_FILE, generate_keypair, load_env, write_env

    if load_env().get("RH_PRIVATE_KEY") and not args.force:
        pub = load_env().get("RH_PUBLIC_KEY", "(not saved)")
        print(f"A key already exists in {ENV_FILE}.\nPublic key: {pub}\n"
              "Use --force to replace it (you'd then need to register the new public key with Robinhood).")
        return
    priv, pub = generate_keypair()
    write_env(priv, pub)
    print(f"""
New key pair created. Private key saved to:
  {ENV_FILE}
(keep that file private; never share or upload it)

Your PUBLIC key (safe to share; Robinhood needs this):

  {pub}

Next steps:
  1. On a computer, log in at robinhood.com (the classic web version).
  2. Go to your crypto account settings and find the API / credentials section.
  3. Add a key, paste the public key above, and give it READ-ONLY permissions
     (market data / quotes). This bot never places orders, so do NOT enable trading.
  4. Robinhood will show you an API key. Open the .env file above and paste it
     after RH_API_KEY=
  5. Run: python run.py rh-test   (or option T in tools.bat)
""")


def cmd_rh_test(cfg, args):
    from tradebot.live.credentials import robinhood_credentials
    from tradebot.live.feeds import FeedError, RobinhoodFeed

    feed = RobinhoodFeed(*robinhood_credentials())
    try:
        q = feed.quote(args.symbol or cfg.paper.symbol)
    except FeedError as e:
        raise SystemExit(f"Request failed: {e}")
    print(f"Connected to Robinhood. {args.symbol or cfg.paper.symbol} at {q.ts:%H:%M:%S} UTC:")
    print(f"  buy price (ask)  ${q.ask:,.2f}")
    print(f"  sell price (bid) ${q.bid:,.2f}")
    print(f"  spread           {q.spread_pct:.3%}  (what a round trip costs you on Robinhood)")


def cmd_optimize(cfg, args):
    """Tune strategies on one period, check them on a later one, at realistic costs."""
    from tradebot import optimize as O

    coins = [c.strip().upper() for c in args.coins.split(",")]
    hourly = {}
    for c in coins:
        path = ROOT / "data" / f"{c}_USD_1h.csv.gz"
        if not path.exists():
            raise SystemExit(f"No price history for {c} at {path}")
        hourly[c] = load_csv(path)
    ivs = args.intervals.split(",")
    strategies = args.strategies.split(",") if args.strategies else list(O.GRIDS)
    fee = args.round_trip / 2
    print(f"Coins {', '.join(coins)} | intervals {', '.join(ivs)} | cost {args.round_trip:.2%} per buy+sell")
    print(f"Tune on {args.tune_start} to {args.split}; check on {args.split} onward (never used for tuning).")
    data = O.prepare_data(hourly, ivs, args.tune_start, args.split)
    rep = O.run_all(data, coins, ivs, strategies, fee=fee, workers=args.workers)
    summary = O.summarize(rep.check)
    show = summary.copy()
    for col in ("avg_return", "avg_hold", "avg_coin_gain", "worst_drawdown", "in_market"):
        show[col] = (show[col] * 100).round(1).astype(str) + "%"
    show["sharpe"] = show["sharpe"].round(2)
    show["trades_per_year"] = show["trades_per_year"].round(1)
    show["beat_hold"] = show["beat_hold"].astype(str) + "/" + show["coins"].astype(str)
    print("\nRESULTS ON THE CHECK PERIOD (best first):")
    with pd.option_context("display.width", 250, "display.max_colwidth", 80):
        print(show.drop(columns=["coins"]).to_string(index=False))
    out = Path(cfg.output_dir) / f"optimize_{stamp()}"
    out.mkdir(parents=True, exist_ok=True)
    summary.to_csv(out / "check_summary.csv", index=False)
    rep.check.to_csv(out / "check_per_coin.csv", index=False)
    rep.tune.drop(columns=["pkey"]).to_csv(out / "tune_all.csv", index=False)
    print(f"\nSaved: {out}/")


def _log_to_file() -> None:
    """In the background there's no console (pythonw): send all output to bots/dashboard.log."""
    import sys
    log = ROOT / "bots" / "dashboard.log"
    log.parent.mkdir(exist_ok=True)
    if log.exists() and log.stat().st_size > 5_000_000:
        log.replace(log.with_suffix(".old.log"))
    f = open(log, "a", encoding="utf-8", buffering=1)  # noqa: SIM115 - lives as long as the process
    sys.stdout = sys.stderr = f
    import datetime
    print(f"\n===== dashboard started {datetime.datetime.now():%Y-%m-%d %H:%M:%S} =====")


def cmd_web(cfg, args):
    from tradebot.web.server import serve
    if args.background:
        _log_to_file()
    serve(cfg, ROOT, port=args.port, open_browser=not (args.no_browser or args.background),
          background=args.background)


def cmd_open(cfg, args):
    from tradebot.system import open_dashboard
    open_dashboard(ROOT, browser=not args.no_browser)


def cmd_stop(cfg, args):
    from tradebot.system import stop_background
    print("Stopped the background dashboard and its bots (wallets saved)." if stop_background(ROOT)
          else "The dashboard isn't running.")


def cmd_list(cfg, args):
    for name, cls in STRATEGIES.items():
        doc = (cls.__doc__ or "").strip().splitlines()[0]
        print(f"  {name:<15} {doc}")
        p = cfg.params_for(name)
        if p:
            print(f"  {'':<15} config: {json.dumps(p)}")


# ------------------------------------------------------------------------- main
def main(argv=None):
    from tradebot import __version__
    p = argparse.ArgumentParser(description="Crypto trading bot: simulator, dashboard and live bots.")
    p.add_argument("--version", action="version", version=f"cryptobot {__version__}")
    p.add_argument("--config", default=str(ROOT / "config.toml"))
    p.add_argument("--balance", type=float, help="override starting balance")
    sub = p.add_subparsers(dest="cmd", required=True)

    def data_args(sp):
        sp.add_argument("--csv", help="use real candles from a CSV instead of a simulated market")
        sp.add_argument("--seed", type=int, help="which simulated market to generate")

    sp = sub.add_parser("backtest", help="run one strategy and save a full report")
    sp.add_argument("-s", "--strategy")
    data_args(sp)

    sp = sub.add_parser("compare", help="run several strategies on the same data")
    sp.add_argument("--strategies", help="comma-separated (default: all)")
    data_args(sp)

    sp = sub.add_parser("montecarlo", help="test strategies across many markets")
    sp.add_argument("--runs", type=int)
    sp.add_argument("--strategies", help="comma-separated")
    sp.add_argument("--workers", type=int, help="processes to use (0 = all cores)")
    sp.add_argument("--csv", help="bootstrap from this real history instead of simulating")

    sp = sub.add_parser("download", help="download real candles via ccxt (needs internet)")
    sp.add_argument("--exchange", default="binance")
    sp.add_argument("--symbol", default="BTC/USDT")
    sp.add_argument("--timeframe", default="1h")
    sp.add_argument("--since", default="2023-01-01")
    sp.add_argument("--until")
    sp.add_argument("--out")

    sp = sub.add_parser("generate", help="save a simulated market to CSV")
    sp.add_argument("--seed", type=int)
    sp.add_argument("--out")

    sub.add_parser("list", help="list available strategies")

    sp = sub.add_parser("paper", help="paper trade: live prices, simulated money")
    sp.add_argument("--feed", choices=["robinhood", "coinbase", "replay"])
    sp.add_argument("-s", "--strategy")
    sp.add_argument("--symbol", help="e.g. BTC-USD, ETH-USD, DOGE-USD")
    sp.add_argument("--timeframe", help="how often to decide, e.g. 30s, 15m, 1h, 1d6h")
    sp.add_argument("--seed", type=int, default=7, help="replay feed only: which simulated market")
    sp.add_argument("--reset", action="store_true", help="throw away the saved paper account and start fresh")

    sp = sub.add_parser("paper-status", help="show the paper account")
    sp.add_argument("--feed", choices=["robinhood", "coinbase", "replay"])
    sp.add_argument("-s", "--strategy")
    sp.add_argument("--symbol")
    sp.add_argument("--timeframe")
    sp.add_argument("--live", action="store_true", help="value it at the current live price")

    sp = sub.add_parser("rh-keygen", help="create the key pair for Robinhood's API")
    sp.add_argument("--force", action="store_true")

    sp = sub.add_parser("rh-test", help="check your Robinhood API key by fetching one price")
    sp.add_argument("--symbol")

    sp = sub.add_parser("optimize", help="tune strategies on real history and check them on unseen data")
    sp.add_argument("--coins", default="BTC,ETH,DOGE")
    sp.add_argument("--intervals", default="1h,4h,1d")
    sp.add_argument("--strategies", help="comma-separated (default: all tunable)")
    sp.add_argument("--round-trip", type=float, default=0.019, help="cost of a buy+sell, e.g. 0.019 = 1.9%%")
    sp.add_argument("--tune-start", default="2019-07-06")
    sp.add_argument("--split", default="2024-01-01", help="tune before this date, check after")
    sp.add_argument("--workers", type=int, default=0)

    sp = sub.add_parser("web", help="open the web dashboard")
    sp.add_argument("--port", type=int, default=8765)
    sp.add_argument("--no-browser", action="store_true")
    sp.add_argument("--background", action="store_true",
                    help="no window, no browser; output goes to bots/dashboard.log (used at Windows sign-in)")
    sp = sub.add_parser("open", help="start the dashboard in the background if needed, and open it")
    sp.add_argument("--no-browser", action="store_true")
    sub.add_parser("stop", help="shut down the background dashboard and its scheduled bots")

    args = p.parse_args(argv)
    cfg = load_config(args.config)
    if args.balance:
        cfg.account.starting_balance = args.balance
    if not Path(cfg.output_dir).is_absolute():
        cfg.output_dir = str(ROOT / cfg.output_dir)

    {"backtest": cmd_backtest, "compare": cmd_compare, "montecarlo": cmd_montecarlo,
     "download": cmd_download, "generate": cmd_generate, "list": cmd_list,
     "paper": cmd_paper, "paper-status": cmd_paper_status,
     "rh-keygen": cmd_rh_keygen, "rh-test": cmd_rh_test, "web": cmd_web, "open": cmd_open, "stop": cmd_stop,
     "optimize": cmd_optimize}[args.cmd](cfg, args)


if __name__ == "__main__":
    sys.exit(main())
