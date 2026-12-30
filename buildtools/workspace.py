"""Checkout paths shared by CI and the desktop builders."""

from __future__ import annotations

import os
from collections.abc import Mapping
from pathlib import Path

MEMBERS = (
    "packages/core",
    "packages/frames",
    "packages/transports",
    "packages/observation",
    "packages/storage",
    "packages/engine",
    "packages/ui",
)
UI_RESOURCES = Path("packages/ui/src/protobench_ui/resources")
MODULES = tuple(f"protobench_{Path(member).name}" for member in MEMBERS)


def source_roots(root: Path) -> tuple[Path, ...]:
    """Keep the application and its libraries on the same revision."""
    return (root / "src", *(root / member / "src" for member in MEMBERS))


def with_sources(root: Path, env: Mapping[str, str]) -> dict[str, str]:
    """Prepend checkout sources once, retaining other search paths."""
    paths = [str(p) for p in source_roots(root)]
    previous = env.get("PYTHONPATH", "").split(os.pathsep)
    other = [p for p in previous if p and p not in paths]
    return dict(env, PYTHONPATH=os.pathsep.join([*paths, *other]))
