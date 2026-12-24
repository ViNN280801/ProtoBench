"""Recovery scanner, torn/corrupt journal reader, export bundle, CSV & retention tests."""

from __future__ import annotations

import csv
import json
import shutil
from pathlib import Path

import pytest

from protobench.application.run_journal import (
    RunJournalWriter,
    new_run_id,
)
from protobench.application.run_journal_recovery import (
    RecoveryScanner,
    export_run,
    read_journal,
)
from protobench.domain.program.journal import (
    JOURNAL_FILENAME,
    LONG_CSV_HEADER,
    BindingSnapshot,
    JournalHeader,
    JournalRecord,
    RunStatusClass,
    SeriesMeta,
    encode_record,
    folder_layout,
)
from protobench.infrastructure.run_recording import (
    RetentionPolicy,
    RunRecording,
    enforce_retention,
)


class FakeClock:
    def __init__(self, ns: int = 10_000_000_000) -> None:
        self.ns = ns

    def monotonic_ns(self) -> int:
        return self.ns


def make_header(
    run_id: str, t0: int = 10_000_000_000, wall: int = 1_700_000_000_000_000_000
) -> JournalHeader:
    return JournalHeader(
        run_id=run_id,
        t0_mono_ns=t0,
        started_wall_ns=wall,
        experiment_snapshot={"id": "exp-1", "name": "A(T)"},
        experiment_digest="b" * 64,
        bindings={"r1": BindingSnapshot("s1", "p", "ch", "proto", "1", "c" * 64)},
        series=(SeriesMeta("A", "Absorbance", "u=1"), SeriesMeta("T", "Temp", "=C")),
        alignment_method="nearest",
    )


def write_clean_run(
    root: Path,
    run_id: str,
    *,
    wall: int = 1_700_000_000_000_000_000,
    samples: int = 4,
    formula: bool = False,
) -> RunJournalWriter:
    clock = FakeClock(10_000_000_000)
    w = RunJournalWriter.create(
        root,
        header=make_header(run_id, clock.ns, wall),
        clock=clock,
        wall_clock_ns=lambda: wall + 1000,
    )
    rec = RunRecording(w.run_dir, clock=clock, t0_mono_ns=clock.ns)
    clock.ns += 100_000_000
    rec.record_sample(
        (run_id, "A"),
        clock.ns,
        -2.5,
        unit="u=1",
        role="=r1",
        row_id=1,
        step_id="+s1",
        t_tx_ns=10_000_000_010,
        t_rx_ns=clock.ns,
    )
    rec.record_sample((run_id, "T"), clock.ns, 25.5, unit="degC", role="r1", row_id=1, step_id="s1")
    for i in range(samples):
        clock.ns += 10_000_000
        w.record_row(
            values={"A": -2.5 - i, "T": 25.5 + i, "=evil": 1.5},
            value_times_ns={"A": clock.ns - 1000, "T": clock.ns - 2000, "extra": None},
            t_mono_ns=clock.ns,
            step_id="rec1",
            row_id=i + 1,
        )
    for i in range(samples * 2):
        w.record_sample(
            (run_id, "A"),
            clock.ns,
            float(i),
            unit="@unit",
            role="r1",
            row_id=i + 1,
            step_id="=step",
            t_tx_ns=clock.ns - 5,
            t_rx_ns=clock.ns,
        )
        rec.record_sample(
            (run_id, "A"),
            clock.ns,
            float(i),
            unit="@unit",
            role="r1",
            row_id=i + 1,
            step_id="=step",
            t_tx_ns=clock.ns - 5,
            t_rx_ns=clock.ns,
        )
    rec.record_raw("s1", b"\x01\x02\xff", direction="tx", t_mono_ns=clock.ns)
    assert rec.flush_now(timeout_s=3.0)
    assert rec.close(timeout_s=3.0)
    w.record_event("log", {"message": "done"})
    assert w.finish("completed", verdicts={"r1": "done"}, timeout_s=5.0)
    return w


