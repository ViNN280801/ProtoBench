"""Run files exported separately must describe the same readings as the run folder."""

import csv
import json
from pathlib import Path

import openpyxl  # type: ignore[import-untyped]
import pytest

from integration.w34_run_fixtures import FakeClock, T0_NS, build_run, make_header
from protobench.application.export_common import ExportOptions
from protobench.application.export_xlsx import export_run_bundle, export_run_data
from protobench.application.run_journal import RunJournalWriter
from protobench.application.run_journal_recovery import export_run
from protobench.domain.program.journal import LONG_CSV_HEADER


@pytest.fixture
def lagging_run(tmp_path: Path) -> Path:
    writer = RunJournalWriter.create(
        tmp_path / "data", header=make_header("lagging"), clock=FakeClock()
    )
    running = writer.layout.manifest.read_bytes()
    writer.record_row(values={"A": 1.0, "T": 2.0}, t_mono_ns=T0_NS, step_id="read", row_id=1)
    for value in [1.0, 2.0, 2.0, 3.0, 4.0]:
        writer.record_sample(("lagging", "A"), T0_NS, value, unit="V")
    assert writer.record_sample(("lagging", "A"), T0_NS, float("nan")) == -1
    assert writer.finish("stopped", verdicts={"r1": "failed"}, extra={"csv_dropped_samples": 2})
    writer.layout.manifest.write_bytes(running)
    with writer.layout.recording_csv.open("w", encoding="utf-8-sig", newline="") as stream:
        rows = csv.writer(stream, delimiter=";")
        rows.writerow(LONG_CSV_HEADER)
        for value, unit in [(1, "A"), (1, "V"), (2, ""), (3, "V")]:
            rows.writerow(["0", "A", value, unit, "", "", "", "", ""])
    return writer.run_dir


@pytest.mark.parametrize("layout", ["rows", "long", "aligned"])
def test_csv_recovery_matches_folder(tmp_path: Path, lagging_run: Path, layout: str) -> None:
    folder = export_run(lagging_run)
    target = tmp_path / "single" / "readings.csv"
    result = export_run_data(
        target, lagging_run, format="csv", options=ExportOptions(layout=layout)
    )

    if layout == "long":
        with target.open(encoding="utf-8", newline="") as stream:
            values = [(float(row[2]), row[3]) for row in list(csv.reader(stream))[1:]]
        assert values == [(1, "A"), (1, "V"), (2, "V"), (2, "V"), (3, "V"), (4, "V")]
        assert result.rows_written == 6
    assert (target.parent / "run.json").read_bytes() == folder.run_json.read_bytes()
    meta = json.loads(folder.run_json.read_bytes())
    assert meta["counts"]["samples"] == 6
    assert meta["recovery"]["samples_from_journal"] == 2
    assert meta["recovery"]["interrupted"]
    assert result.dropped_samples == (0 if layout == "aligned" else 3)


@pytest.mark.parametrize("layout", ["rows", "long", "aligned"])
def test_workbook_recovery_and_layout_counts(
    tmp_path: Path, lagging_run: Path, layout: str
) -> None:
    target = tmp_path / "single" / "readings.xlsx"
    result = export_run_data(target, lagging_run, options=ExportOptions(layout=layout))
    book = openpyxl.load_workbook(target, read_only=True, data_only=True)
    try:
        rows = list(book[layout].values)[1:]
        meta = {str(k): v for k, v in list(book["meta"].values)[1:]}
    finally:
        book.close()
    assert not (target.parent / "run.json").exists()
    if layout == "long":
        assert [(row[2], row[3]) for row in rows] == [
            (1, "A"),
            (1, "V"),
            (2, "V"),
            (2, "V"),
            (3, "V"),
            (4, "V"),
        ]
    assert meta["count_rows"] == result.rows_written == len(rows)
    assert meta["count_samples"] == (2 if layout == "aligned" else 6)
    assert meta["count_dropped"] == meta["dropped_samples"] == result.dropped_samples
    assert result.dropped_samples == (0 if layout == "aligned" else 3)
    assert meta["clean_finished"] is False
    assert meta["outcome"] == "stopped"


@pytest.mark.parametrize("tail", ["header", "torn", "oversized"])
def test_interrupted_recording_tail_in_csv_and_bundle_workbook(tmp_path: Path, tail: str) -> None:
    run = build_run(tmp_path / "data", sample_count=2, clean=False)
    recording = run / "recording.csv"
    original = recording.read_bytes()
    header, first, last = original.splitlines(keepends=True)
    if tail == "header":
        recording.write_bytes(header)
    elif tail == "torn":
        recording.write_bytes(header + first + last.rsplit(b",", 1)[0] + b",")
    else:
        recording.write_bytes(header + first + b"x" * 65537 + b",A,8,,,,,,\r\n")
    options = ExportOptions(layout="long", include_xlsx=True)
    result = export_run_bundle(run, options=options)
    target = tmp_path / "single" / "readings.csv"
    export_run_data(target, run, format="csv", options=options)

    assert target.read_bytes() == (result.folder / "long.csv").read_bytes() == original
    assert (target.parent / "run.json").read_bytes() == (result.folder / "run.json").read_bytes()
    book = openpyxl.load_workbook(result.folder / "long.xlsx", read_only=True, data_only=True)
    try:
        rows = list(book["long"].values)[1:]
        assert [row[2] for row in rows] == [-1.0, -1.25]
        assert rows[-1][-1] == rows[-1][0]
        assert {str(k): v for k, v in list(book["meta"].values)[1:]}["count_samples"] == 2
    finally:
        book.close()
