"""Compatibility imports for :mod:`protobench_ui.presentation.run_history`."""

import sys
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from protobench_ui.presentation.run_history import RunHistory as RunHistory
else:
    from protobench_ui.presentation import run_history as _implementation

    sys.modules[__name__] = _implementation
