"""Exchange API credentials (Robinhood and Coinbase), stored in a local .env file.

Robinhood's Crypto Trading API authenticates with an Ed25519 key pair:
  1. You generate a key pair on your own computer (dashboard, or `run.py rh-keygen`).
  2. You paste the PUBLIC key into Robinhood's API credentials page and pick
     which actions the key may perform. Choose read-only actions only.
  3. Robinhood gives you an API key, which is saved in .env next to the private key.

The private key never leaves your computer: it isn't sent to Robinhood, and the
dashboard never sends it to the browser.
"""

from __future__ import annotations

import base64
import os
import re
from pathlib import Path

ENV_FILE = Path(__file__).resolve().parents[2] / ".env"


def _env_path(path: Path | None) -> Path:
    return Path(path) if path else ENV_FILE  # looked up at call time, so tests can repoint it


def load_env(path: Path | None = None) -> dict[str, str]:
    """Read KEY=VALUE lines from .env (if present). Real environment variables win."""
    path = _env_path(path)
    values = _file_values(path)
    for k in ("RH_API_KEY", "RH_PRIVATE_KEY", "CB_API_KEY_NAME", "CB_API_PRIVATE_KEY"):
        if os.environ.get(k):
            values[k] = os.environ[k]
    if values.get("RH_PRIVATE_KEY") and not values.get("RH_PUBLIC_KEY"):
        try:
            values["RH_PUBLIC_KEY"] = public_key_for(values["RH_PRIVATE_KEY"])
        except Exception:  # noqa: BLE001 - a broken key is reported when it's used
            pass
    return values


def robinhood_credentials() -> tuple[str, str]:
    env = load_env()
    api_key, private_key = env.get("RH_API_KEY", ""), env.get("RH_PRIVATE_KEY", "")
    if not private_key:
        raise SystemExit("Robinhood key not set up yet. Run tools.bat and choose K "
                         "(or run `python run.py rh-keygen`).")
    if not api_key:
        raise SystemExit("Robinhood API key missing. Run tools.bat and choose K, "
                         "or paste it after RH_API_KEY= in the .env file.")
    return api_key, private_key


def _seed(private_key_b64: str) -> bytes:
    raw = base64.b64decode(private_key_b64)
    return raw[:32] if len(raw) == 64 else raw


def public_key_for(private_key_b64: str) -> str:
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

    sk = Ed25519PrivateKey.from_private_bytes(_seed(private_key_b64))
    return base64.b64encode(sk.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)).decode()


def generate_keypair() -> tuple[str, str]:
    """Return (private_key_b64, public_key_b64) for a new Ed25519 key pair."""
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    from cryptography.hazmat.primitives.serialization import Encoding, NoEncryption, PrivateFormat, PublicFormat

    sk = Ed25519PrivateKey.generate()
    priv = sk.private_bytes(Encoding.Raw, PrivateFormat.Raw, NoEncryption())
    pub = sk.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
    return base64.b64encode(priv).decode(), base64.b64encode(pub).decode()


ENV_ORDER = ["RH_API_KEY", "RH_PRIVATE_KEY", "RH_PUBLIC_KEY", "CB_API_KEY_NAME", "CB_API_PRIVATE_KEY"]


def _file_values(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                values[k.strip()] = v.strip().strip('"').strip("'")
    return values


def update_env(updates: dict[str, str], path: Path | None = None) -> None:
    """Change some keys in .env and keep every other key as it was."""
    path = _env_path(path)
    values = _file_values(path)
    values.update(updates)
    lines = ["# API credentials for the crypto bot. KEEP THIS FILE PRIVATE. Never share or upload it."]
    for k in ENV_ORDER + sorted(set(values) - set(ENV_ORDER)):
        if k not in values:
            continue
        if k == "RH_PUBLIC_KEY":
            lines.append("# The Robinhood public key is what you paste into Robinhood. It's safe to share.")
        if k == "CB_API_KEY_NAME":
            lines.append("# Coinbase (Advanced Trade / CDP) key. Create it with View permission only.")
        lines.append(f"{k}={values[k]}")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def write_env(private_key_b64: str, public_key_b64: str, api_key: str | None = None,
              path: Path | None = None) -> None:
    updates = {"RH_PRIVATE_KEY": private_key_b64, "RH_PUBLIC_KEY": public_key_b64}
    if api_key is not None:
        updates["RH_API_KEY"] = api_key
    elif "RH_API_KEY" not in _file_values(_env_path(path)):
        updates["RH_API_KEY"] = ""
    update_env(updates, path)


# ------------------------------------------------------------------------ Coinbase
def coinbase_credentials(path: Path | None = None) -> tuple[str, str]:
    env = load_env(path)
    name, secret = env.get("CB_API_KEY_NAME", ""), env.get("CB_API_PRIVATE_KEY", "")
    if not name or not secret:
        raise SystemExit("Coinbase key not set up yet. Add it under Settings -> Connections on the dashboard.")
    return name, secret.replace("\\n", "\n")


def save_coinbase_key(text: str, secret: str = "", path: Path | None = None) -> str:
    """Accept the JSON file Coinbase downloads ({"name": ..., "privateKey": ...}) or a key name + secret.

    Returns the key name. Only EC (ECDSA) keys work with Coinbase's trading API."""
    import json

    text = (text or "").strip()
    name = text
    if text.startswith("{"):
        try:
            d = json.loads(text)
        except json.JSONDecodeError:
            raise ValueError("That isn't valid JSON. Paste the whole contents of the key file Coinbase downloaded.")
        name = str(d.get("name") or d.get("id") or "").strip()
        secret = str(d.get("privateKey") or d.get("private_key") or "")
    secret = (secret or "").replace("\\n", "\n").strip()
    if not name or not secret:
        raise ValueError("Paste the key file contents (it has a \"name\" and a \"privateKey\").")
    if "BEGIN EC PRIVATE KEY" not in secret and "BEGIN PRIVATE KEY" not in secret:
        raise ValueError("That private key isn't an ECDSA key. When creating the key on Coinbase, open "
                         "Advanced settings and choose ECDSA as the signature algorithm.")
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    try:
        key = serialization.load_pem_private_key(secret.encode(), password=None)
    except ValueError:
        raise ValueError("Couldn't read that private key. Copy it again from the downloaded file.")
    if not isinstance(key, ec.EllipticCurvePrivateKey):
        raise ValueError("That private key isn't an ECDSA key; choose ECDSA when creating the Coinbase key.")
    update_env({"CB_API_KEY_NAME": name, "CB_API_PRIVATE_KEY": secret.replace("\n", "\\n")}, path)
    return name


def save_api_key(api_key: str, path: Path | None = None) -> None:
    api_key = api_key.strip()
    if not api_key or len(api_key) > 200 or re.search(r"\s", api_key) or not api_key.isprintable():
        raise ValueError("That doesn't look like an API key. Copy it again from Robinhood.")
    env = load_env(path)
    if not env.get("RH_PRIVATE_KEY"):
        raise ValueError("Create a key pair first (step 1).")
    write_env(env["RH_PRIVATE_KEY"], env.get("RH_PUBLIC_KEY") or public_key_for(env["RH_PRIVATE_KEY"]),
              api_key=api_key, path=path)


def mask(value: str) -> str:
    return value[:7] + "…" + value[-4:] if len(value) > 14 else "…" + value[-4:]
