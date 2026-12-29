"""End-to-end lifecycle of a recorded run without a GUI or connected device."""

from __future__ import annotations

import csv
import os
import threading
import time
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from protobench.application.experiment_editor_run import ProgramRunController
from protobench.application.run_journal import RunJournalWriter
from protobench.application.run_journal_recovery import RecoveryScanner, export_run, read_journal
from protobench.domain.model.experiment import (
    LogStep,
    RecordStep,
    SampleBlock,
    SendSpec,
    SendStep,
    Series,
    SeriesSource,
    WaitStep,
)
from protobench.domain.program.journal import RunStatusClass, folder_layout
from protobench.domain.program.runner import HoldChoice, RunOutcome, RunState, SessionStateEvent
from protobench.domain.transport import TxStatus
from protobench.infrastructure.run_recording import RunRecording
from protobench.infrastructure.run_runtime import create_run_coordinator
from unit.test_w25_support import FakeClock, FakeHandle, FakeTimer, bindings_for, make_doc


def _until(check: Callable[[], bool]) -> None:
    end = time.monotonic() + 3
    while not check():
        assert time.monotonic() < end
        time.sleep(0.005)


def test_profiles_are_isolated_and_created_lazily(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("LOCALAPPDATA" if os.name == "nt" else "XDG_DATA_HOME", str(tmp_path))
    a = create_run_coordinator(tmp_path / "a.ini")
    b = create_run_coordinator(tmp_path / "b.ini")
    assert a.data_root != b.data_root
    assert a.data_root.parent == tmp_path / "ProtoBench" / "runs"
    assert a.data_root == create_run_coordinator(tmp_path / "other" / ".." / "a.ini").data_root
    assert not a.data_root.exists()


def test_recording_preserves_sample_metadata_and_stops_cleanly(tmp_path: Path) -> None:
    clock = FakeClock()
    timer = FakeTimer(clock)
    runs = create_run_coordinator(tmp_path / "settings", data_root=tmp_path)
    ctrl = ProgramRunController(clock, timer)
    doc = replace(
        make_doc(
            (
                SendStep(id="s", send=SendSpec(role="r1", command="read")),
                RecordStep(id="rec", series=("a", "twice")),
                WaitStep(id="w", duration_ms=600),
            )
        ),
        series=(
            Series(id="a", title="Abs", unit="A", source=SeriesSource("r1", "read", "A")),
            Series(id="twice", title="Double", unit="A", expression="r1.read.A * 2"),
        ),
    )
    handle = FakeHandle("s-r1")
    handles = {"s-r1": handle}
    job = runs.prepare(doc, bindings_for(), handles, clock=clock)
    _until(lambda: job.ready)
    assert job.problem is None and job.active
    assert job.run_dir.name == job.run_id
    assert ctrl.start(doc, bindings_for(), handles, recording=job)
    clock.now_ns += 20_000_000
    handle.txs[0].finish(TxStatus.ANSWERED, {"A": 0.5})
    timer.advance_to(clock.now_ns)
    assert ctrl.pause() and ctrl.resume()
    assert job.store.count((job.run_id, "a")) == 1
    assert job.store.count((job.run_id, "twice")) == 1
    assert ctrl.stop()
    timer.advance_to(clock.now_ns)
    assert ctrl.state is RunState.FINISHED and handle.release_calls == 1
    assert runs.wait(3) and not runs.active_ids and job.finished
    assert job.problem is None
    layout = folder_layout(job.run_dir)
    result = read_journal(layout.journal)
    assert result.is_clean_finished and result.header is not None
    assert result.header.t0_mono_ns == job.t0_mono_ns
    assert [r.type for r in result.records].count("final") == 1
    assert result.rows()[0].values["twice"] == 1.0
    with layout.recording_csv.open(encoding="utf-8-sig", newline="") as stream:
        rows = list(csv.reader(stream))
    assert len(rows) == 3
    assert rows[1][1:5] == ["a", "0.5", "A", "r1"]
    assert rows[1][7] and rows[1][8]
    assert rows[2][5:7] == ["1", "rec"]
    before = layout.journal.read_bytes()
    assert ctrl.start(
        make_doc((LogStep(id="l", message="test"),)), bindings_for(), handles, dry_run=True
    )
    assert layout.journal.read_bytes() == before


def test_open_and_finish_never_block_driver(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = FakeClock()
    ctrl = ProgramRunController(clock, FakeTimer(clock))
    doc = make_doc((LogStep(id="l", message="ok"),))
    handles = {"s-r1": FakeHandle("s-r1")}
    runs = create_run_coordinator(tmp_path / "settings", data_root=tmp_path)
    opening = threading.Event()
    finishing = threading.Event()
    gate = threading.Event()
    original_init = RunRecording.__init__
    original_end = RunJournalWriter.finish

    def slow_init(self: RunRecording, *args: Any, **kwargs: Any) -> None:
        opening.set()
        assert gate.wait(3)
        original_init(self, *args, **kwargs)

    def slow_end(self: RunJournalWriter, *args: Any, **kwargs: Any) -> bool:
        finishing.set()
        assert gate.wait(3)
        return original_end(self, *args, **kwargs)

    monkeypatch.setattr(RunRecording, "__init__", slow_init)
    monkeypatch.setattr(RunJournalWriter, "finish", slow_end)
    job = runs.prepare(doc, bindings_for(), handles, clock=clock)
    assert opening.wait(2) and not job.ready and job.run_id in runs.active_ids
    gate.set()
    _until(lambda: job.ready)
    gate.clear()
    assert ctrl.start(doc, bindings_for(), handles, recording=job)
    assert finishing.wait(2) and job.active and job.run_id in runs.active_ids
    runs.shutdown()
    assert not runs.wait(0)
    gate.set()
    assert runs.wait(3) and job.finished and job.problem is None
    assert read_journal(folder_layout(job.run_dir).journal).is_clean_finished


def test_cancel_or_preflight_error_removes_only_unstarted_files(tmp_path: Path) -> None:
    clock = FakeClock()
    ctrl = ProgramRunController(clock, FakeTimer(clock))
    doc = make_doc((WaitStep(id="invalid"),))
    handles = {"s-r1": FakeHandle("s-r1")}
    runs = create_run_coordinator(tmp_path / "settings", data_root=tmp_path)
    job = runs.prepare(doc, {}, handles, clock=clock)
    _until(lambda: job.ready)
    assert not ctrl.start(doc, {}, handles, recording=job)
    assert ctrl.preflight_issues
    assert runs.wait(3) and not job.run_dir.exists()
    job = runs.prepare(doc, bindings_for(), handles, clock=clock)
    _until(lambda: job.ready)
    other = job.run_dir / "operator.txt"
    other.write_text("keep")
    manifest = folder_layout(job.run_dir).manifest
    manifest.rename(job.run_dir / "original")
    manifest.write_text("replacement")
    job.cancel()
    assert runs.wait(3)
    assert other.read_text() == "keep"
    assert manifest.read_text() == "replacement"
    assert not folder_layout(job.run_dir).journal.exists()


def test_writer_open_failure_is_reported_without_start(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail(*args: Any, **kwargs: Any) -> None:
        raise OSError(28, "full")

    monkeypatch.setattr(RunRecording, "__init__", fail)
    runs = create_run_coordinator(tmp_path / "settings", data_root=tmp_path)
    job = runs.prepare(
        make_doc((WaitStep(id="w", duration_ms=20),)),
        bindings_for(),
        {"s-r1": FakeHandle("s-r1")},
        clock=FakeClock(),
    )
    assert runs.wait(3) and job.ready and job.finished
    assert job.problem is not None and job.problem.code == "journal.error.writer_failed"
    assert not job.run_dir.exists()


def test_force_release_leaves_interrupted_run_for_recovery(tmp_path: Path) -> None:
    clock = FakeClock()
    ctrl = ProgramRunController(clock, FakeTimer(clock))
    doc = make_doc((WaitStep(id="w", duration_ms=100),))
    handles = {"s-r1": FakeHandle("s-r1")}
    runs = create_run_coordinator(tmp_path / "settings", data_root=tmp_path)
    job = runs.prepare(doc, bindings_for(), handles, clock=clock)
    _until(lambda: job.ready)
    assert ctrl.start(doc, bindings_for(), handles, recording=job)
    ctrl.force_release_handles()
    assert runs.wait(3) and job.finished
    assert RecoveryScanner(tmp_path).scan().runs[0].status.value == "interrupted"


def test_csv_failure_requests_driver_stop_and_retains_recoverable_journal(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fail(*args: Any, **kwargs: Any) -> None:
        raise OSError(28, "full")

    monkeypatch.setattr(RunRecording, "_write_batch", fail)
    clock = FakeClock()
    timer = FakeTimer(clock)
    ctrl = ProgramRunController(clock, timer)
    doc = replace(
        make_doc(
            (
                SendStep(id="send", send=SendSpec(role="r1", command="read")),
                WaitStep(id="w", duration_ms=600),
            )
        ),
        series=(
            Series(id="s", title="S", unit="U", source=SeriesSource("r1", "read", "x")),
            Series(id="t", title="T", unit="U", source=SeriesSource("r1", "read", "y")),
        ),
    )
    handle = FakeHandle("s-r1")
    handles = {"s-r1": handle}
    runs = create_run_coordinator(tmp_path / "settings", data_root=tmp_path)
    job = runs.prepare(doc, bindings_for(), handles, clock=clock)
    _until(lambda: job.ready)
    assert ctrl.start(doc, bindings_for(), handles, recording=job)
    handle.txs[0].finish(TxStatus.ANSWERED, {"x": 1.5, "y": 2.5})
    ctrl.service.pump()
    _until(lambda: job.problem is not None)
    assert not ctrl.done

    def stopped() -> bool:
        timer.advance_to(clock.now_ns)
        return ctrl.state is RunState.FINISHED

    _until(stopped)
    assert runs.wait(3) and handle.release_calls == 1
    assert RecoveryScanner(tmp_path).scan().runs[0].status.value == "interrupted"
    layout = folder_layout(job.run_dir)
    assert len(layout.recording_csv.read_text("utf-8-sig").splitlines()) == 1
    samples = [
        (entry.data["series"], entry.data["value"])
        for entry in read_journal(layout.journal).records
        if entry.type == "sample"
    ]
    assert samples == [("s", 1.5), ("t", 2.5)]
    bundle = export_run(job.run_dir)
    with bundle.long_csv.open(encoding="utf-8-sig", newline="") as stream:
        rows = list(csv.reader(stream))
    assert [(row[1], float(row[2])) for row in rows[1:]] == samples


def test_changed_document_is_never_attached_to_another_snapshot(tmp_path: Path) -> None:
    clock = FakeClock()
    ctrl = ProgramRunController(clock, FakeTimer(clock))
    doc = make_doc((WaitStep(id="w", duration_ms=500),))
    handles = {"s-r1": FakeHandle("s-r1")}
    runs = create_run_coordinator(tmp_path / "settings", data_root=tmp_path)
    job = runs.prepare(doc, bindings_for(), handles, clock=clock)
    _until(lambda: job.ready)
    assert not ctrl.start(replace(doc, name="Changed"), bindings_for(), handles, recording=job)
    assert ctrl.preflight_issues[0].code == "programs.recording.stale"
    assert runs.wait(3) and not job.run_dir.exists()


@pytest.mark.parametrize(
    ("sent", "received", "expected_tx", "expected_rx"),
    [
        (10_000_000, 35_000_000, 10_000_000, 35_000_000),
        (None, 35_000_000, 0, 35_000_000),
        (10_000_000, None, 10_000_000, 90_000_000),
        (True, -1, 0, 90_000_000),
    ],
)
def test_delayed_callback_records_channel_times(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    sent: int | None,
    received: int | None,
    expected_tx: int,
    expected_rx: int,
) -> None:
    clock = FakeClock()
    timer = FakeTimer(clock)
    ctrl = ProgramRunController(clock, timer)
    doc = replace(
        make_doc((SendStep(id="send", send=SendSpec(role="r1", command="read")),)),
        series=(Series(id="s", title="S", unit="U", source=SeriesSource("r1", "read", "x")),),
    )
    handle = FakeHandle("s-r1")
    handles = {"s-r1": handle}
    runs = create_run_coordinator(tmp_path / "settings", data_root=tmp_path)
    job = runs.prepare(doc, bindings_for(), handles, clock=clock)
    _until(lambda: job.ready)
    assert ctrl.start(doc, bindings_for(), handles, recording=job)
    tx = handle.txs[0]
    monkeypatch.setattr(tx, "sent_at_ns", sent, raising=False)
    monkeypatch.setattr(tx, "received_at_ns", received, raising=False)
    clock.now_ns = 90_000_000
    tx.finish(TxStatus.ANSWERED, {"x": 1.5})
    timer.advance_to(clock.now_ns)
    assert runs.wait(3) and job.problem is None
    layout = folder_layout(job.run_dir)
    records = read_journal(layout.journal).records
    for kind in ("tx", "sample"):
        record = next(item for item in records if item.type == kind)
        assert record.data["t_tx_ns"] == expected_tx
        assert record.data["t_rx_ns"] == record.run_ns == expected_rx
    assert job.store.slice((job.run_id, "s")).points == ((expected_rx, 1.5),)
    with layout.recording_csv.open(encoding="utf-8-sig", newline="") as stream:
        _, row = csv.reader(stream)
    assert float(row[0]) == float(row[8]) == expected_rx / 1e9
    assert float(row[7]) == expected_tx / 1e9


@pytest.mark.parametrize("queued", [True, False])
@pytest.mark.parametrize("fault", ["timeout", "disconnect"])
def test_retry_records_only_the_new_answer_after_a_late_reply(
    tmp_path: Path, fault: str, queued: bool
) -> None:
    clock = FakeClock()
    timer = FakeTimer(clock)
    ctrl = ProgramRunController(clock, timer)
    runs = create_run_coordinator(tmp_path / "settings", data_root=tmp_path)
    doc = replace(
        make_doc(
            (
                SendStep(id="send", send=SendSpec("r1", "read", timeout_ms=20)),
                RecordStep(id="save", series=("level", "signal")),
            )
        ),
        series=(
            Series("level", source=SeriesSource("r1", "read", "x")),
            Series("signal", source=SeriesSource("r1", "read", "packet", SampleBlock(1, 2))),
        ),
    )
    handle = FakeHandle("s-r1")
    handles = {handle.session_id: handle}
    job = runs.prepare(doc, bindings_for(), handles, clock=clock)
    try:
        _until(lambda: job.ready)
        assert ctrl.start(doc, bindings_for(), handles, recording=job)
        old = handle.txs[0]
        stale: dict[str, int | bytes] = {"x": 7, "packet": b"2,9,8"}
        if queued:
            old.finish(TxStatus.ANSWERED, stale)
        if fault == "timeout":
            timer.advance_to(20_000_000)
        else:
            ctrl.service.on_event(SessionStateEvent(handle.session_id, "failed", clock.now_ns))
            ctrl.service.on_event(SessionStateEvent(handle.session_id, "open", clock.now_ns))
        held = ctrl.state
        assert held is RunState.HOLD and ctrl.hold_decision(HoldChoice.RETRY)
        _, retry = handle.txs
        if not queued:
            old.finish(TxStatus.ANSWERED, stale)
        timer.advance_to(clock.now_ns)
        assert ctrl.state is RunState.RUNNING
        retry.finish(TxStatus.ANSWERED, {"x": 1, "packet": b"2,3,2"})
        timer.advance_to(clock.now_ns)
        assert ctrl.outcome is RunOutcome.COMPLETED and runs.wait(3)
    finally:
        runs.shutdown()
        assert runs.wait(3)

    assert job.problem is None and handle.release_calls == 1
    (run,) = RecoveryScanner(tmp_path).scan().runs
    assert run.status is RunStatusClass.CLEAN and run.outcome == "completed"
    journal = read_journal(run.journal_path)
    assert journal.rows()[0].values == {"level": 1, "signal": 3}
    transactions = [r.data for r in journal.records if r.type == "tx"]
    assert [t["tx_id"] for t in transactions] == [old.tx_id, retry.tx_id]
    assert transactions[1]["values"] == {"x": 1, "packet": b"2,3,2".hex()}
    samples = [(r.data["series"], r.data["value"]) for r in journal.samples()]
    assert samples == [("level", 1), ("signal", 2), ("signal", 3)]
    if not queued:
        assert old.cancel_calls == 1
    assert job.store.count((job.run_id, "level")) == 1
    assert [v for _, v in job.store.slice((job.run_id, "signal")).points] == [2, 3]
    bundle = export_run(run)
    with bundle.long_csv.open(encoding="utf-8-sig", newline="") as stream:
        assert [(r[1], float(r[2])) for r in list(csv.reader(stream))[1:]] == samples
    assert bundle.sample_count == 3 and bundle.samples_from_journal == 0
