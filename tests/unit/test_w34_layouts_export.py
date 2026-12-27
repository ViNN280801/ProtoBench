"""Unit tests for typed layouts, CSV/XLSX export, meta/run.json and ES 6.4 bundle."""

from __future__ import annotations

from collections.abc import Iterator
import csv
import json
import math
from pathlib import Path
import zipfile

import openpyxl  # type: ignore[import-untyped]
import pytest
from support import needs_symlinks

from integration.w34_run_fixtures import build_run
from protobench.application.alignment import Sample
from protobench.application.export_common import (
    ExportOptions,
    protected_run_paths,
    validate_target_path,
)
from protobench.application.export_layouts import (
    LONG_HEADER,
    PlotSeriesSource,
    build_aligned_table,
    default_max_gap_for_samples,
    guard_formula_text,
    iter_plot_long_cells,
    iter_plot_rows_cells,
    ordered_series_ids,
    rows_layout_header,
    write_csv_rows,
)
from protobench.application.export_xlsx import (
    META_FIXED_KEYS,
    export_plot_data,
    export_run_bundle,
    export_run_data,
)
from protobench.application.run_journal_recovery import export_run, read_journal
from protobench.domain.program.journal import RowRecord, rows_csv_header


def _meta_dict(path: Path, sheet: str = "meta") -> dict[str, object]:
    wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
    ws = wb[sheet]
    rows = list(ws.iter_rows(values_only=True))
    assert rows[0] == ("key", "value")
    out: dict[str, object] = {}
    for r in rows[1:]:
        if isinstance(r[0], str):
            out[r[0]] = r[1]
    return out


def _no_f_tags(path: Path) -> None:
    with zipfile.ZipFile(path) as zf:
        for name in zf.namelist():
            if name.startswith("xl/worksheets/"):
                assert b"<f" not in zf.read(name)


def _read_csv(path: Path, delimiter: str = ",", bom: bool = False) -> list[list[str]]:
    enc = "utf-8-sig" if bom else "utf-8"
    with open(path, "r", encoding=enc, newline="") as f:
        return list(csv.reader(f, delimiter=delimiter))


def test_rows_layout_headers_and_value_times_toggle(tmp_path: Path) -> None:
    run_dir = build_run(tmp_path / "data")
    for include_times in (True, False):
        opts = ExportOptions(layout="rows", include_value_times=include_times)
        target = tmp_path / f"rows_{include_times}.csv"
        summary = export_run_data(target, run_dir, format="csv", options=opts)
        assert summary.format == "csv" and summary.layout == "rows"
        got = _read_csv(summary.paths[0])
        expected_header = rows_csv_header(["A", "T"], include_times)
        assert got[0] == expected_header
        assert len(got) == summary.rows_written + 1 == 7
        for r in got[1:]:
            assert float(r[1]) >= 0
            assert "." in r[1] or r[1] == "0.0"
            assert not r[2].startswith("'")
            assert float(r[2]) < 0


def test_long_layout_exact_header_and_recording_fallback(tmp_path: Path) -> None:
    run_dir = build_run(tmp_path / "data", row_count=3, sample_count=5, with_recording=True)
    target = tmp_path / "long_rec.xlsx"
    export_run_data(
        target,
        run_dir,
        format="xlsx",
        options=ExportOptions(layout="long"),
    )
    wb = openpyxl.load_workbook(target, read_only=True, data_only=True)
    assert wb.sheetnames == ["long", "meta"]
    rows = list(wb["long"].iter_rows(values_only=True))
    assert tuple(rows[0]) == LONG_HEADER
    assert len(rows) - 1 == 5

    (run_dir / "recording.csv").unlink()
    target2 = tmp_path / "long_j.xlsx"
    export_run_data(target2, run_dir, format="xlsx", options=ExportOptions(layout="long"))
    wb2 = openpyxl.load_workbook(target2, read_only=True, data_only=True)
    rows2 = list(wb2["long"].iter_rows(values_only=True))
    assert tuple(rows2[0]) == LONG_HEADER
    assert len(rows2) - 1 == 5
    for r in rows2[1:]:
        assert isinstance(r[1], str) and isinstance(r[2], float)


