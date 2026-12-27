"""Additional edge and branch tests for W34 core export modules."""

from __future__ import annotations

from pathlib import Path

import openpyxl  # type: ignore[import-untyped]
import pytest
from support import needs_symlinks

from integration.w34_run_fixtures import build_run
from collections.abc import Callable
from protobench.application.export_common import (
    CellValue,
    AtomicFile,
    ExportCancelledError,
    ExportOptions,
    check_cancel,
    report_progress,
    validate_target_path,
)
from protobench.application.export_layouts import (
    LONG_HEADER,
    PlotSeriesSource,
    csv_cell_text,
    iter_plot_rows_cells,
    iter_recording_long_cells,
    recording_delimiter,
)
from protobench.application.export_xlsx import export_plot_data, export_run_data
from protobench.application.run_journal_recovery import RecoveryScanner
from protobench.infrastructure.xlsx_writer import SheetSpec, XlsxCancelledError, write_xlsx


def _collect_into(pl: list[tuple[int, int]]) -> Callable[[int, int], None]:
    def cb(d: int, t: int) -> None:
        pl.append((d, t))

    return cb


def test_options_validation_and_common_helpers(tmp_path: Path) -> None:
    bad_options = [
        ExportOptions(layout="bad"),
        ExportOptions(delimiter="|"),
        ExportOptions(method="unknown"),
        ExportOptions(max_gap_ms=-1.0),
        ExportOptions(max_row_skew_ms=True),
        ExportOptions(nominal_period_ms=-5.0),
    ]
    for opts in bad_options:
        with pytest.raises(ValueError):
            opts.validated()
    assert ExportOptions().validated().layout == "rows"

    with pytest.raises(ExportCancelledError):
        check_cancel(lambda: True)
    check_cancel(None)
    check_cancel(lambda: False)
    report_progress(None, 1, 10)
    seen: list[tuple[int, int]] = []
    report_progress(lambda d, t: seen.append((d, t)), 5, 10)
    assert seen == [(5, 10)]

    assert csv_cell_text(True) == "1.0" and csv_cell_text(False) == "0.0"
    assert csv_cell_text(None) == ""

    with pytest.raises(ValueError):
        validate_target_path("..")
    with pytest.raises(ValueError):
        validate_target_path(tmp_path)
    named = validate_target_path(tmp_path / "data", expected_suffix=".csv")
    assert named.name == "data.csv"

    with pytest.raises(ValueError):
        validate_target_path(
            tmp_path / "x", expected_suffix=".csv", protected=(tmp_path / "x.csv",)
        )
    live_dir = tmp_path / "live_dir"
    live_dir.mkdir()
    (live_dir / "journal.jsonl").write_bytes(b"j")
    (live_dir / "run.json").write_bytes(b"m")
    for name in ("journal.jsonl", "run.json"):
        with pytest.raises(ValueError):
            validate_target_path(live_dir / name)

    atomic = AtomicFile(tmp_path / "never_committed.csv")
    with pytest.raises(ValueError, match="no output file"):
        atomic.commit()


def test_xlsx_writer_more_edge_branches(tmp_path: Path) -> None:
    with pytest.raises(ValueError):
        write_xlsx(tmp_path / "empty.xlsx", [])
    with pytest.raises(ValueError):
        write_xlsx(tmp_path, [SheetSpec("rows", [(1,)])])

    huge_int = 1 << 14000
    path = tmp_path / "huge.xlsx"
    progress_calls: list[tuple[int, int]] = []
    meta_with_san_row: list[tuple[str, CellValue]] = [
        ("format", "t"),
        ("sanitized_chars", 0),
        ("k", "a\x01"),
    ]
    write_xlsx(
        path,
        [
            SheetSpec("rows", ((huge_int, i) for i in range(600))),
            SheetSpec("meta", meta_with_san_row),
        ],
        progress=lambda d, t: progress_calls.append((d, t)),
    )
    assert progress_calls, "progress callback invoked for >256 rows"
    wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
    first = list(wb["rows"].iter_rows())[0]
    assert first[0].data_type == "s" and first[0].value == str(huge_int)
    meta_vals = [r for r in wb["meta"].iter_rows(values_only=True)]
    san_rows = [r for r in meta_vals if r[0] == "sanitized_chars"]
    assert len(san_rows) == 1 and san_rows[0][1] == 1

    # Sweep cancel thresholds to hit spool-loop and zip-loop cancel checks.
    for threshold in range(1, 12):
        dest = tmp_path / f"cancel_{threshold}.xlsx"
        calls = [0]

        def cancel_after(calls: list[int] = calls, threshold: int = threshold) -> bool:
            calls[0] += 1
            return calls[0] >= threshold

        with pytest.raises(XlsxCancelledError):
            write_xlsx(
                dest,
                [
                    SheetSpec("s1", ((i, i) for i in range(10))),
                    SheetSpec("meta", (("k", "v") for _ in range(10))),
                ],
                cancel_check=cancel_after,
            )
        assert not dest.exists()
    assert not [p for p in tmp_path.iterdir() if p.suffix == ".tmp"]


