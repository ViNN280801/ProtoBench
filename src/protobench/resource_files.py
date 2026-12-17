"""Access to the bundled resources (locales, themes, actions, licences, icons)."""

from __future__ import annotations

import sys
from pathlib import Path

from protobench.application.licences import resolve_licence_text


def resources_dir() -> Path:
    """The ``resources`` folder of the package (also inside a PyInstaller build)."""
    frozen = getattr(sys, "_MEIPASS", None)
    if isinstance(frozen, str):
        return Path(frozen) / "protobench" / "resources"
    return Path(__file__).resolve().parent / "resources"


def read_resource(*parts: str) -> bytes:
    """Bytes of ``resources/<parts>``."""
    return resources_dir().joinpath(*parts).read_bytes()


def read_licence_resource(name: str) -> bytes:
    """Bytes of a licence text confined to ``resources/licences``."""
    path, _relative = resolve_licence_text(resources_dir() / "licences", name)
    return path.read_bytes()