def read_csv(path: Path, delimiter: str = ",", encoding: str = "utf-8") -> list[list[str]]:
    with open(path, "r", encoding=encoding, newline="") as f:
        return list(csv.reader(f, delimiter=delimiter))


def test_run_recording_csv_header_rows_and_raw_capture(tmp_path: Path) -> None:
    root = tmp_path
    w = write_clean_run(root, "run-rec1")
    layout = folder_layout(w.run_dir)
    assert layout.recording_csv.is_file() and layout.raw_capture.is_file()
    csv_rows = read_csv(layout.recording_csv)
    assert tuple(csv_rows[0]) == LONG_CSV_HEADER
    assert len(csv_rows) == 11  # header + 2 + 8 sample rows
    # Formula-safe text cells prefixed, negative numeric value NOT prefixed (ES 6.4).
    r1 = csv_rows[1]
    assert r1[2] == "-2.5" and not r1[2].startswith("'")
    assert r1[3] == "u=1"
    r2 = csv_rows[3]
    assert r2[1] == "A"
    # '@unit' formula cell must be prefixed
    assert csv_rows[3][3] == "'@unit"
    assert csv_rows[3][6] == "'=step"
    assert "finished" in layout.manifest.read_text("utf-8")
    raw_lines = layout.raw_capture.read_bytes().splitlines()
    raw_obj = json.loads(raw_lines[-1])
    assert (
        raw_obj["hex"] == "0102ff"
        and raw_obj["session_id"] == "s1"
        and raw_obj["direction"] == "tx"
    )


def test_recording_raw_backpressure_and_drops_counted(tmp_path: Path) -> None:
    root = tmp_path / "rawdrop"
    root.mkdir()
    (root / "run-x").mkdir()
    rec = RunRecording(
        root / "run-x", clock=FakeClock(), max_pending_samples=2, max_pending_raw_bytes=1024
    )
    try:
        dropped_samples = sum(0 if rec.record_sample(("s", "n"), i, 1.0) else 1 for i in range(20))
        dropped_raw = sum(
            0 if rec.record_raw("s", b"x" * 600, t_mono_ns=i) else 1 for i in range(10)
        )
        assert dropped_samples > 0 and dropped_raw > 0
        st = rec.stats
        assert st.samples_dropped == dropped_samples and st.raw_dropped == dropped_raw
    finally:
        assert rec.close(timeout_s=3.0)


def test_read_journal_clean_and_rows(tmp_path: Path) -> None:
    w = write_clean_run(tmp_path, "run-r1")
    res = read_journal(w.layout.journal)
    assert res.header is not None and res.is_clean_finished
    assert res.final_record is not None and res.torn_tail is False and res.corrupt_lines == 0
    rows = res.rows()
    assert len(rows) == 4 and [r.row_id for r in rows] == [1, 2, 3, 4]
    assert rows[0].values["A"] == -2.5
    assert len(res.samples()) == 8


