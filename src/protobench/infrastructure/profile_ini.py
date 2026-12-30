"""Compatibility imports for :mod:`protobench_ui.infrastructure.profile_ini`."""

import sys
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from protobench_ui.infrastructure.profile_ini import (
        _closing_quote as _closing_quote,
        atomic_write as atomic_write,
        check_qt_folder as check_qt_folder,
        check_settings_file as check_settings_file,
        FileSnapshot as FileSnapshot,
        FORMAT_NAME as FORMAT_NAME,
        IniProfileFile as IniProfileFile,
        KEEP_REJECTED as KEEP_REJECTED,
        MAX_BYTES as MAX_BYTES,
        parse_ini as parse_ini,
        ParsedIni as ParsedIni,
        prune_rejected as prune_rejected,
        QtValue as QtValue,
        read_limited as read_limited,
        read_snapshot as read_snapshot,
        render_ini as render_ini,
        StartupCheck as StartupCheck,
    )
else:
    from protobench_ui.infrastructure import profile_ini as _implementation

    sys.modules[__name__] = _implementation
