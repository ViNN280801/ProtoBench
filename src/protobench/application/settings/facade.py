"""Compatibility imports for :mod:`protobench_ui.application.settings.facade`."""

import sys
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from protobench_ui.application.settings.facade import (
        CURRENT_FORMAT as CURRENT_FORMAT,
        FORMAT_KEY as FORMAT_KEY,
        Listener as Listener,
        Migration as Migration,
        MigrationReport as MigrationReport,
        Settings as Settings,
        SettingValueError as SettingValueError,
    )
else:
    from protobench_ui.application.settings import facade as _implementation

    sys.modules[__name__] = _implementation
