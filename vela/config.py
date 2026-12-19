"""Load config.toml (user file overrides packaged defaults)."""

from __future__ import annotations

import os
import sys
import tomllib
from pathlib import Path
from typing import Any

DEFAULTS_FILE = Path(__file__).resolve().parent / "default_config.toml"


def user_config_dir() -> Path:
    if sys.platform == "win32":
        base = Path(os.environ.get("APPDATA", Path.home() / "AppData/Roaming"))
    else:
        base = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config"))
    return base / "vela"


def _merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    out = dict(base)
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = _merge(out[key], value)
        else:
            out[key] = value
    return out


def load_config(path: Path | None = None) -> dict[str, Any]:
    with open(DEFAULTS_FILE, "rb") as f:
        config = tomllib.load(f)
    user_file = path or user_config_dir() / "config.toml"
    if user_file.is_file():
        with open(user_file, "rb") as f:
            config = _merge(config, tomllib.load(f))
    return config
