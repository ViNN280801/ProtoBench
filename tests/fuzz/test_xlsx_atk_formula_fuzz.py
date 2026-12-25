"""Pure-Python fuzz for NUL/BOM formula guard and guarded CSV headers (no Qt imports)."""

from __future__ import annotations

import csv
import math
from pathlib import Path
import xml.etree.ElementTree as ET
import zipfile

from hypothesis import example, given, strategies as st

from protobench.application.export_common import CellValue, ExportOptions
from protobench.application.export_layouts import (
    PlotSeriesSource,
    guard_formula_text,
    write_csv_rows,
)
from protobench.application.export_xlsx import export_plot_data
from protobench.domain.program.journal import format_csv_number
from protobench.infrastructure.xlsx_writer import (
    SheetSpec,
    guard_xlsx_text,
    sanitize_xml_text,
    write_xlsx,
)

_NS = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"

_KNOWN_PREFIXES = (
    "",
    "\x00",
    "\x00\x00",
    "\x00\ufeff",
    "\ufeff\x00",
    "\x00\t",
    "\x00 ",
    "\x00\r",
    "\x00\n",
    "\ufeff",
    " ",
    "\t",
    "'",
    '"',
)
_KNOWN_TRIGGERS = (
    "",
    "=7*6",
    "=40+2",
    "=cmd",
    "+7*6",
    "-7*6",
    "@SUM(1;2)",
    "\t=1",
    "\r=1",
)
_TAIL_ALPHABET = st.sampled_from(
    ["a", "1", " ", "\x00", "\ufeff", "=", "+", "-", "@", "\t", "\r", "'", '"', "<", "&", ";", ","]
)
_FIXED_STRINGS = st.sampled_from(
    [
        "\x00=7*6",
        "\x00\x00=40+2",
        "\x00\ufeff=cmd",
        "\ufeff\x00=cmd",
        "\x00\t=",
        "\x00 =",
        "\x00@",
        "\x00+",
        "\x00-",
        "\x00\x01\x1f",
        "plain",
        "",
        "ok",
    ]
)


@st.composite
def hostile_text(draw: st.DrawFn) -> str:
    kind = draw(st.integers(min_value=0, max_value=3))
    if kind == 0:
        return draw(_FIXED_STRINGS)
    if kind == 1:
        prefix = draw(st.sampled_from(_KNOWN_PREFIXES)) + draw(st.text(_TAIL_ALPHABET, max_size=3))
        return prefix + draw(st.sampled_from(_KNOWN_TRIGGERS))
    if kind == 2:
        prefix = draw(st.sampled_from(_KNOWN_PREFIXES))
        trigger = draw(st.sampled_from(_KNOWN_TRIGGERS))
        tail = draw(st.text(_TAIL_ALPHABET, max_size=12))
        return prefix + trigger + tail
    return draw(st.text(_TAIL_ALPHABET, min_size=0, max_size=24))


finite_numbers = st.one_of(
    st.integers(min_value=-(10**9), max_value=10**9),
    st.floats(min_value=-1e150, max_value=1e150, allow_nan=False, allow_infinity=False),
)
cell_strategy: st.SearchStrategy[CellValue] = st.one_of(finite_numbers, hostile_text(), st.none())


def _no_formula_start(text: str) -> bool:
    return not text.startswith(("=", "+", "-", "@", "\t", "\r", "\n")) and not text.lstrip(
        "\x00\ufeff"
    ).startswith(("=", "+", "-", "@", "\t", "\r", "\n"))


def _fit_row(row: list[CellValue], width: int) -> tuple[CellValue, ...]:
    return tuple((row + [None] * width)[:width])


def _fit_headers(row: list[str], width: int) -> tuple[str, ...]:
    return tuple((row + ["h"] * width)[:width])


@given(text=hostile_text())
@example(text="\x00=7*6")
@example(text="\x00\ufeff=cmd")
@example(text="\x00\t=")
@example(text="=7*6")
@example(text="plain")
def test_fuzz_guard_idempotence_and_invariants(text: str) -> None:
    out = guard_formula_text(text)
    assert guard_formula_text(out) == out
    assert not out.startswith("\ufeff")
    assert _no_formula_start(out)
    if "\x00" not in text:
        assert guard_xlsx_text(text) == out


