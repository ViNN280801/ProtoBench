"""Access to the bundled resources (locales, themes, actions, licences, icons)."""

from __future__ import annotations

import sys
from pathlib import Path


def resources_dir() -> Path:
    """The ``resources`` folder of the package (also inside a PyInstaller build)."""
    frozen = getattr(sys, "_MEIPASS", None)
    if isinstance(frozen, str):
        return Path(frozen) / "protobench" / "resources"
    return Path(__file__).resolve().parent / "resources"


def read_resource(*parts: str) -> bytes:
    """Bytes of ``resources/<parts>``."""
    return resources_dir().joinpath(*parts).read_bytes()