def test_meta_matches_run_json_and_no_sidecar(tmp_path: Path) -> None:
    run_dir = build_run(tmp_path / "data", row_count=5, sample_count=7)
    bundle = export_run(run_dir, dest_dir=tmp_path / "bundle")
    run_json = json.loads(bundle.run_json.read_text(encoding="utf-8"))

    single_dir = tmp_path / "single"
    xlsx_path = single_dir / "chosen.xlsx"
    summary = export_run_data(
        xlsx_path, run_dir, format="xlsx", options=ExportOptions(layout="rows")
    )
    assert summary.paths == (xlsx_path,)
    assert sorted(p.name for p in single_dir.iterdir()) == ["chosen.xlsx"]
    assert not (single_dir / "run.json").exists()

    meta = _meta_dict(xlsx_path)
    keys = [
        r[0]
        for r in openpyxl.load_workbook(xlsx_path, read_only=True)["meta"].iter_rows(
            values_only=True
        )
        if r[0] is not None
    ][1:]
    assert keys[: len(META_FIXED_KEYS)] == list(META_FIXED_KEYS)
    assert keys[-1] == "sanitized_chars"

    assert meta["format"] == run_json["format"]
    assert meta["version"] == run_json["version"]
    assert meta["run_id"] == run_json["run_id"]
    assert meta["alignment_method"] == run_json["alignment_method"]
    assert meta["clean_finished"] is run_json["clean_finished"]
    assert meta["outcome"] == run_json["outcome"]
    assert meta["dropped_samples"] == run_json["dropped_samples"]
    assert meta["count_dropped"] == run_json["counts"]["dropped_samples"]
    assert meta["count_rows"] == run_json["counts"]["rows"]
    assert meta["count_samples"] == run_json["counts"]["samples"]
    assert meta["count_journal_records"] == run_json["counts"]["journal_records"]
    assert json.loads(str(meta["header_json"])) == run_json["header"]
    assert meta["xlsx_meta_version"] == 1 and meta["source"] == "run" and meta["layout"] == "rows"
    _no_f_tags(xlsx_path)

    ws = openpyxl.load_workbook(xlsx_path, read_only=True, data_only=True)["rows"]
    assert ws.title == "rows"


def test_aligned_gaps_dropped_skew_and_es55_defaults(tmp_path: Path) -> None:
    base = tuple(Sample(t=i * 100.0, value=float(i), row_id=i + 1) for i in range(10))
    other = tuple(Sample(t=i * 250.0, value=i * 10.0, row_id=i + 1) for i in range(4))
    samples = {"base_y": base, "other_x": other, "third": ()}
    gap_default = default_max_gap_for_samples(samples, ["base_y", "other_x"], "base_y")
    assert math.isclose(gap_default, 3.0 * 250.0, rel_tol=1e-9)

    table = build_aligned_table(
        samples,
        ["base_y", "other_x", "third"],
        "base_y",
        method="auto",
        max_row_skew_ms=50.0,
        same_record_step=False,
    )
    assert table.method_resolved == "linear"
    assert math.isclose(table.max_gap_ms, 750.0)
    assert table.header == ("t_s", "base_y", "other_x", "third", "row_skew_ms")
    rows = list(table.iter_rows())
    assert len(rows) == table.base_count == 10
    assert all(len(r) == len(table.header) for r in rows)
    col_other = list(table.columns[2])
    assert col_other.count(None) == table.dropped_by_series["other_x"]
    assert col_other.count(None) > 0
    assert table.dropped_total == sum(table.dropped_by_series.values()) > 0

    run_dir = build_run(tmp_path / "data", row_count=8, sample_count=4)
    path = tmp_path / "al.xlsx"
    summary = export_run_data(
        path,
        run_dir,
        format="xlsx",
        options=ExportOptions(layout="aligned", base_series="A", max_row_skew_ms=5.0),
    )
    meta = _meta_dict(path)
    assert meta["layout"] == "aligned"
    assert meta["base_series"] == "A"
    assert meta["max_row_skew_ms"] == 5.0
    assert isinstance(meta["max_gap_ms"], (int, float))
    assert summary.dropped_samples == meta["dropped_samples"] == meta["count_dropped"]
    wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
    assert wb.sheetnames == ["aligned", "meta"]
    data = list(wb["aligned"].iter_rows(values_only=True))
    assert tuple(data[0])[-1] == "row_skew_ms"
    assert len(data) - 1 == summary.rows_written

    # rows method from journal rows pairs by row_id.
    t_rows = build_aligned_table(
        {
            "A": (Sample(t=0, value=1.0, row_id=1), Sample(t=10, value=2.0, row_id=2)),
            "B": (Sample(t=5, value=11.0, row_id=1),),
        },
        ["A", "B"],
        "A",
        method="rows",
        same_record_step=True,
    )
    assert t_rows.method_resolved == "rows"
    assert t_rows.dropped_by_series["B"] == 1
    assert list(t_rows.iter_rows())[1][2] is None