def test_read_journal_torn_last_line_ignored_and_middle_corruption_bounded(tmp_path: Path) -> None:
    w = write_clean_run(tmp_path, "run-r2")
    raw = w.layout.journal.read_bytes()
    lines = raw.splitlines(keepends=True)
    torn = lines[:-3] + [lines[-2][: len(lines[-2]) // 2]]  # cut mid-line, no newline
    p_torn = tmp_path / "torn.jsonl"
    p_torn.write_bytes(b"".join(torn))
    res_t = read_journal(p_torn)
    assert res_t.torn_tail and res_t.header is not None
    assert not res_t.is_clean_finished and res_t.final_record is None
    assert [i.code for i in res_t.issues].count("journal.recovery.torn_tail") == 1
    assert res_t.last_valid_offset == sum(len(x) for x in lines[:-3])

    # Middle corruption (bad CRC line followed by valid lines) skipped with issue.
    mid = (
        lines[:3]
        + [b'{"v":1,"seq":999,"type":"row","run_ns":0,"wall_ns":0,"data":{},"crc":"deadbeef"}\n']
        + lines[3:]
    )
    p_mid = tmp_path / "mid.jsonl"
    p_mid.write_bytes(b"".join(mid))
    res_m = read_journal(p_mid, max_corrupt_records=5)
    assert res_m.corrupt_lines == 1 and not res_m.stopped_early
    assert "journal.recovery.corrupt_line" in [i.code for i in res_m.issues]
    assert res_m.is_clean_finished and len(res_m.rows()) == 4  # later valid records recovered

    res_stop = read_journal(p_mid, damage_policy="stop")
    assert res_stop.stopped_early and not res_stop.is_clean_finished
    with pytest.raises(ValueError):
        read_journal(p_mid, damage_policy="bogus")


def test_reader_rejects_oversize_lines_seq_gaps_and_max_bytes(tmp_path: Path) -> None:
    w = write_clean_run(tmp_path, "run-r3")
    lines = w.layout.journal.read_bytes().splitlines(keepends=True)
    header_bytes = lines[0]
    over_line = b"x" * 5000 + b"\n"
    p_over = tmp_path / "over.jsonl"
    p_over.write_bytes(header_bytes + over_line + b"".join(lines[1:]))
    res_o = read_journal(p_over, max_line_bytes=4096)
    assert "journal.recovery.line_too_large" in [i.code for i in res_o.issues]
    assert res_o.corrupt_lines >= 1

    # Sequence gap: drop lines 2 and 3 -> seq jumps.
    p_gap = tmp_path / "gap.jsonl"
    p_gap.write_bytes(lines[0] + b"".join(lines[3:]))
    res_g = read_journal(p_gap)
    assert "journal.recovery.seq_gap" in [i.code for i in res_g.issues]

    p_lim = tmp_path / "lim.jsonl"
    p_lim.write_bytes(header_bytes + b"".join(lines[1:]))
    res_l = read_journal(p_lim, max_read_bytes=len(header_bytes) + 50)
    assert res_l.stopped_early
    assert "journal.recovery.truncated_file" in [i.code for i in res_l.issues]


def test_header_invalid_and_corrupt_last_crc_treated_as_tail(tmp_path: Path) -> None:
    w = write_clean_run(tmp_path, "run-r4")
    lines = w.layout.journal.read_bytes().splitlines(keepends=True)
    bad_h = tmp_path / "badh.jsonl"
    bad_h.write_bytes(
        encode_record(JournalRecord(0, "event", 0, 0, {"x": 1})) + b"".join(lines[1:])
    )
    res = read_journal(bad_h)
    assert res.header is None and not res.is_clean_finished
    assert "journal.recovery.bad_header" in [i.code for i in res.issues]

    # Corrupt final line (no bytes after it) ignored as tail, earlier rows survive.
    corrupt_last = bytearray(lines[-1])
    corrupt_last[20] ^= 0xFF
    p_cl = tmp_path / "cl.jsonl"
    p_cl.write_bytes(b"".join(lines[:-1]) + bytes(corrupt_last))
    r2 = read_journal(p_cl)
    assert r2.torn_tail and r2.header is not None and not r2.is_clean_finished


def test_scanner_classification_recoverable_and_symlink_safety(tmp_path: Path) -> None:
    clean = write_clean_run(tmp_path, "run-clean")
    clock = FakeClock(20_000_000_000)
    crash_w = RunJournalWriter.create(
        tmp_path, header=make_header("run-crash", clock.ns, 1_700_000_010_000_000_000), clock=clock
    )
    crash_w.record_row(values={"A": 1.0}, t_mono_ns=clock.ns, row_id=1)
    assert crash_w.close(timeout_s=3.0)  # abrupt close without final record

    # Unrelated directory and non-run files ignored.
    (tmp_path / "unrelated").mkdir()
    (tmp_path / "plain.txt").write_text("x")
    # Symlink named like a run pointing outside data_root is never followed.
    outside = tmp_path.parent / f"outside-{tmp_path.name}"
    outside.mkdir(exist_ok=True)
    outside_journal = outside / JOURNAL_FILENAME
    outside_journal.write_bytes(clean.layout.journal.read_bytes())
    link = tmp_path / "run-link"
    try:
        link.symlink_to(outside, target_is_directory=True)
    except OSError:
        pass

    scanner = RecoveryScanner(tmp_path)
    rep = scanner.scan()
    by_id = {r.run_id: r for r in rep.runs}
    assert by_id["run-clean"].status is RunStatusClass.CLEAN
    assert by_id["run-clean"].outcome == "completed"
    assert by_id["run-crash"].status is RunStatusClass.INTERRUPTED
    assert by_id["run-crash"].header is not None and by_id["run-crash"].manifest_state == "running"
    assert "unrelated" not in by_id and "run-link" not in by_id
    recoverable = scanner.recoverable_runs()
    assert [r.run_id for r in recoverable] == ["run-crash"]
    rec = recoverable[0]
    assert rec.last_wall_ns > 0 and rec.records_count >= 1 and rec.journal_path.is_file()

    # Export a recovered run and round-trip CSV + journal.
    bundle = export_run(rec, delimiter=";", bom=True)
    assert bundle.row_count == 1 and bundle.clean_finished is False
    rows_csv = read_csv(bundle.rows_csv, delimiter=";", encoding="utf-8-sig")
    assert rows_csv[0][0] == "row" and rows_csv[0][1] == "t_s" and "A" in rows_csv[0]
    long_csv = read_csv(bundle.long_csv, delimiter=";", encoding="utf-8-sig")
    assert tuple(long_csv[0]) == LONG_CSV_HEADER
    meta = json.loads(bundle.run_json.read_text("utf-8-sig"))
    assert meta["header"]["run_id"] == "run-crash" and meta["alignment_method"] == "nearest"
    assert "dropped_samples" in meta and meta["clean_finished"] is False
    j2 = read_journal(bundle.journal_jsonl)
    assert j2.header is not None and len(j2.records) == rec.records_count
    assert bundle.experiment_json.is_file()

    # Export clean run: formula-safe headers/cells and per-value time columns.
    b2 = export_run("run-clean", data_root=tmp_path, include_value_times=True)
    rows2 = read_csv(b2.rows_csv)
    hdr = rows2[0]
    assert "A" in hdr and "t_A_s" in hdr and "'=evil" in hdr
    a_col = hdr.index("A")
    t_col = hdr.index("t_A_s")
    assert rows2[1][a_col] == "-2.5"
    assert rows2[1][t_col] != ""
    assert b2.row_count == 4 and b2.sample_count == 10
    # Refuse writing export into live run root itself.
    with pytest.raises(ValueError):
        export_run("run-clean", data_root=tmp_path, dest_dir=tmp_path / "run-clean")
    shutil.rmtree(outside, ignore_errors=True)


def test_export_missing_recording_csv_uses_journal_samples_and_corrupt_manifest_warns(
    tmp_path: Path,
) -> None:
    w = write_clean_run(tmp_path, "run-nocsv")
    w.layout.recording_csv.unlink()
    w.layout.manifest.write_text("{not json", encoding="utf-8")
    rep = RecoveryScanner(tmp_path).scan()
    s = next(r for r in rep.runs if r.run_id == "run-nocsv")
    assert s.status is RunStatusClass.CLEAN
    assert "journal.recovery.manifest_invalid" in [i.code for i in s.issues]
    b = export_run(s, bom=False)
    assert b.sample_count == 8  # journal sample records supply long layout fallback


def test_retention_rules_never_touch_active_or_interrupted_or_escape(tmp_path: Path) -> None:
    base_wall = 1_700_000_000_000_000_000
    # Three clean runs with ages 0d, 40d, 50d and one interrupted run.
    write_clean_run(tmp_path, "run-new", wall=base_wall, samples=1)
    write_clean_run(tmp_path, "run-mid", wall=base_wall - 46 * 86400 * 10**9, samples=1)
    write_clean_run(tmp_path, "run-old", wall=base_wall - 50 * 86400 * 10**9, samples=1)
    iclock = FakeClock()
    ir = RunJournalWriter.create(
        tmp_path, header=make_header("run-crash", 1, base_wall - 90 * 86400 * 10**9), clock=iclock
    )
    assert ir.close(timeout_s=3.0)
    # Symlink to external sentinel folder
    outside = tmp_path.parent / f"sentinel-{tmp_path.name}"
    outside.mkdir(exist_ok=True)
    (outside / "keep.txt").write_text("safe")
    link = tmp_path / "run-ext"
    try:
        link.symlink_to(outside, target_is_directory=True)
    except OSError:
        pass

    now = base_wall
    pol = RetentionPolicy(max_runs=5, max_age_s=45 * 86400.0, max_total_bytes=10**12)
    rep = enforce_retention(tmp_path, pol, now_wall_ns=now)
    assert "run-old" in rep.removed and not (tmp_path / "run-old").exists()
    assert not (tmp_path / "run-mid").exists()  # 46d > 45d age cap
    assert (tmp_path / "run-new").is_dir() and (tmp_path / "run-crash").is_dir()
    assert (outside / "keep.txt").is_file()
    assert rep.kept_complete == 1 and rep.removed_bytes > 0

    # Count cap = 1 and active protection: r_new active so count removes next oldest complete.
    write_clean_run(tmp_path, "run-newer", wall=base_wall + 1000, samples=1)
    write_clean_run(tmp_path, "run-newest", wall=base_wall + 2000, samples=1)
    pol2 = RetentionPolicy(max_runs=1, max_age_s=10**12, max_total_bytes=10**12)
    enforce_retention(tmp_path, pol2, active_run_ids={"run-newest"}, now_wall_ns=now)
    # Active run protected; count=1 keeps one non-active complete and removes older.
    assert (tmp_path / "run-newest").is_dir() and (tmp_path / "run-crash").is_dir()
    assert (tmp_path / "run-newer").is_dir() and not (tmp_path / "run-new").exists()

    # Byte cap removes remaining complete oldest first while protecting active + crash.
    pol3 = RetentionPolicy(max_runs=10, max_age_s=10**12, max_total_bytes=1)
    rep3 = enforce_retention(tmp_path, pol3, active_run_ids={"run-newest"}, now_wall_ns=now)
    assert (
        "run-newer" in rep3.removed
        and (tmp_path / "run-newest").is_dir()
        and (tmp_path / "run-crash").is_dir()
    )
    assert (tmp_path / "run-ext").is_symlink() or not (tmp_path / "run-ext").exists()
    if (tmp_path / "run-ext").is_symlink():
        assert (outside / "keep.txt").is_file()
        (tmp_path / "run-ext").unlink()
    shutil.rmtree(outside, ignore_errors=True)


def test_policy_validation_and_new_run_id_and_nonexistent_root(tmp_path: Path) -> None:
    for bad in (RetentionPolicy.__annotations__,):
        assert bad
    with pytest.raises(ValueError):
        RetentionPolicy(max_runs=-1)
    with pytest.raises(ValueError):
        RetentionPolicy(max_age_s=-1)
    with pytest.raises(ValueError):
        RetentionPolicy(max_total_bytes=-1)
    rid = new_run_id(1_700_000_000_000_000_000)
    assert rid.startswith("run-") and len(rid) < 128
    assert RecoveryScanner(tmp_path / "missing").scan().runs == ()
    rep = enforce_retention(tmp_path / "missing", now_wall_ns=0)
    assert rep.removed == ()
