"""Regression unit tests for ATK-xlsx-export-1/2 NUL and CSV header formula guards."""

from __future__ import annotations

import csv
import json
from pathlib import Path
import xml.etree.ElementTree as ET
import zipfile

import openpyxl  # type: ignore[import-untyped]
import pytest

from integration.w34_run_fixtures import FakeClock, WALL_NS, make_header
from protobench.application.export_common import CellValue, ExportOptions
from protobench.application.export_layouts import (
    LONG_HEADER,
    PlotSeriesSource,
    aligned_layout_header,
    aligned_series_order,
    csv_cell_text,
    guard_formula_text,
    rows_layout_header,
    write_csv_rows,
)
from protobench.application.export_xlsx import export_plot_data, export_run_data
from protobench.application.run_journal import RunJournalWriter
from protobench.domain.program.journal import SeriesMeta, rows_csv_header
from protobench.infrastructure.xlsx_writer import (
    SheetSpec,
    guard_xlsx_text,
    sanitize_xml_text,
    write_xlsx,
)

TRIGGERS = ("=7*6", "=40+2", "+7*6", "-7*6", "@SUM(1;2)", "=cmd")
HOSTILE_PREFIXES = (
    "\x00",
    "\x00\x00",
    "\x00\ufeff",
    "\ufeff\x00",
    "\x00\ufeff\x00",
    "\x00\t",
    "\x00 ",
    "\x00\r",
    "\x00\n",
)


def _assert_guarded_text(text: str) -> None:
    assert text.startswith("'")
    assert not text[1:].startswith(("\x00", "\ufeff"))
    assert guard_formula_text(text) == text


def _assert_not_formula(text: str) -> None:
    assert not text.startswith(("=", "+", "-", "@", "\t", "\r", "\n"))
    assert not text.lstrip("\x00\ufeff").startswith(("=", "+", "-", "@", "\t", "\r", "\n"))


def _read_csv(path: Path, delimiter: str = ",", bom: bool = False) -> list[list[str]]:
    enc = "utf-8-sig" if bom else "utf-8"
    with open(path, "r", encoding=enc, newline="") as fh:
        return list(csv.reader(fh, delimiter=delimiter))


def _build_run(
    data_root: Path,
    run_id: str,
    series_id: str,
    *,
    unit: str = "AU",
    step_id: str = "step1",
) -> Path:
    clock = FakeClock()
    header = make_header(run_id, clock.ns, series=(SeriesMeta(series_id, "Title", unit),))
    writer = RunJournalWriter.create(
        data_root,
        header=header,
        clock=clock,
        wall_clock_ns=lambda: WALL_NS,
    )
    for i in range(3):
        clock.ns += 10_000_000
        writer.record_row(
            values={series_id: 1.5 + i},
            value_times_ns={series_id: clock.ns},
            t_mono_ns=clock.ns,
            step_id=step_id,
            row_id=i + 1,
        )
    for i in range(3):
        clock.ns += 5_000_000
        writer.record_sample(
            (run_id, series_id),
            clock.ns,
            2.5 + i,
            unit=unit,
            role="\x00@role",
            row_id=i + 1,
            step_id=step_id,
            t_tx_ns=clock.ns - 1_000_000,
            t_rx_ns=clock.ns,
        )
    writer.flush_now(timeout_s=5.0)
    writer.finish("completed", verdicts={}, timeout_s=5.0)
    return writer.run_dir


def _meta_dict(path: Path, sheet: str = "meta") -> dict[str, object]:
    wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
    rows = list(wb[sheet].iter_rows(values_only=True))
    wb.close()
    out: dict[str, object] = {}
    for r in rows[1:]:
        if r and r[0] is not None:
            out[str(r[0])] = r[1]
    return out


def _worksheet_f_count(path: Path) -> int:
    ns = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
    total = 0
    with zipfile.ZipFile(path) as zf:
        for name in zf.namelist():
            if name.startswith("xl/worksheets/") and name.endswith(".xml"):
                root = ET.fromstring(zf.read(name))
                total += sum(1 for _ in root.iter(f"{ns}f"))
                assert b"<f" not in zf.read(name)
    return total


@pytest.mark.parametrize("prefix", HOSTILE_PREFIXES)
@pytest.mark.parametrize("trigger", TRIGGERS)
def test_guard_nul_bom_prefix_permutations(prefix: str, trigger: str) -> None:
    text = prefix + trigger
    out = guard_formula_text(text)
    _assert_guarded_text(out)
    _assert_not_formula(out)
    assert guard_formula_text(out) == out


