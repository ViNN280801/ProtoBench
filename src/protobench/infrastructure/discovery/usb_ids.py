"""Vendor and product names from the OS copy of ``usb.ids`` (A83: the OS copy only).

Format: a vendor line ``vvvv  Name``, product lines ``\\tpppp  Name`` under it; lines from
the first ``C`` (classes) section on are not vendors. The file is parsed lazily, once.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from pathlib import Path

#: Where Linux distributions keep the file (Astra and Debian: hwdata, usbutils).
DEFAULT_PATHS = (
    "/usr/share/hwdata/usb.ids",
    "/usr/share/misc/usb.ids",
    "/usr/share/usb.ids",
    "/var/lib/usbutils/usb.ids",
)
MAX_SIZE = 4 * 1024 * 1024

_VENDOR = re.compile(r"^([0-9a-fA-F]{4})\s+(.+)$")
_PRODUCT = re.compile(r"^\t([0-9a-fA-F]{4})\s+(.+)$")


def parse_usb_ids(lines: Iterable[str]) -> dict[int, tuple[str, dict[int, str]]]:
    """Map vendor id to (vendor name, product id to product name)."""
    table: dict[int, tuple[str, dict[int, str]]] = {}
    current: dict[int, str] | None = None
    for line in lines:
        if not line or line.startswith("#"):
            continue
        if line.startswith("C ") or line.startswith("AT "):
            break
        vendor = _VENDOR.match(line)
        if vendor:
            current = {}
            table[int(vendor.group(1), 16)] = (vendor.group(2).strip()[:200], current)
            continue
        product = _PRODUCT.match(line)
        if product and current is not None:
            current[int(product.group(1), 16)] = product.group(2).strip()[:200]
    return table


class UsbIds:
    """Looks names up; empty strings when the file is absent or has no entry."""

    def __init__(self, paths: Iterable[str | Path] = DEFAULT_PATHS) -> None:
        self._paths = tuple(Path(p) for p in paths)
        self._table: dict[int, tuple[str, dict[int, str]]] | None = None
        self._source = ""

    @property
    def source(self) -> str:
        """The file used, or an empty string."""
        self._load()
        return self._source

    def vendor(self, vid: int) -> str:
        """The vendor name of ``vid``."""
        entry = self._load().get(vid)
        return entry[0] if entry else ""

    def product(self, vid: int, pid: int) -> str:
        """The product name of ``vid:pid``."""
        entry = self._load().get(vid)
        return entry[1].get(pid, "") if entry else ""

    def _load(self) -> dict[int, tuple[str, dict[int, str]]]:
        if self._table is not None:
            return self._table
        self._table = {}
        for path in self._paths:
            try:
                if path.stat().st_size > MAX_SIZE:
                    continue
                text = path.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            self._table = parse_usb_ids(text.splitlines())
            self._source = str(path)
            break
        return self._table
