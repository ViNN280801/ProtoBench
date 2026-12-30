"""Compatibility imports for :mod:`protobench_ui.application.export_xlsx`."""

import sys
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from protobench_ui.application.export_xlsx import (
        export_plot_data as export_plot_data,
        export_run_bundle as export_run_bundle,
        export_run_data as export_run_data,
        MappingMeta as MappingMeta,
        META_FIXED_KEYS as META_FIXED_KEYS,
        XLSX_META_VERSION as XLSX_META_VERSION,
    )
else:
    from protobench_ui.application import export_xlsx as _implementation

    sys.modules[__name__] = _implementation