def test_formula_corpus_csv_and_xlsx_strings_only_and_dialects(tmp_path: Path) -> None:
    corpus = ["=1+1", "+1+1", "-1+1", "@A1", "\t=1", "\r=1", " =1", "\ufeff=7*6"]
    hostile_ids = tuple(corpus[:3]) + ("clean_s",)
    source = PlotSeriesSource(
        series={sid: ((0.0, -1.5), (1.5, -2.25)) for sid in hostile_ids},
        units={sid: "=u+1" for sid in hostile_ids},
        roles={sid: "@role" for sid in hostile_ids},
    )
    # Long layout uses series id and unit strings directly.
    for delim, dname in ((",", "comma"), (";", "semi"), ("\t", "tab")):
        for bom in (False, True):
            target = tmp_path / f"f_{dname}_{bom}.csv"
            export_plot_data(
                target,
                source,
                format="csv",
                options=ExportOptions(layout="long", delimiter=delim, bom=bom),
            )
            got = _read_csv(target, delimiter=delim, bom=bom)
            assert tuple(got[0]) == LONG_HEADER
            for r in got[1:]:
                assert len(r) == len(LONG_HEADER)
                assert r[1].startswith("'") or r[1] == "clean_s"
                assert r[2] in ("-1.5", "-2.25") and not r[2].startswith("'")
                assert r[3] == "'=u+1" and r[4] == "'@role"

    # Direct hostile strings through write_csv_rows for exact corpus checks.
    csv_path = tmp_path / "corpus.csv"
    write_csv_rows(csv_path, ("text", "num"), [(s, -1.5) for s in corpus], delimiter=",", bom=True)
    parsed = _read_csv(csv_path, bom=True)
    assert parsed[0] == ["text", "num"]
    for i, s in enumerate(corpus):
        assert parsed[i + 1] == [guard_formula_text(s), "-1.5"]
        assert parsed[i + 1][0].startswith("'")

    xlsx_path = tmp_path / "corpus.xlsx"
    xlsx_res = export_plot_data(
        xlsx_path,
        PlotSeriesSource(
            series={"=1+1": ((0.0, -3.5),), "\ufeff=7*6": ((0.0, 2.0),)},
            units={"=1+1": "+u", "\ufeff=7*6": "@u"},
            roles={"=1+1": "-r", "\ufeff=7*6": "\t=role"},
        ),
        format="xlsx",
        options=ExportOptions(layout="long"),
    )
    wb = openpyxl.load_workbook(xlsx_path, read_only=True, data_only=True)
    rows = list(wb["long"].iter_rows())
    for row in rows[1:]:
        v1, v3, v4 = row[1].value, row[3].value, row[4].value
        assert isinstance(v1, str) and isinstance(v3, str) and isinstance(v4, str)
        assert row[1].data_type == "s" and v1.startswith("'")
        assert row[3].data_type == "s" and v3.startswith("'") and v4.startswith("'")
        assert row[2].data_type == "n" and isinstance(row[2].value, float)
    _no_f_tags(xlsx_path)
    assert xlsx_res.rows_written == 2
    for line in rows[0]:
        assert line.data_type == "s"

    # Newline, quotes and delimiters quoted intact by stdlib csv writer.
    special = 'line1\nline2, "quoted" ;\tend'
    sp = tmp_path / "quoted.csv"
    write_csv_rows(sp, ("s",), [(special,)], delimiter=",")
    assert _read_csv(sp)[1] == [special]


def test_empty_and_interrupted_recovered_runs_export(tmp_path: Path) -> None:
    empty_dir = build_run(tmp_path / "data_empty", row_count=0, sample_count=0, clean=True)
    p_empty = tmp_path / "empty.xlsx"
    s_empty = export_run_data(p_empty, empty_dir, format="xlsx")
    assert s_empty.rows_written == 0
    meta_e = _meta_dict(p_empty)
    assert meta_e["count_rows"] == 0
    wb = openpyxl.load_workbook(p_empty, read_only=True, data_only=True)
    assert wb.sheetnames == ["rows", "meta"]

    run_dir = build_run(tmp_path / "data_int", row_count=4, sample_count=3, clean=False)
    res = read_journal(run_dir / "journal.jsonl")
    assert not res.is_clean_finished and res.torn_tail
    p_int = tmp_path / "interrupted.xlsx"
    export_run_data(p_int, run_dir, format="xlsx", options=ExportOptions(layout="rows"))
    meta_i = _meta_dict(p_int)
    assert meta_i["clean_finished"] is False
    assert meta_i["outcome"] is None
    b_sum = export_run_bundle(
        run_dir, dest_dir=tmp_path / "bundle_int", options=ExportOptions(include_xlsx=True)
    )
    assert (b_sum.folder / "run.json").exists()
    assert (b_sum.folder / "rows.csv").exists()


