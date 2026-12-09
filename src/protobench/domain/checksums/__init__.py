"""Checksums for the frame engine: every CRC of the RevEng catalogue by name, custom CRCs of
width 1..64, sums, and input transforms. Stdlib only.

Use:

- :func:`algorithm` (name) or :func:`crc_algorithm` (custom :class:`CrcParams` from
  :func:`make_crc_params`) gives a :class:`Checksum`; ``compute(data)`` is total.
- Factories never raise on outside data: they return the value or :class:`Rejected` with
  issues (message keys).
"""

from __future__ import annotations

from protobench.domain.checksums.base import Checksum, Rejected
from protobench.domain.checksums.crc import (
    MAX_CUSTOM_WIDTH,
    CrcParams,
    crc_algorithm,
    make_crc_params,
)
from protobench.domain.checksums.registry import (
    CATALOGUE,
    CatalogueEntry,
    algorithm,
    catalogue_entry,
    names,
)
from protobench.domain.checksums.transforms import reverse_words

__all__ = [
    "CATALOGUE",
    "MAX_CUSTOM_WIDTH",
    "CatalogueEntry",
    "Checksum",
    "CrcParams",
    "Rejected",
    "algorithm",
    "catalogue_entry",
    "crc_algorithm",
    "make_crc_params",
    "names",
    "reverse_words",
]
