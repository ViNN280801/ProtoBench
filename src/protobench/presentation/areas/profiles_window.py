"""Compatibility imports for :mod:`protobench_ui.presentation.areas.profiles_window`."""

import sys
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from protobench_ui.presentation.areas.profiles_window import (
        ACTIONS as ACTIONS,
        DETAILS as DETAILS,
        ProfileEdit as ProfileEdit,
        ProfilesWindow as ProfilesWindow,
    )
else:
    from protobench_ui.presentation.areas import profiles_window as _implementation

    sys.modules[__name__] = _implementation
