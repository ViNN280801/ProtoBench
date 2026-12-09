"""The version, read from the package metadata (it lives only in ``pyproject.toml``)."""

from __future__ import annotations

from importlib import metadata

DISTRIBUTION = "protobench"


def version() -> str:
    """``MAJOR.MINOR.PATCH.TWEAK`` of the installed package (``0.0.0.0`` when unknown)."""
    try:
        return metadata.version(DISTRIBUTION)
    except metadata.PackageNotFoundError:
        return "0.0.0.0"
