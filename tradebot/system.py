"""Running the dashboard in the background, and starting it when you sign in to Windows.

* `run.py web --background` runs the dashboard and every scheduled bot with no window.
* `run.py open` (what start.bat does) starts that background process if it isn't running
  yet, then opens the dashboard in your browser.
* "Start with Windows" adds one entry under your user's Run key in the registry
  (HKEY_CURRENT_USER\\Software\\Microsoft\\Windows\\CurrentVersion\\Run). It needs no admin
  rights, and you can also see/disable it in Task Manager -> Startup apps.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
import urllib.request
import webbrowser
from pathlib import Path

APP_NAME = "CryptoPaperTrader"
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
DEFAULT_PORT = 8765


def supported() -> bool:
    return sys.platform == "win32"


def state_dir(root: Path) -> Path:
    d = Path(root) / "bots"
    d.mkdir(parents=True, exist_ok=True)
    return d


# ------------------------------------------------------------------ settings
def _prefs_file(root: Path) -> Path:
    return state_dir(root) / "settings.json"


def prefs(root: Path) -> dict:
    try:
        return {"autostart": True, **json.loads(_prefs_file(root).read_text())}
    except (OSError, json.JSONDecodeError):
        return {"autostart": True}


def set_pref(root: Path, key: str, value) -> None:
    p = prefs(root)
    p[key] = value
    _prefs_file(root).write_text(json.dumps(p, indent=2))


# ------------------------------------------------------------------ autostart
def pythonw() -> Path:
    exe = Path(sys.executable)
    w = exe.with_name("pythonw.exe")
    return w if w.exists() else exe


def autostart_command(root: Path) -> str:
    return f'"{pythonw()}" "{Path(root) / "run.py"}" web --background'


def autostart_registered() -> bool:
    if not supported():
        return False
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as k:
            winreg.QueryValueEx(k, APP_NAME)
            return True
    except OSError:
        return False


def set_autostart(on: bool, root: Path) -> None:
    if not supported():
        return
    import winreg
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as k:
        if on:
            winreg.SetValueEx(k, APP_NAME, 0, winreg.REG_SZ, autostart_command(root))
        else:
            try:
                winreg.DeleteValue(k, APP_NAME)
            except FileNotFoundError:
                pass


def sync_autostart(root: Path, have_bots: bool) -> None:
    """Start with Windows only while there are scheduled bots (and the setting is on)."""
    if not supported():
        return
    want = bool(prefs(root).get("autostart", True)) and have_bots
    try:
        if want != autostart_registered():
            set_autostart(want, root)
    except OSError:
        pass


def autostart_status(root: Path) -> dict:
    return {"supported": supported(), "setting": bool(prefs(root).get("autostart", True)),
            "registered": autostart_registered()}


# ------------------------------------------------------------- one at a time
_lock_handle = None


def acquire_instance_lock(root: Path) -> bool:
    """Only one dashboard per folder, so a bot can never run (and trade) twice.

    Held until the process exits; the operating system releases it even after a crash."""
    global _lock_handle
    f = open(state_dir(root) / "dashboard.lock", "a+")  # noqa: SIM115 - kept open on purpose
    try:
        if supported():
            import msvcrt
            f.seek(0)
            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        f.close()
        return False
    _lock_handle = f
    return True


# ---------------------------------------------------------------- background
def _info_file(root: Path) -> Path:
    return state_dir(root) / "dashboard.json"


def write_info(root: Path, port: int) -> None:
    _info_file(root).write_text(json.dumps({"port": port, "pid": os.getpid(), "root": str(Path(root).resolve())}))


def clear_info(root: Path) -> None:
    try:
        d = json.loads(_info_file(root).read_text())
        if d.get("pid") == os.getpid():
            _info_file(root).unlink()
    except (OSError, json.JSONDecodeError):
        pass


def ping(port: int, timeout: float = 1.5) -> dict | None:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/ping", timeout=timeout) as r:
            d = json.loads(r.read().decode())
            return d if d.get("app") == APP_NAME else None
    except (OSError, ValueError):
        return None


def running_port(root: Path) -> int | None:
    """Port of this folder's dashboard if it's already running."""
    ports = [DEFAULT_PORT]
    try:
        ports.insert(0, int(json.loads(_info_file(root).read_text())["port"]))
    except (OSError, ValueError, KeyError, json.JSONDecodeError):
        pass
    me = str(Path(root).resolve())
    for p in dict.fromkeys(ports):
        d = ping(p)
        if d and d.get("root") == me:
            return p
    return None


def launch_background(root: Path) -> None:
    cmd = [str(pythonw()), str(Path(root) / "run.py"), "web", "--background"]
    kw = {"cwd": str(root), "stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL}
    if supported():
        kw["creationflags"] = (subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
                               | getattr(subprocess, "CREATE_NO_WINDOW", 0))
    else:
        kw["start_new_session"] = True
    subprocess.Popen(cmd, **kw)  # noqa: S603 - our own interpreter and script


def open_dashboard(root: Path, wait: float = 45.0, browser: bool = True) -> int:
    port = running_port(root)
    if port is None:
        print("Starting the dashboard in the background...")
        launch_background(root)
        deadline = time.time() + wait
        while port is None and time.time() < deadline:
            time.sleep(0.5)
            port = running_port(root)
        if port is None:
            log = state_dir(root) / "dashboard.log"
            tail = log.read_text(encoding="utf-8", errors="replace")[-2000:] if log.exists() else "(no log yet)"
            raise SystemExit("The dashboard didn't start. The end of its log (bots/dashboard.log):\n\n" + tail)
    url = f"http://127.0.0.1:{port}/"
    print(f"Dashboard: {url}  (running in the background; it keeps going after this window closes)")
    if browser:
        webbrowser.open(url)
    return port


def stop_background(root: Path) -> bool:
    port = running_port(root)
    if port is None:
        return False
    req = urllib.request.Request(f"http://127.0.0.1:{port}/api/shutdown", data=b"{}", method="POST",
                                 headers={"Content-Type": "application/json"})
    try:
        urllib.request.urlopen(req, timeout=30).read()
    except OSError:
        pass
    return True
