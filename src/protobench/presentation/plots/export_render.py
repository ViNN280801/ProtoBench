"""Compatibility imports for :mod:`protobench_ui.presentation.plots.export_render`."""

import sys
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from protobench_ui.presentation.plots.export_render import (
        available_memory as available_memory,
        capture_plot as capture_plot,
        ExportThread as ExportThread,
        ImageJob as ImageJob,
        JobFn as JobFn,
        render_plot_image as render_plot_image,
        sample_resources as sample_resources,
        save_snapshot as save_snapshot,
        stop_threads as stop_threads,
        WHITE_HEX as WHITE_HEX,
    )
else:
    from protobench_ui.presentation.plots import export_render as _implementation

    sys.modules[__name__] = _implementation
