"""Per-OS locations, computed without ``QSettings`` (creating one loads the file)."""

from __future__ import annotations

import os
import sys
from pathlib import Path

APP_DIR = "ProtoBench"
SETTINGS_FILE = "ProtoBench.ini"


def config_dir(platform: str = sys.platform, environ: dict[str, str] | None = None) -> Path:
    """Return the per-user configuration folder, where ``QSettings`` IniFormat puts it.

    Windows: ``%APPDATA%``; Linux and macOS: ``$XDG_CONFIG_HOME`` or ``~/.config`` (Qt uses
    ``~/.config`` for IniFormat on macOS too).
    """
    env = dict(os.environ) if environ is None else environ
    if platform == "win32":
        base = env.get("APPDATA") or str(Path.home() / "AppData" / "Roaming")
        return Path(base) / APP_DIR
    xdg = env.get("XDG_CONFIG_HOME", "")
    base_path = Path(xdg) if xdg and Path(xdg).is_absolute() else Path.home() / ".config"
    return base_path / APP_DIR


def settings_path(platform: str = sys.platform, environ: dict[str, str] | None = None) -> Path:
    """Return the default settings profile file."""
    return config_dir(platform, environ) / SETTINGS_FILE
