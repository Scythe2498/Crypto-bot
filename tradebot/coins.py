"""The coins the bot knows about. Add a coin here (and its history in data/) to make it available.

All of these are tradable on Robinhood Crypto in the US (as of November 2026), and have
hourly price history bundled in data/. BTC, ETH and DOGE also have 1-minute history.
"""

from __future__ import annotations

# ticker: (name, demo start price, demo volatility multiplier, note)
COIN_INFO: dict[str, tuple[str, float, float, str]] = {
    "BTC": ("Bitcoin", 90000.0, 1.0, ""),
    "ETH": ("Ethereum", 3000.0, 1.25, ""),
    "DOGE": ("Dogecoin", 0.15, 1.8, ""),
    "SOL": ("Solana", 150.0, 1.5, ""),
    "XRP": ("XRP", 2.0, 1.4, ""),
    "ADA": ("Cardano", 0.5, 1.5, ""),
    "BCH": ("Bitcoin Cash", 400.0, 1.3, ""),
    "ZEC": ("Zcash", 50.0, 1.7, ""),
    "BNB": ("BNB", 600.0, 1.0, "not tradable on Robinhood in New York"),
}

ALL_COINS: list[str] = list(COIN_INFO)
SYMBOLS: dict[str, tuple[float, float]] = {f"{c}-USD": (v[1], v[2]) for c, v in COIN_INFO.items()}


def parse_coins(body: dict) -> list[str]:
    """Coins requested by the dashboard: a 'coins' list, or a single 'coin' ('ALL' = every coin)."""
    raw = body.get("coins")
    if raw:
        coins = [str(c).upper() for c in raw]
    else:
        c = str(body.get("coin", "BTC")).upper()
        coins = list(ALL_COINS) if c == "ALL" else [c]
    seen = []
    for c in coins:
        if c not in COIN_INFO:
            raise ValueError(f"Unsupported coin {c}")
        if c not in seen:
            seen.append(c)
    if not seen:
        raise ValueError("Pick at least one coin")
    return seen
