"""Compatibility imports for :mod:`protobench_observation.capture`."""

from protobench_observation.capture import Writer, safe_csv_text as _safe, serialize

__all__ = ["Writer", "serialize", "_safe"]
