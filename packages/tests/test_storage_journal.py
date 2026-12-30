"""Independent run storage, durable prefixes and cross-process writers."""

from __future__ import annotations

import os
import subprocess
import sys
import unittest
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from protobench_storage.atomic import atomic_write_bytes
from protobench_storage.journal import (
    MAX_DATA_FIELDS,
    JournalHeader,
    JournalRecord,
    RunStatusClass,
    encode_record,
    experiment_digest,
)
from protobench_storage.journal_writer import RunJournalWriter
from protobench_storage.locks import LockConflict, directory_writer
from protobench_storage.recording import RunRecording
from protobench_storage.recovery import RecoveryScanner, export_run, read_journal


class Clock:
    def monotonic_ns(self) -> int:
        return 1_000_000_000


class StorageTests(unittest.TestCase):
    def setUp(self) -> None:
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        snapshot = {"id": "temperature"}
        self.header = JournalHeader(
            "run-1", Clock().monotonic_ns(), 123, snapshot, experiment_digest(snapshot), {}
        )

    def test_clean_run_has_one_writer_and_durable_final_record(self) -> None:
        writer = RunJournalWriter.create(self.root, header=self.header, clock=Clock())
        self.addCleanup(writer.close)
        with self.assertRaises(FileExistsError):
            RunJournalWriter.create(self.root, header=self.header, clock=Clock())
        self.assertEqual(writer.record_row(values={"temp": 21.25}), 1)
        self.assertTrue(writer.finish("done"))
        (run,) = RecoveryScanner(self.root).scan().runs
        self.assertIs(run.status, RunStatusClass.CLEAN)
        self.assertEqual(run.header, self.header)
        self.assertEqual(read_journal(run.journal_path).rows()[0].values, {"temp": 21.25})

    def test_refused_events_leave_the_next_sequence_available(self) -> None:
        writer = RunJournalWriter.create(self.root, header=self.header, clock=Clock())
        self.addCleanup(writer.close)
        fields = {f"v{i}": i for i in range(MAX_DATA_FIELDS)}
        for kind in ("reading.raw", "header", "A", "2nd", "x" * 33, "name\n", ""):
            with self.subTest(kind=kind):
                self.assertEqual(writer.record_event(kind), -1)
        self.assertEqual(writer.record_event("sensor", {**fields, "overflow": 1}), -1)
        self.assertEqual(writer.record_event("sensor", fields), 1)
        self.assertEqual(writer.record_event("a" + "_1" * 15 + "z", flush=True), 2)
        self.assertTrue(writer.wait_for_durable(2))
        self.assertTrue(writer.finish("done"))
        result = read_journal(writer.layout.journal)
        self.assertEqual(result.issues, ())
        self.assertEqual([r.seq for r in result.records], [1, 2, 3])
        self.assertEqual(result.records[0].data, fields)
        self.assertEqual(writer.stats.dropped_events, 8)

    def test_timestamp_limits_and_fault_budget_are_checked_before_acceptance(self) -> None:
        wall = 1 << 63
        writer = RunJournalWriter.create(
            self.root,
            header=self.header,
            clock=Clock(),
            wall_clock_ns=lambda: wall,
            fault_limit_per_window=1,
        )
        self.addCleanup(writer.close)
        for run_ns in (True, False, 1 << 62, -(1 << 62)):
            with self.subTest(run_ns=run_ns):
                self.assertEqual(writer.record_event("event", run_ns=run_ns), -1)
        self.assertEqual(writer.record_event("sensor", t_mono_ns=True), -1)
        wall += 1
        self.assertEqual(writer.record_event("fault", {"code": "retry"}), -1)
        wall -= 1
        self.assertEqual(writer.record_event("fault", {"code": "retry"}), 1)
        self.assertEqual(writer.stats.rate_limited_faults, 0)
        self.assertEqual(writer.record_event("sensor", run_ns=(1 << 62) - 1), 2)
        wall = -(1 << 63)
        self.assertEqual(writer.record_event("sensor", run_ns=1 - (1 << 62)), 3)
        wall -= 1
        self.assertEqual(writer.record_event("sensor"), -1)
        self.assertTrue(writer.close())
        result = read_journal(writer.layout.journal)
        self.assertEqual(result.issues, ())
        self.assertEqual([r.seq for r in result.records], [1, 2, 3])

    def test_encoder_checks_sequence_bounds_before_emitting_bytes(self) -> None:
        for seq in (-1, True, 1 << 62):
            with self.subTest(seq=seq), self.assertRaises(ValueError):
                encode_record(JournalRecord(seq, "event", 0, 0))

    def test_invalid_clock_anchor_cannot_start_an_unreadable_run(self) -> None:
        with self.assertRaises(ValueError):
            writer = RunJournalWriter.create(
                self.root, header=replace(self.header, t0_mono_ns=1 << 62), clock=Clock()
            )
            writer.close()
        self.assertFalse((self.root / self.header.run_id).exists())

    def test_interrupted_run_exports_only_complete_records(self) -> None:
        writer = RunJournalWriter.create(self.root, header=self.header, clock=Clock())
        self.addCleanup(writer.close)
        seq = writer.record_sample(("run-1", "temp"), 1_125_000_000, 21.25, unit="C")
        self.assertTrue(writer.wait_for_durable(seq))
        writer.close()
        journal = writer.layout.journal
        prefix = journal.read_bytes()
        torn = prefix + b'{"seq":2,"data":'
        journal.write_bytes(torn)
        (run,) = RecoveryScanner(self.root).recoverable_runs()
        self.assertTrue(run.torn_tail)
        bundle = export_run(run)
        self.assertEqual(bundle.sample_count, 1)
        self.assertIn("21.25", bundle.long_csv.read_text("utf-8"))
        self.assertEqual(bundle.journal_jsonl.read_bytes(), prefix)
        self.assertEqual(journal.read_bytes(), torn)

    def test_recording_and_journal_share_one_copy_of_each_sample(self) -> None:
        writer = RunJournalWriter.create(self.root, header=self.header, clock=Clock())
        self.addCleanup(writer.close)
        recorder = RunRecording(writer.run_dir, clock=Clock())
        self.addCleanup(recorder.close)
        key = (writer.run_id, "temp")
        first = self.header.t0_mono_ns + 1_000_000_000
        self.assertTrue(recorder.record_sample(key, first, 20.5, unit="C"))
        self.assertTrue(recorder.close())
        self.assertEqual(writer.record_sample(key, first, 20.5, unit="C"), 1)
        self.assertEqual(writer.record_sample(key, first + 100, 21.5, unit="C"), 2)
        self.assertTrue(writer.close())
        bundle = export_run(writer.run_dir)
        self.assertEqual((bundle.sample_count, bundle.samples_from_journal), (2, 1))

    def test_guard_is_reused_and_never_a_backup(self) -> None:
        guard = self.root / "backups" / ".protobench-writer.guard"
        with directory_writer(self.root):
            identity = guard.stat()
        with directory_writer(self.root):
            self.assertTrue(os.path.samestat(identity, guard.stat()))
        self.assertEqual(guard.stat().st_size, 0)
        self.assertFalse(list(guard.parent.glob("*.bak")))

    def test_guard_rejects_a_hard_link_to_an_existing_document(self) -> None:
        backups = self.root / "backups"
        backups.mkdir()
        path = self.root / "meter.json"
        path.write_bytes(b"untouched")
        guard = backups / ".protobench-writer.guard"
        guard.hardlink_to(path)
        with self.assertRaises(OSError), directory_writer(self.root):
            self.fail("locked a document")
        self.assertEqual(path.read_bytes(), b"untouched")

    def test_failed_replace_preserves_existing_file_and_removes_temp(self) -> None:
        path = self.root / "example.json"
        atomic_write_bytes(path, b"old")
        with patch("os.replace", side_effect=OSError), self.assertRaises(OSError):
            atomic_write_bytes(path, b"new")
        self.assertEqual(path.read_bytes(), b"old")
        self.assertEqual(list(self.root.iterdir()), [path])

    def test_stale_desktop_marker_is_left_to_the_desktop(self) -> None:
        backups = self.root / "backups"
        backups.mkdir()
        marker = backups / ".protobench-writer.lock"
        marker.write_bytes(b"desktop")
        with self.assertRaises(LockConflict), directory_writer(self.root):
            self.fail("unexpected acquisition")
        self.assertEqual(marker.read_bytes(), b"desktop")

    def test_failure_after_final_record_does_not_mark_run_clean(self) -> None:
        writer = RunJournalWriter.create(self.root, header=self.header, clock=Clock())
        self.addCleanup(writer.close)
        with patch("os.replace", side_effect=OSError):
            self.assertFalse(writer.finish("done"))
        (run,) = RecoveryScanner(self.root).recoverable_runs()
        self.assertEqual(run.manifest_state, "running")
        self.assertIsNotNone(read_journal(run.journal_path).final_record)

    def test_directory_lock_handles_contention_and_abrupt_exit(self) -> None:
        child = """
import os
import sys
from pathlib import Path
from protobench_storage.locks import LockConflict, directory_writer
try:
    with directory_writer(Path(sys.argv[1])):
        os._exit(0)
except LockConflict:
    os._exit(23)
"""

        def attempt() -> int:
            return subprocess.run(
                [sys.executable, "-B", "-c", child, str(self.root)],
                env={**os.environ, "PYTHONPATH": os.pathsep.join(sys.path)},
                timeout=15,
                check=False,
            ).returncode

        with directory_writer(self.root):
            with self.assertRaises(LockConflict), directory_writer(self.root):
                self.fail("two local writers")
            self.assertEqual(attempt(), 23)
        self.assertEqual(attempt(), 0)
        with directory_writer(self.root):
            self.assertTrue((self.root / "backups").is_dir())


if __name__ == "__main__":
    unittest.main()
