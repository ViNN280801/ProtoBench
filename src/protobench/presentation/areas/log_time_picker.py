"""Compatibility imports for :mod:`protobench_ui.presentation.areas.log_time_picker`."""

import sys
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from protobench_ui.presentation.areas.log_time_picker import (
        LogClock as LogClock,
        LogTimePicker as LogTimePicker,
    )
else:
    from protobench_ui.presentation.areas import log_time_picker as _implementation

    sys.modules[__name__] = _implementation
