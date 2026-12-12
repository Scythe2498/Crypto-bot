"""tradebot: a crypto trading bot with a simulator, a dashboard and optional live trading.

Strategies are tested against a simulated exchange. Real orders are only possible through
tradebot/live/accounts.py, and only when config.toml [live] allow_real_orders is true.

The version number lives in the VERSION file at the top of the project, so it can be read
straight from the GitHub repo to check for updates.
"""

from pathlib import Path


def _read_version() -> str:
    try:
        return (Path(__file__).resolve().parents[1] / "VERSION").read_text(encoding="utf-8").strip()
    except OSError:
        return "0.0.0"


__version__ = _read_version()
