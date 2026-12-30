"""Capture the actual standalone entry before Nuitka packs and removes it."""

from __future__ import annotations

import hashlib
import os
from pathlib import Path

from nuitka.plugins.PluginBase import NuitkaPluginBase  # type: ignore[import-untyped]


class EntryDigestPlugin(NuitkaPluginBase):  # type: ignore[misc]
    """Only loaded by the Windows compiler subprocess."""

    plugin_name = "protobench-entry-digest"

    def onStandaloneBinary(self, filename: str) -> None:
        binary = Path(filename)
        if binary.name != "protobench_entry.dll" or binary.is_symlink():
            raise RuntimeError("unexpected Nuitka standalone entry")
        evidence = Path(os.environ["PROTOBENCH_ENTRY_DIGEST"])
        with binary.open("rb") as source, evidence.open("xb") as report:
            report.write(hashlib.file_digest(source, "sha256").hexdigest().encode("ascii"))
