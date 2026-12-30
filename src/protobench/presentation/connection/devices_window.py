"""Compatibility imports for :mod:`protobench_ui.presentation.connection.devices_window`."""

import sys
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from protobench_ui.presentation.connection.devices_window import DevicesWindow as DevicesWindow
else:
    from protobench_ui.presentation.connection import devices_window as _implementation

    sys.modules[__name__] = _implementation
