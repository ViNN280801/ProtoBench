"""Pure-Python fuzz for W34 XLSX/CSV export and ES 6.4 typed layouts (no Qt imports)."""

from __future__ import annotations

import csv
from contextlib import closing
import math
import ast
import os
import sys
from pathlib import Path
from typing import Any
import zipfile

from hypothesis import example, given, strategies as st
import openpyxl  # type: ignore[import-untyped]

from protobench.application.export_common import CellValue
from protobench.application.alignment import Sample
from protobench.application.export_layouts import (
    LONG_HEADER,
    PlotSeriesSource,
    build_aligned_table,
    guard_formula_text,
    iter_journal_rows_cells,
    iter_plot_long_cells,
    iter_plot_rows_cells,
    ordered_series_ids,
    rows_layout_header,
    samples_from_journal_rows,
    stream_aligned_rows,
    write_csv_rows,
)
from protobench.domain.program.journal import RowRecord, rows_csv_header
from protobench.infrastructure.xlsx_writer import (
    SheetSpec,
    sanitize_xml_text,
    write_xlsx,
)

FIXED_HOSTILE_TEXTS = (
    "=1+1",
    "+1+1",
    "-1+1",
    "@A1",
    "\t=1",
    "\r=1",
    "\r\n=1",
    " =1",
    "\n=1",
    "\ufeff=7*6",
    "\ufeff\ufeff=cmd",
    '<tag a="b">&amp;</tag>',
    "  leading and trailing  ",
    'comma, and "quote" and ; and \t tab',
    "",
    "\ufeff",
    "\x00\x01\x1f\ufffe\uffff",
    "\x00=7*6",
    "\x00\ufeff=cmd",
    "\x00\t=1",
    "\x00\x00@x",
    '=HYPERLINK("http://example.invalid")',
)


@st.composite
def hostile_text_strategy(draw: st.DrawFn) -> str:
    choice = draw(st.integers(min_value=0, max_value=3))
    if choice == 0:
        return draw(st.sampled_from(FIXED_HOSTILE_TEXTS))
    alphabet = st.characters(min_codepoint=0, max_codepoint=0x2FFF) | st.sampled_from(
        ["\ufeff", "=", "+", "-", "@", "<", ">", "&", '"', "\r", "\n", "\t"]
    )
    size = draw(st.integers(min_value=0, max_value=45))
    text = draw(st.text(alphabet=alphabet, min_size=size, max_size=size))
    if choice == 3 and draw(st.booleans()):
        prefix = draw(st.sampled_from(["=", "+", "-", "@", " ", "\t", "\r", "\ufeff"]))
        text = prefix + text
    return text


finite_floats = st.floats(allow_nan=False, allow_infinity=False, allow_subnormal=True)
non_finite_floats = st.sampled_from([float("nan"), float("inf"), float("-inf")])

numeric_strategy = st.one_of(
    st.integers(min_value=-(10**12), max_value=10**12),
    finite_floats.filter(lambda f: abs(f) <= 1e300),
    non_finite_floats,
)
cell_strategy = st.one_of(numeric_strategy, hostile_text_strategy(), st.none())


def _num_or_none(v: CellValue) -> float | None:
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return None
    f = float(v)
    return f if math.isfinite(f) else None


def independent_expected_string(text: str) -> tuple[str, int]:
    """Independent oracle mirror of the documented BOM + formula + XML rules."""
    s = text
    while s.startswith("\ufeff"):
        s = s[1:]
    risky = False
    if s.startswith(("\t", "\r", "\n")):
        risky = True
    stripped = s.lstrip()
    if stripped.startswith(("=", "+", "-", "@")):
        risky = True
    guarded = ("'" + s) if risky else s
    return sanitize_xml_text(guarded)


def independent_guard_only(text: str) -> str:
    def is_risky(v: str) -> bool:
        return v.startswith(("\t", "\r", "\n")) or v.lstrip().startswith(("=", "+", "-", "@"))

    s = text
    while s.startswith("\ufeff"):
        s = s[1:]
    if is_risky(s):
        return "'" + s
    b = s
    while b.startswith(("\x00", "\ufeff")):
        b = b[1:]
    if b != s and is_risky(b):
        return "'" + b
    return s


def expected_cell(value: CellValue, *, xml_mode: bool) -> tuple[str, object]:
    """Return ('num'|'str'|'empty', expected_value)."""
    if value is None:
        return ("empty", None)
    if isinstance(value, str):
        if xml_mode:
            clean, _ = independent_expected_string(value)
            return ("str", clean)
        return ("str", independent_guard_only(value))
    f = float(value)
    if not math.isfinite(f):
        return ("empty", None)
    return ("num", value)


