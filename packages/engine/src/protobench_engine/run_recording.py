"""Coordinate storage and driver ownership over the lifetime of a recorded run."""

from __future__ import annotations

import os
import threading
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Protocol

from protobench_engine.program_ports import Clock, SessionHandle, Timer
from protobench_engine.run_journal import (
    JournaledProgramService,
    SampleRecorder,
    header_from_snapshots,
    snapshot_bindings,
)
from protobench_engine.series_store import SeriesStore
from protobench_storage.experiment import ExperimentDocument
from protobench_storage.journal import BindingSnapshot
from protobench_storage.journal_writer import RunJournalWriter, error_errno, new_run_id
from protobench_engine.runner import Action, Done, RunOutcome
from protobench_core.validation import Issue, issue


class RecordingStats(Protocol):
    @property
    def error(self) -> str | None: ...

    @property
    def samples_dropped(self) -> int: ...


class RecordingWriter(SampleRecorder, Protocol):
    @property
    def stats(self) -> RecordingStats: ...

    @property
    def is_alive(self) -> bool: ...

    def close(self, timeout_s: float = 5.0) -> bool: ...


type RecordingFactory = Callable[[Path, Clock, int], RecordingWriter]


def _snapshot(
    document: ExperimentDocument,
    bindings: Mapping[str, str],
    handles: Mapping[str, SessionHandle],
) -> dict[str, BindingSnapshot]:
    # A session identifier is sufficient. Device titles may contain private user input.
    return snapshot_bindings(document, bindings, handles, {sid: sid for sid in bindings.values()})


class RunRecordingJob:
    """One driver-owned run with a worker for opening and draining both writers."""

    def __init__(
        self,
        root: Path,
        document: ExperimentDocument,
        bindings: Mapping[str, BindingSnapshot],
        clock: Clock,
    ) -> None:
        self.run_id = new_run_id()
        self.run_dir = root / self.run_id
        self.store = SeriesStore()
        self._document = document
        self._bindings = bindings
        self._clock = clock
        self._journal: RunJournalWriter | None = None
        self._writer: RecordingWriter | None = None
        self._problem: Issue | None = None
        self._incomplete: Issue | None = None
        self._ready = threading.Event()
        self._closing = threading.Event()
        self._finished = threading.Event()
        self._attached = False
        self._done: Done | None = None

    @property
    def t0_mono_ns(self) -> int:
        return self._journal.header.t0_mono_ns if self._journal is not None else 0

    @property
    def ready(self) -> bool:
        return self._ready.is_set()

    @property
    def active(self) -> bool:
        return not self.finished

    @property
    def finished(self) -> bool:
        return self._finished.is_set()

    @property
    def problem(self) -> Issue | None:
        if self._problem is not None:
            return self._problem
        if (self._journal and self._journal.stats.error) or (
            self._writer and self._writer.stats.error
        ):
            return issue("journal.error.writer_failed", errno=0)
        return self._incomplete if self.finished else None

    def cancel(self) -> None:
        """Discard a provisional run or leave an attached run interrupted for recovery."""
        self._closing.set()

    def reject(self) -> None:
        """The service refused to start. No experiment was run."""
        self._attached = False
        self.cancel()

    def attach(
        self,
        document: ExperimentDocument,
        bindings: Mapping[str, str],
        handles: Mapping[str, SessionHandle],
        timer: Timer,
        listener: Callable[[Action], None],
    ) -> JournaledProgramService | None:
        """Bind only the prepared document and sessions, on the driver thread."""
        if self._attached:
            return None
        if (
            not self.ready
            or self._closing.is_set()
            or self.problem is not None
            or self._journal is None
            or self._writer is None
            or self._document != document
            or self._bindings != _snapshot(document, bindings, handles)
        ):
            self.cancel()
            return None

        def on_action(action: Action) -> None:
            if isinstance(action, Done) and not self._closing.is_set():
                if action.outcome is RunOutcome.COMPLETED:
                    missing = service.incomplete_window()
                    if missing is not None:
                        name, actual, expected = missing
                        self._incomplete = issue(
                            "journal.error.incomplete_series",
                            series=name,
                            actual=actual,
                            expected=expected,
                        )
                        if self._journal is not None:
                            self._journal.record_event(
                                "event",
                                {
                                    "code": "journal.error.incomplete_series",
                                    "series": name,
                                    "actual": actual,
                                    "expected": expected,
                                },
                            )
                self._done = action
                self._closing.set()
            listener(action)

        service = JournaledProgramService(
            self._clock,
            timer,
            self._journal,
            series_store=self.store,
            recorder=self._writer,
            listener=on_action,
            close_journal_on_done=False,
        )
        self._attached = True
        return service

    @staticmethod
    def _discard(
        folder: Path, created: os.stat_result, files: Mapping[Path, os.stat_result]
    ) -> None:
        """Remove only our own provisional files, never a replaced file or directory."""
        if not os.path.samestat(created, folder.lstat()):
            return
        for path, original in files.items():
            try:
                if os.path.samestat(original, path.lstat()):
                    path.unlink()
            except FileNotFoundError:
                continue
        if not any(folder.iterdir()):
            folder.rmdir()

    def _drain(self, journal: RunJournalWriter) -> None:
        writer = self._writer
        try:
            if writer is not None:
                writer.set_error_handler(None)
                if not writer.close():
                    self._problem = issue("journal.error.writer_failed", errno=0)
                while writer.is_alive:
                    writer.close()
            journal.set_error_handler(None)
            done = self._done
            if done is not None and writer is not None and self.problem is None:
                if not journal.finish(
                    done.outcome.value,
                    verdicts=done.verdicts,
                    error_code=done.error.code if done.error else "",
                    extra={"csv_dropped_samples": writer.stats.samples_dropped},
                    at_ns=done.at_ns,
                ):
                    self._problem = issue("journal.error.writer_failed", errno=0)
        finally:
            while journal.is_alive:
                journal.close()

    def run(self, factory: RecordingFactory) -> None:
        """Worker thread only. Publish readiness after both file headers are durable."""
        try:
            header = header_from_snapshots(
                self.run_id, self._document, self._bindings, clock=self._clock
            )
            if self._closing.is_set():
                return
            journal = RunJournalWriter.create(self.run_dir.parent, header=header, clock=self._clock)
            self._journal = journal
            created: os.stat_result | None = None
            files: dict[Path, os.stat_result] = {}
            try:
                created = journal.run_dir.lstat()
                layout = journal.layout
                for path in (layout.journal, layout.manifest):
                    files[path] = path.lstat()
                self._writer = factory(journal.run_dir, self._clock, header.t0_mono_ns)
                for path in (layout.recording_csv, layout.raw_capture):
                    files[path] = path.lstat()
                self._ready.set()
                self._closing.wait()
            finally:
                self._drain(journal)
                if not self._attached and created is not None:
                    self._discard(journal.run_dir, created, files)
        except Exception as exc:
            self._problem = issue("journal.error.writer_failed", errno=error_errno(exc))
        finally:
            self._finished.set()
            self._ready.set()


