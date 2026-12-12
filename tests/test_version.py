"""The VERSION file is what update checks read from GitHub, so keep it simple and valid."""
import re
from pathlib import Path

import tradebot

ROOT = Path(__file__).resolve().parents[1]


def test_version_file_is_plain_semver():
    text = (ROOT / "VERSION").read_text(encoding="utf-8")
    assert re.fullmatch(r"\d+\.\d+\.\d+\n?", text), "VERSION must be just MAJOR.MINOR.PATCH"


def test_package_reports_the_version_file():
    assert tradebot.__version__ == (ROOT / "VERSION").read_text(encoding="utf-8").strip()