@needs_symlinks
def test_recording_and_run_export_reject_links(tmp_path: Path) -> None:
    rec = tmp_path / "rec.csv"
    rec.write_text(",".join(LONG_HEADER) + "\n", encoding="utf-8")
    assert recording_delimiter(rec) == ","
    link = tmp_path / "link_rec.csv"
    link.symlink_to(rec)
    assert recording_delimiter(link) is None

    run_dir = build_run(tmp_path / "data")
    fake_run = tmp_path / "fake_run"
    fake_run.mkdir()
    (fake_run / "journal.jsonl").symlink_to(run_dir / "journal.jsonl")
    with pytest.raises(ValueError):
        export_run_data(tmp_path / "nope.xlsx", fake_run, format="xlsx")


def test_recording_and_plot_iterators_edge_rows(tmp_path: Path) -> None:
    rec = tmp_path / "rec.csv"
    rec.write_text("wrong,header\n1,2\n", encoding="utf-8")
    assert recording_delimiter(rec) is None
    assert recording_delimiter(tmp_path / "missing.csv") is None

    lines = [
        ",".join(LONG_HEADER),
        "0.1,ser,-2.5,unit,role,1,step,0.01,0.02",
        "too,few,fields",
        "0.2,ser2,badval,unit,role,abc,step,,",
        f"0.3,ser3,3.5,unit,role,{'9' * 25},step,,",
    ]
    rec.write_text("\n".join(lines) + "\n", encoding="utf-8")
    assert recording_delimiter(rec) == ","
    rows = list(iter_recording_long_cells(rec, ","))
    assert len(rows) == 3
    assert rows[0][2] == -2.5 and rows[0][5] == 1
    assert rows[1][2] is None and rows[1][5] is None and rows[1][7] is None
    assert rows[2][5] is None

    semi = tmp_path / "semi.csv"
    semi.write_text(";".join(LONG_HEADER) + "\n", encoding="utf-8")
    assert recording_delimiter(semi) == ";"

    src = PlotSeriesSource(series={"a": ((0.0, 1.0), (1.0, 2.0)), "b": ((1.0, 5.0),)})
    plot_rows = list(iter_plot_rows_cells(src, ["a", "b"], True))
    assert len(plot_rows) == 2
    # At t=0 series b missing -> value None and value-time None.
    assert plot_rows[0][4] is None and plot_rows[0][5] is None


def test_run_and_plot_export_more_branches(tmp_path: Path) -> None:
    run_dir = build_run(tmp_path / "data", row_count=300, sample_count=10)
    data_root = tmp_path / "data"
    summaries = RecoveryScanner(data_root).scan().runs
    summary_obj = next(s for s in summaries if s.folder.resolve() == run_dir.resolve())

    with pytest.raises(ValueError):
        export_run_data(tmp_path / "bad.bin", run_dir, format="zip")
    with pytest.raises(ValueError):
        export_run_data(tmp_path / "x.xlsx", run_dir, format="xlsx", data_root=tmp_path / "other")
    with pytest.raises(ValueError):
        export_run_data(tmp_path / "x.xlsx", tmp_path / "missing_run", format="xlsx")
    assert run_dir.is_dir()

    # RunSummary instance accepted as run argument; cancel_check False bridge exercised.
    prog: list[tuple[int, int]] = []
    out_xlsx = tmp_path / "from_summary.xlsx"
    s = export_run_data(
        out_xlsx,
        summary_obj,
        format="xlsx",
        progress=lambda d, t: prog.append((d, t)),
        cancel_check=lambda: False,
    )
    assert out_xlsx.is_file() and s.rows_written == 300 and prog

    # Cancel check True via bridge on workbook writer -> ExportCancelledError.
    with pytest.raises(ExportCancelledError):
        export_run_data(
            tmp_path / "never.xlsx",
            run_dir,
            format="xlsx",
            cancel_check=lambda: True,
        )

    # Corrupt header (empty journal) refused.
    fake_run = tmp_path / "fake_run"
    fake_run.mkdir()
    (fake_run / "journal.jsonl").write_text("", encoding="utf-8")
    with pytest.raises(ValueError):
        export_run_data(tmp_path / "nope.xlsx", fake_run, format="xlsx")

    src = PlotSeriesSource(series={"s": ((0.0, 1.0), (1.0, 2.0))})
    with pytest.raises(ValueError):
        export_plot_data(tmp_path / "bad.xlsx", src, format="ods")
    for layout in ("rows", "long", "aligned"):
        dst = tmp_path / f"plot_{layout}.xlsx"
        p_list: list[tuple[int, int]] = []
        res = export_plot_data(
            dst,
            src,
            format="xlsx",
            options=ExportOptions(layout=layout, base_series="s", method="linear"),
            progress=_collect_into(p_list),
            cancel_check=lambda: False,
        )
        assert dst.is_file() and res.rows_written >= 1
