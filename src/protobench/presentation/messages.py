"""Compatibility imports for :mod:`protobench_ui.presentation.messages`."""

import sys
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from protobench_ui.presentation.messages import (
        ask as ask,
        build_box as build_box,
        inform as inform,
        ROLES as ROLES,
    )
else:
    from protobench_ui.presentation import messages as _implementation

    sys.modules[__name__] = _implementation