@pytest.mark.parametrize(
    "text",
    ["\x00\t=", "\x00 =", "\x00@", "\x00+", "\x00-", "\x00\t=", "\x00\x00=7*6", "\x00\ufeff=cmd"],
)
def test_guard_prompt_named_permutations(text: str) -> None:
    out = guard_formula_text(text)
    _assert_guarded_text(out)
    _assert_not_formula(out)


def test_guard_safe_interior_nul_and_parity_unchanged() -> None:
    safe = ["plain", "hello world", "  leading spaces", "trailing ", "a\x00b", "x\x00=7*6", "\x00"]
    for s in safe:
        assert guard_formula_text(s) == s.lstrip("\ufeff")
    assert guard_formula_text("\ufeffplain") == "plain"
    assert guard_formula_text("a\x00=7*6") == "a\x00=7*6"
    non_nul = ["=1+1", "+1+1", "-1+1", "@A1", "\t=1", "\r=1", " =1", "\ufeff=7*6", "plain"]
    for s in non_nul:
        assert guard_xlsx_text(s) == guard_formula_text(s)
    assert csv_cell_text(-1.5) == "-1.5"
    assert csv_cell_text(3) == "3"
    assert csv_cell_text(None) == ""
    assert csv_cell_text(True) == "1.0"


def test_write_csv_rows_guards_header_and_cells_roundtrip(tmp_path: Path) -> None:
    header = ("=7*6", "\x00=7*6", "\x00\ufeff=cmd", "\x00\t=1", "\x00@x", "clean")
    text_rows: list[tuple[CellValue, ...]] = [
        ("\x00=7*6", "\x00\ufeff=40+2", "\x00\x00-1", "\x00@role", "\x00+7", "ok"),
        ("=7*6", "\x00\t=2", "\x00 -3", "\x00+1", "\x00\r=4", -2.5),
    ]
    for delimiter in (",", ";", "\t"):
        for bom in (False, True):
            target = tmp_path / f"h_{ord(delimiter)}_{bom}.csv"
            write_csv_rows(target, header, text_rows, delimiter=delimiter, bom=bom)
            parsed = _read_csv(target, delimiter, bom)
            assert parsed[0] == [guard_formula_text(h) for h in header]
            for h_cell in parsed[0]:
                _assert_not_formula(h_cell)
            for src_row, got_row in zip(text_rows, parsed[1:], strict=True):
                for src, got in zip(src_row, got_row, strict=True):
                    assert got == csv_cell_text(src)
                    if isinstance(src, str):
                        _assert_not_formula(got)
            assert float(parsed[2][5]) == -2.5


def test_plot_csv_headers_guarded_all_layouts_and_raw_header_api(tmp_path: Path) -> None:
    sids = ("=7*6", "\x00=7*6", "\x00\ufeff=cmd", "clean_s")
    source = PlotSeriesSource(
        series={sid: ((0.0, 1.5), (1.0, 2.5)) for sid in sids},
        units={sid: "\x00=40+2" for sid in sids},
        roles={sid: "\x00+role" for sid in sids},
        series_order=sids,
    )
    for layout in ("rows", "long", "aligned"):
        for delimiter in (",", ";", "\t"):
            target = tmp_path / f"p_{layout}_{ord(delimiter)}.csv"
            export_plot_data(
                target,
                source,
                format="csv",
                options=ExportOptions(layout=layout, delimiter=delimiter),
            )
            got = _read_csv(target, delimiter)
            if layout == "rows":
                raw_header = rows_layout_header(list(sids), True)
            elif layout == "long":
                raw_header = LONG_HEADER
            else:
                order = aligned_series_order(list(sids), sids[0])
                raw_header = aligned_layout_header(list(sids), order[0])
            assert got[0] == [guard_formula_text(h) for h in raw_header]
            for h_cell in got[0]:
                _assert_not_formula(h_cell)
            if layout == "rows":
                assert len(got) > 1 and len(got[0]) == 2 + 2 * len(sids)
            for r in got[1:]:
                if layout == "long":
                    for idx in (1, 3, 4):
                        assert r[idx] == guard_formula_text(r[idx])
                        _assert_not_formula(r[idx])
                    assert float(r[2]) in (1.5, 2.5)
            if layout == "rows":
                assert rows_layout_header(list(sids), False) == tuple(
                    rows_csv_header(list(sids), False)
                )


