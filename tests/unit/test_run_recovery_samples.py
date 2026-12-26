"""Reconcile independently flushed copies of the same measurements."""

import csv
import json
from pathlib import Path

from protobench.application.run_journal import RunJournalWriter
from protobench.application.run_journal_recovery import RecoveryScanner, export_run
from protobench.domain.program.journal import LONG_CSV_HEADER, JournalHeader, RunStatusClass


class _Clock:
    def monotonic_ns(self) -> int:
        return 1000


def _writer(root: Path) -> RunJournalWriter:
    header = JournalHeader("run", 1000, 1_700_000_000_000_000_000, {}, "c" * 64, {})
    return RunJournalWriter.create(root, header=header, clock=_Clock())


def test_restore_gap_and_tail_without_duplicating_shared_samples(tmp_path: Path) -> None:
    writer = _writer(tmp_path)
    for value in [1, 2, 2, 3, 4]:
        writer.record_sample(("run", "x"), 1000, float(value))
    assert writer.finish("success", extra={"csv_dropped_samples": 2})
    with writer.layout.recording_csv.open("w", encoding="utf-8", newline="") as stream:
        rows = csv.writer(stream)
        rows.writerow(LONG_CSV_HEADER)
        for value in [0, 1, 2, 3]:
            rows.writerow(["0", "x", str(value), "", "", "", "", "", ""])
    bundle = export_run(writer.run_dir)
    with bundle.long_csv.open(encoding="utf-8", newline="") as result:
        assert [float(row[2]) for row in list(csv.reader(result))[1:]] == [0, 1, 2, 2, 3, 4]
    assert bundle.sample_count == 6
    meta = json.loads(bundle.run_json.read_bytes())
    assert meta["recovery"]["samples_from_journal"] == 2
    assert meta["recovery"]["csv_dropped_samples"] == 2
    assert (
        meta["counts"]["dropped_samples"] == meta["dropped_samples"] == bundle.dropped_samples == 2
    )


def test_running_manifest_with_final_record_keeps_verdicts_but_needs_recovery(
    tmp_path: Path,
) -> None:
    writer = _writer(tmp_path)
    running = writer.layout.manifest.read_bytes()
    assert writer.finish("stopped", verdicts={"pump": "failed"})
    writer.layout.manifest.write_bytes(running)
    summary = RecoveryScanner(tmp_path).scan().runs[0]
    assert summary.status is RunStatusClass.INTERRUPTED
    for run in (summary, writer.run_dir):
        bundle = export_run(run)
        meta = json.loads(bundle.run_json.read_bytes())
        assert not bundle.clean_finished and not meta["clean_finished"]
        assert meta["recovery"]["interrupted"] is True
        assert meta["outcome"] == "stopped"
        assert meta["cleanup"] == {"pump": "failed"}
        assert meta["unsafe_roles"] == ["pump"]


def test_legacy_rows_match_without_context_but_present_units_must_agree(tmp_path: Path) -> None:
    writer = _writer(tmp_path)
    writer.record_sample(("run", "x"), 1000, 1.0, unit="A")
    writer.record_sample(("run", "x"), 1000, 2.0, unit="A")
    assert writer.finish("success")
    with writer.layout.recording_csv.open("w", encoding="utf-8", newline="") as stream:
        rows = csv.writer(stream)
        rows.writerow(LONG_CSV_HEADER)
        rows.writerow(["0.0", "x", "1.0", "V", "", "", "", "", ""])
        rows.writerow(["0.0", "x", "2.0", "", "", "", "", "", ""])
    bundle = export_run(writer.run_dir)
    with bundle.long_csv.open(encoding="utf-8", newline="") as result:
        assert [row[2:4] for row in list(csv.reader(result))[1:]] == [
            ["1.0", "V"],
            ["1.0", "A"],
            ["2.0", "A"],
        ]
    assert bundle.samples_from_journal == 1


def test_torn_last_receive_timestamp_recovers_exactly_one_complete_sample(tmp_path: Path) -> None:
    from protobench.infrastructure.run_recording import RunRecording

    writer = _writer(tmp_path)
    recording = RunRecording(writer.run_dir, clock=_Clock(), t0_mono_ns=1000)
    for index in (1, 2):
        ns = 1000 + 1_000_000_000 * index
        writer.record_sample(("run", "x"), ns, float(index), unit="V", t_rx_ns=ns)
        assert recording.record_sample(("run", "x"), ns, float(index), unit="V", t_rx_ns=ns)
    assert recording.close() and writer.close()
    path = writer.layout.recording_csv
    intact = path.read_bytes()
    assert intact.endswith(b",2.0\r\n")
    path.write_bytes(intact.rsplit(b",", 1)[0] + b",")
    bundle = export_run(writer.run_dir)
    assert bundle.long_csv.read_bytes() == intact
    assert bundle.sample_count == 2 and bundle.samples_from_journal == 1
    assert bundle.issues
    assert json.loads(bundle.run_json.read_bytes())["recovery"]["recording_truncated"]
