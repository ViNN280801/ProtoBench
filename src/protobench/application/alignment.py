"""Compatibility imports for :mod:`protobench_ui.application.alignment`."""

import sys
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from protobench_ui.application.alignment import (
        _point_for_time as _point_for_time,
        align as align,
        align_row_records as align_row_records,
        AlignedPoint as AlignedPoint,
        ALIGNMENT_METHOD_CHOICES as ALIGNMENT_METHOD_CHOICES,
        AlignmentConfig as AlignmentConfig,
        AlignmentConfigError as AlignmentConfigError,
        AlignmentMethod as AlignmentMethod,
        AlignmentResult as AlignmentResult,
        as_sample as as_sample,
        DropReason as DropReason,
        IncrementalAligner as IncrementalAligner,
        preflight_alignment as preflight_alignment,
        row_skew_from_row_record as row_skew_from_row_record,
        RowId as RowId,
        Sample as Sample,
        samples_from_rows as samples_from_rows,
        samples_from_seconds as samples_from_seconds,
        samples_from_series_store as samples_from_series_store,
    )
else:
    from protobench_ui.application import alignment as _implementation

    sys.modules[__name__] = _implementation
