"""Use the same system UI font for pytest and its standalone layout probes."""

from __future__ import annotations

import os
import sys


def configure_offscreen_font() -> None:
    if sys.platform == "win32" and os.environ.get("QT_QPA_PLATFORM") == "offscreen":
        from PySide6.QtGui import QFont

        # Qt can otherwise pick an installed CAD symbol font for "Sans Serif".
        QFont.insertSubstitution("Sans Serif", "Segoe UI")
