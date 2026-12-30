"""Compatibility imports for :mod:`protobench_ui.presentation.theme_qt`."""

import sys
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from protobench_ui.presentation.theme_qt import (
        build_palette as build_palette,
        build_stylesheet as build_stylesheet,
        os_prefers_dark as os_prefers_dark,
        ThemeManager as ThemeManager,
    )
else:
    from protobench_ui.presentation import theme_qt as _implementation

    sys.modules[__name__] = _implementation
