"""Access to the bundled resources (locales, themes, actions, licences, icons)."""

from __future__ import annotations

import sys
from pathlib import Path

from protobench_ui.application.licences import resolve_licence_text


def resources_dir() -> Path:
    """Use the UI package's own assets or the desktop builder's shared data directory."""
    frozen = getattr(sys, "_MEIPASS", None)
    if isinstance(frozen, str):
        root = Path(frozen)
    else:
        folder = Path(__file__).resolve().parent
        if "__compiled__" not in globals():
            return folder / "resources"
        root = folder.parent
    local = root / "protobench_ui" / "resources"
    return local if local.is_dir() else root / "protobench" / "resources"


def read_resource(*parts: str) -> bytes:
    """Bytes of ``resources/<parts>``."""
    return resources_dir().joinpath(*parts).read_bytes()


def read_licence_resource(name: str) -> bytes:
    """Bytes of a licence text confined to ``resources/licences``."""
    path, _relative = resolve_licence_text(resources_dir() / "licences", name)
    return path.read_bytes()