def _meta_lookup(rows: list[tuple[Any, ...]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for row in rows:
        if row and isinstance(row[0], str):
            out[row[0]] = row[1]
    return out


@given(
    layout=st.sampled_from(["rows", "long", "aligned"]),
    grid=st.lists(
        st.lists(cell_strategy, min_size=1, max_size=5),
        min_size=1,
        max_size=4,
    ),
)
@example(layout="rows", grid=[[1, -0.5, "=1+1", None], [1.0, -0.0, "\ufeff=7*6", float("nan")]])
@example(layout="long", grid=[["\x00\r=1  ", " <>&\"' ", "\ufeff"], [None, -1.5, " hi "]])
def test_fuzz_xlsx_roundtrip_formula_and_meta_sanitized_count(
    tmp_path: Path, layout: str, grid: list[list[CellValue]]
) -> None:
    width = len(grid[0])
    rows = [tuple((r + [None] * width)[:width]) for r in grid]

    path = tmp_path / "fuzz_workbook.xlsx"
    write_xlsx(
        path,
        [
            SheetSpec(layout, rows),
            SheetSpec("meta", [("source", "fuzz"), ("layout", layout)], header=("key", "value")),
        ],
    )
    expected_san = 0
    for row in rows:
        for c in row:
            if isinstance(c, str):
                expected_san += independent_expected_string(c)[1]

    # Each example replaces the same file. Release the Windows file handle before the next.
    with closing(openpyxl.load_workbook(path, read_only=True, data_only=True)) as wb:
        assert wb.sheetnames == [layout, "meta"]
        assert layout.isascii() and len(layout) <= 31
        got_rows = list(wb[layout].iter_rows())
        meta_rows = list(wb["meta"].iter_rows(values_only=True))
    assert len(got_rows) == len(rows)
    for src_row, got_row in zip(rows, got_rows, strict=True):
        assert len(got_row) == width
        for src, cell in zip(src_row, got_row, strict=True):
            kind, exp = expected_cell(src, xml_mode=True)
            if kind == "empty":
                assert cell.value is None and cell.data_type == "n"
            elif kind == "str":
                assert cell.data_type == "s"
                assert isinstance(cell.value, str) and cell.value == exp
            else:
                assert cell.data_type == "n"
                assert isinstance(cell.value, (int, float)) and not isinstance(cell.value, bool)
                assert cell.value == exp

    assert _meta_lookup(meta_rows)["sanitized_chars"] == expected_san
    with zipfile.ZipFile(path) as zf:
        for name in zf.namelist():
            if name.startswith("xl/worksheets/"):
                assert b"<f" not in zf.read(name)


@given(
    delimiter=st.sampled_from([",", ";", "\t"]),
    bom=st.booleans(),
    rows=st.lists(st.lists(cell_strategy, min_size=1, max_size=5), min_size=1, max_size=40),
)
@example(
    delimiter=",",
    bom=True,
    rows=[["=1+1", -1.5, None], ["a\nb,c", 3.141592653589793, "\ufeff=7*6"]],
)
def test_fuzz_csv_typed_roundtrip_dialects_and_guard(
    tmp_path: Path, delimiter: str, bom: bool, rows: list[list[CellValue]]
) -> None:
    width = len(rows[0])
    norm_rows = [(r + [None] * width)[:width] for r in rows]
    header = tuple(f"col_{i}" for i in range(width))
    target = tmp_path / "fuzz_table.csv"
    summary = write_csv_rows(target, header, norm_rows, delimiter=delimiter, bom=bom)
    assert summary.rows_written == len(norm_rows)

    raw = target.read_bytes()
    if bom:
        assert raw.startswith(b"\xef\xbb\xbf")
    else:
        assert not raw.startswith(b"\xef\xbb\xbf")
    enc = "utf-8-sig" if bom else "utf-8"
    with open(target, "r", encoding=enc, newline="") as fh:
        parsed = list(csv.reader(fh, delimiter=delimiter))
    assert len(parsed) == len(norm_rows) + 1
    assert tuple(parsed[0]) == header
    for src_row, got in zip(norm_rows, parsed[1:], strict=True):
        assert len(got) == width
        for src, cell_s in zip(src_row, got, strict=True):
            kind, exp = expected_cell(src, xml_mode=False)
            if kind == "empty":
                assert cell_s == ""
            elif kind == "str":
                assert isinstance(exp, str) and isinstance(src, str)
                assert guard_formula_text(src) == exp
                assert cell_s == exp and not cell_s.startswith("=")
            else:
                assert not cell_s.startswith("'")
                f = float(cell_s)
                assert f == exp and math.isfinite(f)


@given(
    row_count=st.integers(min_value=0, max_value=40),
    include_times=st.booleans(),
    seed_vals=st.lists(
        st.one_of(numeric_strategy, st.none()),
        min_size=1,
        max_size=3,
    ),
)
def test_fuzz_rows_layout_schema_and_missing_cells(
    tmp_path: Path,
    row_count: int,
    include_times: bool,
    seed_vals: list[CellValue],
) -> None:
    ids = ["A", "B", "C"][: len(seed_vals)]
    rows: list[RowRecord] = []
    for i in range(row_count):
        values: dict[str, float | None] = {}
        vt: dict[str, int | None] = {}
        for sid, v in zip(ids, seed_vals, strict=True):
            values[sid] = _num_or_none(v)
            vt[sid] = None if i % 3 == 1 else 10_000_000_000 + i * 1_000_000
        rows.append(
            RowRecord(i + 1, i * 10_000_000, 10_000_000_000 + i * 10_000_000, "step1", values, vt)
        )

    header = rows_layout_header(ids, include_times)
    assert header == tuple(rows_csv_header(ids, include_times))
    out = list(iter_journal_rows_cells(rows, ids, 10_000_000_000, include_times))
    assert len(out) == row_count
    for i, row in enumerate(out):
        assert len(row) == len(header)
        assert row[0] == i + 1
        for j, sid in enumerate(ids):
            idx = 2 + j * (2 if include_times else 1)
            assert row[idx] == rows[i].values.get(sid)
        for c in row[1:]:
            if isinstance(c, float):
                assert math.isfinite(c)


@given(
    row_count=st.integers(min_value=1, max_value=40),
    method=st.sampled_from(["auto", "rows", "linear", "hold", "nearest"]),
    max_gap_ms=st.one_of(st.none(), st.floats(min_value=0.0, max_value=5000.0, allow_nan=False)),
    base_choice=st.sampled_from(["A", "B", "C"]),
)
@example(row_count=4, method="rows", max_gap_ms=None, base_choice="B")
def test_fuzz_aligned_layout_dropped_and_no_extrapolation(
    row_count: int,
    method: str,
    max_gap_ms: float | None,
    base_choice: str,
) -> None:
    ids = ["A", "B", "C"]
    rows: list[RowRecord] = []
    for i in range(row_count):
        values: dict[str, float | None] = {}
        vt: dict[str, int | None] = {}
        for j, sid in enumerate(ids):
            drop = ((i + j * 2) % 5 == 0) or ((i * 7 + j) % 11 == 0)
            values[sid] = None if drop else float(i * 10 + j)
            vt[sid] = (i * 200 + j * 50) * 1_000_000 if not drop else None
        rows.append(
            RowRecord(i + 1, i * 200_000_000, 10_000_000_000 + i * 200_000_000, "s1", values, vt)
        )

    series_ids = ordered_series_ids(None, rows)
    assert series_ids == ids
    samples = {sid: samples_from_journal_rows(rows, sid, 10_000_000_000) for sid in ids}
    table = build_aligned_table(
        samples,
        ids,
        base_choice,
        method=method,
        max_gap_ms=max_gap_ms,
        same_record_step=(method == "rows"),
    )
    order = table.series_order
    assert order[0] == base_choice and set(order) == set(ids)
    assert table.header == ("t_s", *order, "row_skew_ms")
    all_rows = list(table.iter_rows())
    assert len(all_rows) == table.base_count
    assert table.columns and all(len(col) == table.base_count for col in table.columns)
    assert table.dropped_total == sum(table.dropped_by_series.values())

    for idx, sid in enumerate(order[1:], start=2):
        col = list(table.columns[idx])
        assert col.count(None) == table.dropped_by_series[sid]
        other_vals = [v for v in col if v is not None]
        assert all(isinstance(v, float) and math.isfinite(v) for v in other_vals)
        src_samples = samples[sid]
        if src_samples and (
            method in ("linear", "hold", "nearest")
            or (method == "auto" and table.method_resolved != "rows")
        ):
            min_t_s = min(s.t for s in src_samples) / 1000.0
            max_t_s = max(s.t for s in src_samples) / 1000.0
            t_col = list(table.columns[0])
            for r_idx, v in enumerate(col):
                if v is not None:
                    t_s = t_col[r_idx]
                    assert isinstance(t_s, float)
                    assert min_t_s - 1e-6 <= t_s <= max_t_s + 1e-6, (sid, t_s, min_t_s, max_t_s)


def test_fuzz_files_import_no_qt_or_tcp_modules() -> None:
    src = Path(__file__).read_text(encoding="utf-8")
    tree = ast.parse(src)
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                assert alias.name.split(".", 1)[0] not in (
                    "PySide6",
                    "shiboken6",
                    "pyqtgraph",
                    "socket",
                    "asyncio",
                )
        elif isinstance(node, ast.ImportFrom) and node.module:
            assert node.module.split(".", 1)[0] not in (
                "PySide6",
                "shiboken6",
                "pyqtgraph",
                "socket",
                "asyncio",
            )
    # Qt modules may be loaded by external pytest plugins (pytest-qt); AST above proves
    # this fuzz module itself never imports Qt or socket/asyncio libraries. In explicit
    # pure-fuzz runs W34_REQUIRE_QT_FREE=1 also asserts worker sys.modules is Qt-free.
    if os.environ.get("W34_REQUIRE_QT_FREE") == "1":
        assert "PySide6" not in sys.modules and "pyqtgraph" not in sys.modules


@given(
    row_count=st.integers(min_value=0, max_value=40),
    texts=st.lists(hostile_text_strategy(), min_size=1, max_size=3),
    vals=st.lists(numeric_strategy, min_size=3, max_size=3),
)
@example(row_count=3, texts=["=u", "\ufeff=7*6", " plain "], vals=[-1.5, 2.25, 3.0])
def test_fuzz_long_layout_header_typed_values_and_guarded_csv(
    tmp_path: Path,
    row_count: int,
    texts: list[str],
    vals: list[CellValue],
) -> None:
    units = [t for t in texts[:3]] + ["u"] * 3
    roles = ["r1", "@role2", "plain"][:3]
    s_ids = ["s1", "s2", "s3"]
    series_map = {}
    for idx, sid in enumerate(s_ids):
        v = _num_or_none(vals[idx])
        series_map[sid] = tuple(
            (float(i), float(v) if v is not None else float(i) * -0.5) for i in range(row_count)
        )
    src = PlotSeriesSource(
        series=series_map,
        units={sid: units[idx] for idx, sid in enumerate(s_ids)},
        roles={sid: roles[idx] for idx, sid in enumerate(s_ids)},
        series_order=tuple(s_ids),
    )
    rows = list(iter_plot_long_cells(src, s_ids))
    assert all(len(r) == len(LONG_HEADER) for r in rows)
    assert len(rows) == row_count * len(s_ids)
    header = list(LONG_HEADER)
    out_csv = tmp_path / "long_fuzz.csv"
    write_csv_rows(out_csv, header, rows, delimiter=";")
    with open(out_csv, "r", encoding="utf-8", newline="") as fh:
        parsed = list(csv.reader(fh, delimiter=";"))
    assert parsed[0] == header and len(parsed) == len(rows) + 1
    for got in parsed[1:]:
        assert len(got) == len(header)
        assert got[3] == independent_guard_only(got[3]) or got[3].startswith("'")


finite_coord = st.floats(min_value=-2000.0, max_value=8000.0, allow_nan=False, allow_infinity=False)
finite_val = st.floats(min_value=-1e6, max_value=1e6, allow_nan=False, allow_infinity=False)


@st.composite
def _aligned_series_case(
    draw: st.DrawFn,
) -> tuple[
    dict[str, tuple[Sample, ...]], list[str], bool, str, float | None, float | None, bool, str
]:
    n_ser = draw(st.integers(min_value=1, max_value=4))
    ids = [f"ser_{i}" for i in range(n_ser)]
    with_ids = draw(st.booleans())
    samples: dict[str, tuple[Sample, ...]] = {}
    for sid in ids:
        n = draw(st.integers(min_value=0, max_value=40))
        ts = draw(st.lists(finite_coord, min_size=n, max_size=n))
        if draw(st.booleans()):
            ts.sort()
        vals = draw(st.lists(finite_val, min_size=n, max_size=n))
        rows = draw(st.lists(st.integers(min_value=1, max_value=25), min_size=n, max_size=n))
        samples[sid] = tuple(
            Sample(t=round(ts[k], 3), value=round(vals[k], 4), row_id=rows[k] if with_ids else None)
            for k in range(n)
        )
    base = draw(st.sampled_from(ids))
    method = draw(st.sampled_from(["auto", "rows", "linear", "hold", "nearest"]))
    same_rec = draw(st.booleans())
    if method == "rows" or (method == "auto" and same_rec):
        for sid in ids:
            samples[sid] = tuple(
                Sample(t=s.t, value=s.value, row_id=s.row_id if s.row_id is not None else idx + 1)
                for idx, s in enumerate(samples[sid])
            )
    gap = draw(st.sampled_from([None, 0.0, 25.0, 120.0, 900.0]))
    skew = draw(st.sampled_from([None, 3.0, 40.0]))
    return samples, ids, with_ids, method, gap, skew, same_rec, base


@given(case=_aligned_series_case())
def test_fuzz_streaming_aligned_matches_batch_reference(
    case: tuple[
        dict[str, tuple[Sample, ...]],
        list[str],
        bool,
        str,
        float | None,
        float | None,
        bool,
        str,
    ],
) -> None:
    samples, ids, _with_ids, method, gap, skew, same_rec, base = case
    ref = build_aligned_table(
        samples,
        ids,
        base,
        method=method,
        max_gap_ms=gap,
        max_row_skew_ms=skew,
        same_record_step=same_rec,
    )
    stream = stream_aligned_rows(
        lambda sid: iter(samples[sid]),
        ids,
        base,
        method=method,
        max_gap_ms=gap,
        max_row_skew_ms=skew,
        same_record_step=same_rec,
    )
    hint_rows = stream.stats.base_count
    got = list(stream.iter_rows())
    expected = list(ref.iter_rows())
    assert got == expected
    assert stream.header == ref.header
    assert stream.method_resolved == ref.method_resolved
    assert stream.max_gap_ms == ref.max_gap_ms
    assert stream.base_series == ref.base_series
    assert stream.series_order == ref.series_order
    assert hint_rows == ref.base_count and stream.stats.base_count == ref.base_count
    assert stream.stats.sample_count == sum(len(v) for v in samples.values())
    assert stream.dropped_by_series == dict(ref.dropped_by_series)
    assert stream.dropped_total == ref.dropped_total


@st.composite
def _plot_rows_case(draw: st.DrawFn) -> tuple[PlotSeriesSource, list[str], bool]:
    n_ser = draw(st.integers(min_value=1, max_value=5))
    ids = [f"p{i}" for i in range(n_ser)]
    series: dict[str, tuple[tuple[float, float], ...]] = {}
    specials = [-1.0, 0.0, 0.5, 1.0, 2.0, 3.5]
    for sid in ids:
        n = draw(st.integers(min_value=0, max_value=35))
        pts: list[tuple[float, float]] = []
        for _ in range(n):
            t = draw(
                st.one_of(
                    st.sampled_from(specials),
                    st.floats(min_value=-2, max_value=5, allow_nan=False, allow_infinity=False),
                )
            )
            v = draw(
                st.floats(min_value=-100, max_value=100, allow_nan=False, allow_infinity=False)
            )
            pts.append((t, v))
        if draw(st.booleans()):
            pts.sort(key=lambda p: p[0])
        series[sid] = tuple(pts)
    inc = draw(st.booleans())
    return PlotSeriesSource(series=series, series_order=tuple(ids)), ids, inc


@given(case=_plot_rows_case())
def test_fuzz_plot_rows_merge_matches_union_reference(
    case: tuple[PlotSeriesSource, list[str], bool],
) -> None:
    src, ids, inc = case
    maps = {
        sid: {
            float(t): float(v) for t, v in src.series[sid] if math.isfinite(t) and math.isfinite(v)
        }
        for sid in ids
    }
    times = sorted({t for m in maps.values() for t in m})
    expected: list[tuple[object, ...]] = []
    for idx, t in enumerate(times, start=1):
        row: list[object] = [idx, t]
        for sid in ids:
            val = maps[sid].get(t)
            row.append(val)
            if inc:
                row.append(t if val is not None else None)
        expected.append(tuple(row))
    assert list(iter_plot_rows_cells(src, ids, inc)) == expected


@given(
    raw_name=st.sampled_from(
        ["out", "out.csv", "out.xlsx", "out.XLSX", "a.b.txt", "x.y", "plain_name"]
    )
)
def test_fuzz_write_xlsx_suffix_normalization(tmp_path: Path, raw_name: str) -> None:
    target = tmp_path / raw_name
    summary = write_xlsx(target, [SheetSpec("rows", [(1, 2.5)])])
    expected_name = raw_name if raw_name.lower().endswith(".xlsx") else raw_name + ".xlsx"
    assert summary.path.name == expected_name
    assert summary.path.is_file() and zipfile.is_zipfile(summary.path)
