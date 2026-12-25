"""BOM-safe formula guard parity for journal CSV and capture CSV (AD 6.7, A65)."""

from __future__ import annotations

import csv
import io

import pytest

from protobench.application.exchange import Record
from protobench.application.export_layouts import guard_formula_text
from protobench.domain.devices import ChannelKind
from protobench.domain.program.journal import render_csv_row, safe_csv_text
from protobench.infrastructure.capture import _safe, serialize

BOM = "\ufeff"
CASES = [
    f"{BOM}=7*6",
    f"{BOM}{BOM}=cmd",
    f"{BOM} =7*6",
    f"{BOM}\t=7*6",
    f"{BOM}\r=7*6",
    f"{BOM}\n=7*6",
    f"{BOM}@SUM(A1:A2)",
    f"{BOM}+2+3",
    f"{BOM}-2+3",
    f"{BOM}\t=HYPERLINK(http://127.0.0.1)",
    f"{BOM}plain label",
    BOM,
    f"{BOM} {BOM}=x",
    "\x00=7*6",
    "\x00\x00=cmd",
    "\x00\ufeff=cmd",
    "\ufeff\x00=cmd",
    "\x00\t=7*6",
    "\x00 =7*6",
    "\x00plain",
    "a\x00=not-leading",
]


def test_journal_and_capture_guards_match_bom_safe_reference() -> None:
    for text in CASES + ["normal", "  =1", "\t=x", "", "'=1"]:
        expected = guard_formula_text(text)
        assert safe_csv_text(text) == expected
        assert _safe(text) == expected


def test_bom_prefixed_risky_text_never_exports_raw_formula_cell() -> None:
    cells = [safe_csv_text(c) for c in CASES]
    assert all(not c.startswith(BOM) for c in cells)
    row = render_csv_row(cells, ",")
    parsed = next(csv.reader(io.StringIO(row, newline="")))
    for original, cell in zip(CASES, parsed, strict=True):
        assert cell == guard_formula_text(original)
        assert cell.startswith("'") == guard_formula_text(original).startswith("'"), (
            original,
            cell,
        )
        if not cell.startswith("'"):
            assert not cell.lstrip().startswith(("=", "+", "-", "@")), (original, cell)


@pytest.mark.parametrize("session", [f"{BOM}=7*6", f"{BOM}\t@cmd"])
def test_capture_serialize_csv_guards_bom_session_field(session: str) -> None:
    r = Record(
        session,
        1,
        100,
        1720000123456789000,
        ChannelKind.TCP_CLIENT,
        "rx",
        b"123",
        "127.0.0.1:5000",
        "127.0.0.1:6000",
    )
    out = serialize(r, "csv").decode("utf-8")
    row = next(csv.reader(io.StringIO(out, newline="")))
    assert row[0] == _safe(session)
    assert row[0].startswith("'")