@given(
    delimiter=st.sampled_from([",", ";", "\t"]),
    bom=st.booleans(),
    width=st.integers(min_value=1, max_value=5),
    raw_headers=st.lists(hostile_text(), min_size=1, max_size=5),
    raw_rows=st.lists(st.lists(cell_strategy, min_size=1, max_size=5), min_size=1, max_size=6),
)
@example(
    delimiter=",",
    bom=False,
    width=2,
    raw_headers=["=7*6", "\x00=7*6"],
    raw_rows=[["\x00=7*6", 1.5]],
)
@example(
    delimiter=";",
    bom=True,
    width=3,
    raw_headers=["\x00\ufeff=cmd", "h2", "h3"],
    raw_rows=[["\x00\x00=40+2", -2.5, None]],
)
def test_fuzz_csv_header_and_cell_guard_roundtrip(
    tmp_path: Path,
    delimiter: str,
    bom: bool,
    width: int,
    raw_headers: list[str],
    raw_rows: list[list[CellValue]],
) -> None:
    header = _fit_headers(raw_headers, width)
    rows = [_fit_row(r, width) for r in raw_rows]
    target = tmp_path / "fuzz_hdr.csv"
    write_csv_rows(target, header, rows, delimiter=delimiter, bom=bom)
    enc = "utf-8-sig" if bom else "utf-8"
    with open(target, "r", encoding=enc, newline="") as fh:
        parsed = list(csv.reader(fh, delimiter=delimiter))
    assert len(parsed) == len(rows) + 1
    assert parsed[0] == [guard_formula_text(h) for h in header]
    for h_cell in parsed[0]:
        assert _no_formula_start(h_cell)
    for src_row, got_row in zip(rows, parsed[1:], strict=True):
        assert len(got_row) == width
        for src, got in zip(src_row, got_row, strict=True):
            assert got == (
                guard_formula_text(src) if isinstance(src, str) else format_csv_number(src)
            )
            if isinstance(src, str):
                assert _no_formula_start(got)
            elif got != "":
                assert math.isfinite(float(got))


@given(
    layout=st.sampled_from(["rows", "long", "aligned"]),
    delimiter=st.sampled_from([",", ";", "\t"]),
    sids=st.lists(hostile_text(), min_size=1, max_size=4),
    unit=st.one_of(hostile_text(), st.just("AU")),
)
@example(layout="rows", delimiter=",", sids=["=7*6", "clean"], unit="AU")
@example(layout="aligned", delimiter=";", sids=["\x00=7*6", "\x00\ufeff=cmd"], unit="\x00=40+2")
@example(layout="long", delimiter="\t", sids=["\x00\t="], unit="\x00=40+2")
def test_fuzz_plot_export_csv_headers_and_long_text_guarded(
    tmp_path: Path, layout: str, delimiter: str, sids: list[str], unit: str
) -> None:
    unique_ids = list(dict.fromkeys(sids))
    series = {sid: ((0.0, 1.25), (1.0, 2.5)) for sid in unique_ids}
    source = PlotSeriesSource(series=series, units={sid: unit for sid in unique_ids})
    target = tmp_path / f"plot_{layout}.csv"
    export_plot_data(
        target, source, format="csv", options=ExportOptions(layout=layout, delimiter=delimiter)
    )
    with open(target, "r", encoding="utf-8", newline="") as fh:
        parsed = list(csv.reader(fh, delimiter=delimiter))
    for h_cell in parsed[0]:
        assert guard_formula_text(h_cell) == h_cell
        assert _no_formula_start(h_cell)
    if layout == "long":
        for row in parsed[1:]:
            for idx in (1, 3, 4):
                assert _no_formula_start(row[idx])


@given(
    width=st.integers(min_value=1, max_value=4),
    raw_headers=st.lists(hostile_text(), min_size=1, max_size=4),
    raw_rows=st.lists(st.lists(cell_strategy, min_size=1, max_size=4), min_size=1, max_size=5),
)
@example(width=2, raw_headers=["\x00=7*6", "num"], raw_rows=[["\x00=7*6", 2.5]])
@example(width=1, raw_headers=["=7*6"], raw_rows=[["\x00\ufeff=cmd"]])
def test_fuzz_xlsx_zero_f_inline_strings_and_exact_numbers(
    tmp_path: Path, width: int, raw_headers: list[str], raw_rows: list[list[CellValue]]
) -> None:
    header = _fit_headers(raw_headers, width)
    rows = [_fit_row(r, width) for r in raw_rows]
    path = tmp_path / "fuzz.xlsx"
    write_xlsx(path, [SheetSpec("rows", rows, header=header)])
    with zipfile.ZipFile(path) as zf:
        raw = zf.read("xl/worksheets/sheet1.xml")
    assert b"<f" not in raw
    root = ET.fromstring(raw)
    xml_rows = list(root.iter(f"{_NS}row"))
    assert len(xml_rows) == len(rows) + 1

    def check_row(
        cells: list[ET.Element], expected: tuple[CellValue, ...], is_header: bool
    ) -> None:
        assert len(cells) == width
        for c_el, val in zip(cells, expected, strict=True):
            assert c_el.find(f"{_NS}f") is None
            if is_header or isinstance(val, str):
                assert c_el.attrib.get("t") == "inlineStr"
                t_el = c_el.find(f"{_NS}is/{_NS}t")
                found = t_el.text if t_el is not None and t_el.text is not None else ""
                src = str(val)
                assert found == sanitize_xml_text(guard_xlsx_text(src))[0]
                if is_header and src.startswith("="):
                    assert found.startswith("'") and not found.startswith("=")
            elif val is None:
                assert c_el.find(f"{_NS}v") is None
            else:
                v_el = c_el.find(f"{_NS}v")
                assert v_el is not None and v_el.text is not None
                num = float(v_el.text)
                assert math.isfinite(num) and num == float(val)

    check_row(list(xml_rows[0]), header, True)
    for xml_row, src_row in zip(xml_rows[1:], rows, strict=True):
        check_row(list(xml_row), src_row, False)
