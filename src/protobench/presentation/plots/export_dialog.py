"""Compatibility imports for :mod:`protobench_ui.presentation.plots.export_dialog`."""

import sys
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from protobench_ui.presentation.plots.export_dialog import ExportDialog as ExportDialog
else:
    from protobench_ui.presentation.plots import export_dialog as _implementation

    sys.modules[__name__] = _implementation
