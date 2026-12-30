"""Compatibility imports for :mod:`protobench_ui.presentation.settings_window`."""

import sys
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from protobench_ui.presentation.settings_window import (
        choose_open_path as choose_open_path,
        choose_save_path as choose_save_path,
        PathLabel as PathLabel,
        ProfileActions as ProfileActions,
        setting_label as setting_label,
        SettingsWindow as SettingsWindow,
    )
else:
    from protobench_ui.presentation import settings_window as _implementation

    sys.modules[__name__] = _implementation