class RunCoordinator:
    """Profile-scoped registry. Recovery skips registered folders until drain completes."""

    def __init__(self, data_root: Path, factory: RecordingFactory) -> None:
        self.data_root = data_root
        self._factory = factory
        self._jobs: dict[str, RunRecordingJob] = {}
        self._condition = threading.Condition()
        self._shutdown = False

    @property
    def active_ids(self) -> frozenset[str]:
        with self._condition:
            return frozenset(self._jobs)

    def prepare(
        self,
        document: ExperimentDocument,
        bindings: Mapping[str, str],
        handles: Mapping[str, SessionHandle],
        *,
        clock: Clock,
    ) -> RunRecordingJob:
        job = RunRecordingJob(
            self.data_root, document, _snapshot(document, bindings, handles), clock
        )
        with self._condition:
            if self._shutdown:
                raise RuntimeError("Run coordinator is closed")
            self._jobs[job.run_id] = job
            try:
                threading.Thread(
                    target=self._run, args=(job,), name="run-storage", daemon=True
                ).start()
            except RuntimeError:
                del self._jobs[job.run_id]
                raise
        return job

    def _run(self, job: RunRecordingJob) -> None:
        try:
            job.run(self._factory)
        finally:
            with self._condition:
                del self._jobs[job.run_id]
                self._condition.notify_all()

    def shutdown(self) -> None:
        """After driver cleanup, stop pending preparations and interrupt unfinished runs."""
        with self._condition:
            self._shutdown = True
            for job in self._jobs.values():
                job.cancel()

    def wait(self, timeout_s: float) -> bool:
        with self._condition:
            return self._condition.wait_for(lambda: not self._jobs, timeout=timeout_s)
