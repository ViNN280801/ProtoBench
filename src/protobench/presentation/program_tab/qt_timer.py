"""Compatibility imports for :mod:`protobench_ui.presentation.program_tab.qt_timer`."""

import sys
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from protobench_ui.presentation.program_tab.qt_timer import (
        MS_NS as MS_NS,
        QtTimer as QtTimer,
    )
else:
    from protobench_ui.presentation.program_tab import qt_timer as _implementation

    sys.modules[__name__] = _implementation
