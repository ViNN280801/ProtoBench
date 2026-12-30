"""Compatibility imports for :mod:`protobench_ui.infrastructure.connection_files`."""

import sys
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from protobench_ui.infrastructure.connection_files import (
        ConnectionFiles as ConnectionFiles,
        directory_writer as directory_writer,
        MAX_COPIES as MAX_COPIES,
        qt_directory_writer as qt_directory_writer,
    )
else:
    from protobench_ui.infrastructure import connection_files as _implementation

    sys.modules[__name__] = _implementation
