"""Checksums by name: the CRC catalogue and the sums."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType

from protobench.domain.checksums.base import Checksum, Rejected
from protobench.domain.checksums.catalogue import ROWS
from protobench.domain.checksums.crc import CrcParams, crc_algorithm
from protobench.domain.checksums.sums import SUMS
from protobench.domain.validation import issue


@dataclass(frozen=True, slots=True)
class CatalogueEntry:
    """One CRC of the catalogue with its published check value (the CRC of ASCII
    ``123456789``) and residue."""

    name: str
    params: CrcParams
    check: int
    residue: int


def _entries() -> Mapping[str, CatalogueEntry]:
    out: dict[str, CatalogueEntry] = {}
    for name, width, poly, init, refin, refout, xorout, check, residue in ROWS:
        out[name] = CatalogueEntry(
            name, CrcParams(width, poly, init, refin, refout, xorout), check, residue
        )
    return MappingProxyType(out)


CATALOGUE: Mapping[str, CatalogueEntry] = _entries()
"""Every CRC of the catalogue by its catalogue name, in catalogue order."""

_BY_NAME: Mapping[str, Checksum] = MappingProxyType(
    {
        **{e.name: crc_algorithm(e.params, e.name) for e in CATALOGUE.values()},
        **{s.name: s for s in SUMS},
    }
)


def _unknown(name: str) -> Rejected:
    """The refusal of a name that is neither a catalogue CRC nor a sum."""
    if not name:
        return Rejected.of(issue("checksum.error.empty", "algorithm"))
    return Rejected.of(issue("checksum.error.unknown", "algorithm", name=name))


def names() -> tuple[str, ...]:
    """Every checksum name: the sums first, then the catalogue CRCs in catalogue order."""
    return (*(s.name for s in SUMS), *CATALOGUE)


def catalogue_entry(name: str) -> CatalogueEntry | Rejected:
    """The catalogue CRC called ``name`` (exact catalogue spelling)."""
    entry = CATALOGUE.get(name)
    if entry is None:
        return _unknown(name)
    return entry


def algorithm(name: str) -> Checksum | Rejected:
    """The checksum called ``name``: a catalogue CRC or a sum (exact spelling)."""
    found = _BY_NAME.get(name)
    if found is None:
        return _unknown(name)
    return found