def test_folder_bundle_files_run_json_unchanged_and_optional_xlsx(tmp_path: Path) -> None:
    run_dir = build_run(tmp_path / "data")
    ref = export_run(run_dir, dest_dir=tmp_path / "ref_export")
    ref_bytes = ref.run_json.read_bytes()

    opts = ExportOptions(layout="rows", include_xlsx=True, delimiter=";", bom=True)
    summary = export_run_bundle(run_dir, dest_dir=tmp_path / "folder_bundle", options=opts)
    folder = summary.folder
    for name in ("rows.csv", "long.csv", "run.json", "experiment.json", "rows.xlsx"):
        assert (folder / name).is_file(), name
    assert (folder / "run.json").read_bytes() == ref_bytes
    wb = openpyxl.load_workbook(folder / "rows.xlsx", read_only=True, data_only=True)
    assert wb.sheetnames == ["rows", "meta"]
    meta = _meta_dict(folder / "rows.xlsx")
    assert meta["run_id"] == run_dir.name

    # W29 containment: refuse live run root, data root and symlinked destination.
    with pytest.raises(ValueError):
        export_run_bundle(run_dir, dest_dir=run_dir)
    with pytest.raises(ValueError):
        export_run_bundle(run_dir, dest_dir=tmp_path / "data")


@needs_symlinks
def test_folder_bundle_refuses_symlink_destination(tmp_path: Path) -> None:
    run_dir = build_run(tmp_path / "data")
    link_dir = tmp_path / "link_dest"
    link_dir.symlink_to(tmp_path / "safe_real", target_is_directory=True)
    with pytest.raises(ValueError):
        export_run_bundle(run_dir, dest_dir=link_dir)


def test_atomic_csv_failure_symlink_and_source_overwrite_refusal(tmp_path: Path) -> None:
    target = tmp_path / "keep.csv"
    sentinel = b"keep-me-intact\r\n"
    target.write_bytes(sentinel)

    def bad_rows() -> Iterator[tuple[str | int, int]]:
        yield ("ok", 1)
        raise OSError("disk full simulated")

    with pytest.raises(OSError, match="disk full simulated"):
        write_csv_rows(target, ("a", "b"), bad_rows())
    assert target.read_bytes() == sentinel
    leftovers = [
        p for p in tmp_path.iterdir() if p.name.startswith(".") and p.name.endswith(".tmp")
    ]
    assert leftovers == []

    run_dir = build_run(tmp_path / "data")
    live_manifest = run_dir / "run.json"
    before = live_manifest.read_bytes()
    with pytest.raises(ValueError):
        export_run_data(live_manifest, run_dir, format="xlsx")
    with pytest.raises(ValueError):
        export_run_data(run_dir / "journal.jsonl", run_dir, format="csv")
    assert live_manifest.read_bytes() == before

    protected = protected_run_paths(run_dir)
    with pytest.raises(ValueError):
        validate_target_path(run_dir / "run.json", protected=protected)
    for p in (run_dir / "journal.jsonl", run_dir / "recording.csv"):
        with pytest.raises(ValueError):
            export_run_data(p, run_dir, format="xlsx")


def test_generic_iterators_and_edge_numeric_values(tmp_path: Path) -> None:
    rows = (
        RowRecord(
            1,
            1_000_000_000,
            11_000_000_000,
            "s1",
            {"a": -1.0, "b": None},
            {"a": 11_000_000_000, "b": None},
        ),
        RowRecord(2, 2_000_000_000, 12_000_000_000, "s1", {"a": float("nan")}, {}),
    )
    assert ordered_series_ids(None, rows) == ["a", "b"]
    assert rows_layout_header(["a", "b"], False) == ("row", "t_s", "a", "b")
    plot_src = PlotSeriesSource(series={"x": ((0.0, 1.0), (1.0, float("inf"))), "y": ()})
    r_cells = list(iter_plot_rows_cells(plot_src, ["x", "y"], False))
    assert r_cells == [(1, 0.0, 1.0, None)]
    l_cells = list(iter_plot_long_cells(plot_src, ["x", "y"]))
    assert l_cells == [(0.0, "x", 1.0, "", "", None, "", None, None)]