def test_run_csv_headers_cells_and_metadata_roundtrip(tmp_path: Path) -> None:
    run_dir = _build_run(tmp_path / "data_a", "run_hdr_a", "=7*6")
    out_dir = tmp_path / "out_a"
    out_dir.mkdir()
    csv_target = out_dir / "run_rows.csv"
    export_run_data(
        csv_target,
        run_dir,
        format="csv",
        options=ExportOptions(layout="rows", delimiter=","),
    )
    parsed = _read_csv(csv_target, ",")
    assert parsed[0][2] == "'=7*6"
    assert parsed[0][3] == "t_=7*6_s"
    for h_cell in parsed[0]:
        _assert_not_formula(h_cell)
    sidecar = json.loads((out_dir / "run.json").read_text(encoding="utf-8"))
    assert sidecar["header"]["series"][0]["id"] == "=7*6"

    xlsx_target = out_dir / "run_rows.xlsx"
    export_run_data(xlsx_target, run_dir, format="xlsx", options=ExportOptions(layout="rows"))
    assert _worksheet_f_count(xlsx_target) == 0
    wb = openpyxl.load_workbook(xlsx_target, read_only=True, data_only=True)
    ws = wb["rows"]
    xrows = list(ws.iter_rows())
    assert xrows[0][2].value == "'=7*6"
    assert xrows[0][2].data_type == "s"
    for cell in xrows[1]:
        if cell.value is not None:
            assert cell.data_type == "n"
    wb.close()
    meta = _meta_dict(xlsx_target)
    meta_header = json.loads(str(meta["header_json"]))
    assert meta_header["series"][0]["id"] == "=7*6"

    run_nul = _build_run(
        tmp_path / "data_b", "run_nul_b", "s_clean", unit="\x00=40+2", step_id="\x00=7*6"
    )
    nul_out_dir = tmp_path / "out_b"
    nul_out_dir.mkdir()
    nul_csv = nul_out_dir / "run_long.csv"
    export_run_data(
        nul_csv,
        run_nul,
        format="csv",
        options=ExportOptions(layout="long", delimiter=";"),
    )
    long_rows = _read_csv(nul_csv, ";")
    assert long_rows[0] == list(LONG_HEADER)
    for r in long_rows[1:]:
        assert r[1] == "s_clean"
        assert r[3] == "'=40+2" and r[3] == guard_formula_text("\x00=40+2")
        assert r[6] == "'=7*6" and r[6] == guard_formula_text("\x00=7*6")
        assert r[4] == guard_formula_text("\x00@role")
        for idx in (1, 3, 4, 6):
            _assert_not_formula(r[idx])


@pytest.mark.parametrize("layout", ["rows", "long", "aligned"])
def test_xlsx_exports_zero_f_and_safe_string_types(tmp_path: Path, layout: str) -> None:
    sids = ("\x00=7*6", "\x00\ufeff=cmd", "=7*6", "clean_s")
    source = PlotSeriesSource(
        series={sid: ((0.0, -1.25), (1.0, 2.75)) for sid in sids},
        units={sid: "\x00=40+2" for sid in sids},
        roles={sid: "\x00@role" for sid in sids},
        series_order=sids,
    )
    target = tmp_path / f"plot_{layout}.xlsx"
    export_plot_data(
        target,
        source,
        format="xlsx",
        options=ExportOptions(layout=layout, include_value_times=False),
    )
    assert _worksheet_f_count(target) == 0
    wb = openpyxl.load_workbook(target, read_only=True, data_only=True)
    ws = wb[layout]
    rows = list(ws.iter_rows())
    assert all(c.data_type == "s" for c in rows[0])
    for row in rows[1:]:
        for cell in row:
            if isinstance(cell.value, str):
                assert cell.data_type == "s"
                assert not cell.value.startswith("=")
    if layout == "long":
        for row in rows[1:]:
            assert row[1].value in ("\ufffd=7*6", "'=7*6", "clean_s") or isinstance(
                row[1].value, str
            )
            assert row[1].data_type == "s"
            assert row[3].data_type == "s"
            assert row[2].data_type == "n" and row[2].value in (-1.25, 2.75)
    wb.close()

    direct = tmp_path / "direct.xlsx"
    write_xlsx(
        direct,
        [
            SheetSpec(
                "rows",
                [("\x00=7*6", "\x00=40+2", -3.5)],
                header=("\x00=7*6", "=cmd", "num"),
            )
        ],
    )
    assert _worksheet_f_count(direct) == 0
    wb = openpyxl.load_workbook(direct, read_only=True, data_only=True)
    drows = list(wb["rows"].iter_rows())
    assert [c.value for c in drows[0]] == [
        sanitize_xml_text(guard_xlsx_text("\x00=7*6"))[0],
        sanitize_xml_text(guard_xlsx_text("=cmd"))[0],
        "num",
    ]
    assert all(c.data_type == "s" for c in drows[0])
    assert [c.value for c in drows[1][:2]] == [
        sanitize_xml_text(guard_xlsx_text("\x00=7*6"))[0],
        sanitize_xml_text(guard_xlsx_text("\x00=40+2"))[0],
    ]
    assert all(c.data_type == "s" for c in drows[1][:2])
    assert drows[1][2].data_type == "n" and drows[1][2].value == -3.5
    wb.close()
