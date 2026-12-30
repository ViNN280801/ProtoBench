"""Targeted edge-branch coverage tests for W29 modules (unit only, fast)."""

from __future__ import annotations

import json
import shutil
import sys
import threading
import os
from collections import deque
from enum import Enum
from pathlib import Path
from types import SimpleNamespace
from collections.abc import Callable, Iterator
from typing import Any, Mapping, cast

import pytest
from support import needs_symlinks

import protobench_storage.recovery as rec_mod
from protobench.application.ports import SessionHandle, TimerHandle, TransactionHandle
from protobench.application.programs import ProgramService
from protobench_engine.run_journal import _JournaledTransactionHandle, _SendHint
from protobench.application.run_journal import (
    JournaledProgramService,
    RunJournalWriter,
    atomic_write_bytes,
    build_header,
    format_journal_issue,
    fsync_directory,
)
from protobench.application.run_journal_recovery import (
    JournalReadResult,
    RecoveryScanner,
    export_run,
    read_journal,
)
from protobench.application.series_store import SeriesStore
from protobench.domain.model.experiment import (
    ExperimentDocument,
    ProtocolRef,
    Role,
    SendSpec,
    SendStep,
    Series,
    SeriesSource,
)
from protobench.domain.program.journal import (
    MAX_DATA_FIELDS,
    RunStatusClass,
    BindingSnapshot,
    JournalHeader,
    JournalLineError,
    JournalRecord,
    RowRecord,
    SeriesMeta,
    decode_record_line,
    encode_record,
    format_csv_number,
    format_csv_seconds,
    json_safe,
    resolve_run_dir,
)
from protobench.domain.program.runner import (
    JournalEntry,
    PauseCommand,
    RunState,
    TimerEvent,
)
from protobench.domain.transport import TxStatus
from protobench.domain.expr import Value
from protobench.domain.model.protocol import Overrides
from protobench.domain.validation import issue
from protobench.infrastructure.run_recording import (
    RetentionPolicy,
    RunRecording,
    enforce_retention,
)


class ClockStub:
    def __init__(self, ns: int = 1_000_000_000) -> None:
        self.ns = ns

    def monotonic_ns(self) -> int:
        return self.ns


def hdr(run_id: str = "run-edge", snapshot: dict[str, object] | None = None) -> JournalHeader:
    return JournalHeader(
        run_id=run_id,
        t0_mono_ns=1_000_000_000,
        started_wall_ns=1_700_000_000_000_000_000,
        experiment_snapshot=snapshot or {"id": "e"},
        experiment_digest="a" * 64,
        bindings={},
    )


def test_domain_extra_branches(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    r = JournalRecord(1, "event", 0, 0)
    assert r.data == {}  # default_factory=_empty_data
    assert format_csv_number(object()) == ""
    assert format_csv_seconds(0) == "0.0"

    class PlainEnum(Enum):
        V = 3

    obj = {
        "e": PlainEnum.V,
        7: "non-str-key",
        "deep": object(),
        "many": {f"k{i}": i for i in range(4200)},
    }
    safe = json_safe(obj)
    assert isinstance(safe, dict)
    assert safe["e"] == 3 and "7" in safe and len(safe["many"]) == 4096
    assert isinstance(safe["deep"], str)

    # resolve_run_dir containment branch when resolved parent differs.
    orig_resolve = Path.resolve

    def fake_resolve(self: Path, strict: bool = False) -> Path:
        if self.name == "run-weird":
            return tmp_path / "outside" / "run-weird"
        return orig_resolve(self, strict)

    monkeypatch.setattr(Path, "resolve", fake_resolve)
    with pytest.raises(ValueError, match="path_escape"):
        resolve_run_dir(tmp_path, "run-weird")
    monkeypatch.setattr(Path, "resolve", orig_resolve)

    # decode_record_line envelope validation branches.
    def env(**kw: object) -> bytes:
        base: dict[str, object] = {
            "v": 1,
            "seq": 1,
            "type": "row",
            "run_ns": 0,
            "wall_ns": 0,
            "data": {},
            "crc": "00000000",
        }
        base.update(kw)
        return (json.dumps(base) + "\n").encode()

    for bad in (
        b'{"seq":1}\n',
        env(seq=-1),
        env(run_ns=True),
        env(wall_ns="x"),
        env(type=5),
        env(data=[1]),
        env(data={f"k{i}": 1 for i in range(MAX_DATA_FIELDS + 1)}),
        env(crc=123),
        env(crc="GGGGGGGG"),
        b'{"v":1,"seq":1,"type":"row","run_ns":0,"wall_ns":0,"data":{"x":1e400},"crc":"00000000"}\n',
    ):
        with pytest.raises(JournalLineError):
            decode_record_line(bad)


def test_domain_from_data_invalid_variants() -> None:
    assert BindingSnapshot.from_data(5) is None
    assert BindingSnapshot.from_data({"session_id": "s", "protocol": {"id": 1}}) is None
    assert SeriesMeta.from_data(None) is None
    assert SeriesMeta.from_data({"id": ""}) is None
    assert SeriesMeta.from_data({"id": "a", "unit": 3}) is None
    assert SeriesMeta.from_data({"id": "a", "source": {"role": 1}}) is None

    base: dict[str, object] = hdr().to_data()
    muts1: list[dict[str, object]] = [
        {"t0_mono_ns": "bad"},
        {"experiment": {"snapshot": [], "digest": "a"}},
        {"experiment": {"snapshot": {}, "digest": 5}},
        {"clock": 5},
        {"bindings": []},
        {"series": "bad"},
        {"series": [{"id": 1}]},
        {"alignment_method": 7},
        {"time_scale": True},
        {"time_scale": 0},
        {"time_scale": float("nan")},
        {"run_id": ""},
    ]
    for mut in muts1:
        d: dict[str, object] = dict(base)
        d.update(mut)
        assert JournalHeader.from_data(d) is None

    rbase = RowRecord(1, 10, 20, "s", {"a": 1.0}, {"a": 20}).to_data()
    assert RowRecord.from_data(123) is None
    muts2: list[dict[str, object]] = [
        {"row_id": 0},
        {"step_id": 1},
        {"values": []},
        {"values": {"a": True}},
        {"values": {"a": "x"}},
        {"value_times_ns": []},
        {"value_times_ns": {"a": "x"}},
        {"t_mono_ns": None},
    ]
    for mut in muts2:
        d2: dict[str, object] = dict(rbase)
        d2.update(mut)
        assert RowRecord.from_data(d2) is None


def test_series_store_remaining_branches() -> None:
    store = SeriesStore(max_points_per_series=30, chunk_size=3)
    key = ("s", "n")
    assert store.cursor(key) == 0 and store.cursor(key) == 0
    assert not store.append(("", "bad"), 1, 1.0)
    for i in range(12):
        store.append(key, i, float(i))
    assert store.cursor(key) == 12
    s = store.slice(key, 0, limit=2)  # stops inside first chunk -> loop break branch
    assert len(s.points) == 2 and s.next_cursor == 2
    s2 = store.slice(key, 0, limit=3)  # ends exactly on chunk boundary -> loop break
    assert len(s2.points) == 3


def test_fsync_close_error_and_atomic_replace_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(os, "open", lambda *a, **k: 99999)
    monkeypatch.setattr(os, "fsync", lambda fd: None)

    def bad_close(fd: int) -> None:
        raise OSError("close fail")

    monkeypatch.setattr(os, "close", bad_close)
    fsync_directory(tmp_path, "linux")
    monkeypatch.undo()

    target = tmp_path / "x.json"
    target.write_text("old")

    def bad_replace(src: Any, dst: Any) -> None:
        raise OSError("replace failed")

    monkeypatch.setattr(os, "replace", bad_replace)
    with pytest.raises(OSError):
        atomic_write_bytes(target, b"new")
    assert target.read_text() == "old"
    assert not list(tmp_path.glob("*.tmp")) and not list(tmp_path.glob(".*.tmp"))
    monkeypatch.undo()


def test_writer_constructor_bounds_and_init_failure_cleanup(tmp_path: Path) -> None:
    kw_cases: list[dict[str, Any]] = [
        {"flush_interval_s": 0.0},
        {"flush_interval_s": 1.5},
        {"max_pending_records": 4},
        {"max_line_bytes": 100},
    ]
    for kw in kw_cases:
        with pytest.raises(ValueError):
            RunJournalWriter(tmp_path, header=hdr("run-b" + str(len(kw))), clock=ClockStub(), **kw)

    # Header line larger than tiny max_line_bytes fails inside create and closes stream.
    big_hdr = hdr("run-biginit", {"blob": "z" * 50_000})
    with pytest.raises(ValueError):
        RunJournalWriter.create(tmp_path, header=big_hdr, clock=ClockStub(), max_line_bytes=1024)


def test_fault_window_reset_and_hard_queue_caps_deterministic(tmp_path: Path) -> None:
    fake_now = [100.0]
    w = RunJournalWriter(
        tmp_path,
        header=hdr("run-faultwin"),
        clock=ClockStub(),
        time_mono=lambda: fake_now[0],
        fault_window_s=0.5,
        fault_limit_per_window=2,
        max_pending_records=16,
        max_queue_bytes=10_000_000,
    )
    try:
        assert w.record_event("fault", {"code": "c", "step_id": "s"}) > 0
        assert w.record_event("fault", {"code": "c", "step_id": "s"}) > 0
        assert w.record_event("fault", {"code": "c", "step_id": "s"}) == -1
        fake_now[0] += 1.0  # advance beyond fault_window_s
        assert w.record_event("fault", {"code": "c", "step_id": "s"}) > 0

        # Fill queue synchronously while holding _cond so writer cannot drain.
        with w._cond:
            w._queue.clear()
            for _ in range(16):
                w._enqueue_locked("event", {"k": "x"}, None, None, droppable=False, force=False)
            # Non-critical non-sample droppable now dropped as events (dropped_events++).
            seq = w._enqueue_locked("event", {"k": "v"}, None, None, droppable=True, force=False)
            assert seq == -1 and w._dropped_events >= 1
            # Non-sample droppable within count bounds but exceeding max_queue_bytes.
            w._max_queue_bytes = 1
            assert (
                w._enqueue_locked(
                    "event", {"a": "longstring"}, None, None, droppable=True, force=False
                )
                == -1
            )
            w._max_queue_bytes = 10_000_000
            # Fill all the way to hard pending cap to drop a critical record too.
            for _ in range(16 * 8 + 10):
                w._enqueue_locked("event", {}, None, None, droppable=False, force=False)
            assert w._dropped_events > 1
            w._queue.clear()
            w._queued_samples = 0
        assert w.finish("completed", timeout_s=3.0)
        assert w.finish("completed", timeout_s=1.0)  # already _finished -> joins thread
        assert w.flush_now(timeout_s=0.2)  # closed branch
    finally:
        w.close(timeout_s=1.0)

    w2 = RunJournalWriter.create(tmp_path, header=hdr("run-closed2"), clock=ClockStub())
    assert w2.close(timeout_s=3.0)
    assert w2.flush_now(timeout_s=0.1) is True or not w2.is_alive
    assert w2.finish("completed", timeout_s=0.5) is False  # _closing/_closed branch


def test_writer_error_handler_raising_swallowed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real_fsync = os.fsync
    fail = [False]

    def flaky(fd: int) -> None:
        if fail[0]:
            raise OSError("boom")
        real_fsync(fd)

    monkeypatch.setattr(os, "fsync", flaky)
    w = RunJournalWriter.create(
        tmp_path, header=hdr("run-err"), clock=ClockStub(), flush_interval_s=0.1
    )

    def raising_handler() -> None:
        raise RuntimeError("handler bug")

    w.set_error_handler(raising_handler)
    fail[0] = True
    w.record_event("event", {"a": 1}, flush=True)
    deadline = __import__("time").monotonic() + 3.0
    while not w._closed and __import__("time").monotonic() < deadline:
        __import__("time").sleep(0.01)
    assert w._closed and w.stats.error is not None
    assert w.close(timeout_s=1.0) is False


class FakeInnerTx:
    def __init__(self) -> None:
        self.tx_id = 9
        self.status: TxStatus = TxStatus.ANSWERED
        self.values: Mapping[str, Value] = {"a": 1}
        self.cb: Callable[[TransactionHandle], None] | None = None
        self.cancelled = 0

    def on_done(self, cb: Callable[[TransactionHandle], None]) -> None:
        self.cb = cb

    def cancel(self) -> None:
        self.cancelled += 1


def test_transaction_wrapper_multiple_callbacks_and_cancel() -> None:
    inner = FakeInnerTx()
    completed: list[int] = []
    called: list[str] = []

    def on_comp(_t: object, _h: object, _a: int, _b: int) -> None:
        completed.append(1)

    hint = _SendHint("r", "s", "c", None)
    h = _JournaledTransactionHandle(
        inner, session_id="s", command_id="c", hint=hint, t_tx_ns=1, on_complete=on_comp
    )
    h.on_done(lambda tx: called.append("a"))
    h.on_done(lambda tx: called.append("b"))  # _registered True branch
    assert h.tx_id == 9 and h.status is TxStatus.ANSWERED and h.values == {"a": 1}
    cb = inner.cb
    assert cb is not None
    cb(inner)
    h._on_inner_done(inner)  # _completed already True branch
    assert completed == [1] and called == ["a", "b"]
    h.cancel()
    assert inner.cancelled == 1


class HWithTitle:
    session_id = "s1"

    def __init__(self, mode: str) -> None:
        self.mode = mode

    def protocol(self) -> object:
        return SimpleNamespace(version=0, digest="", default_timeout_ms=None)

    def title(self) -> str:
        if self.mode == "raise":
            raise RuntimeError("no title")
        return "" if self.mode == "empty" else "My Device"

    def send(
        self,
        command_id: str,
        params: Mapping[str, Value],
        *,
        at_ns: int | None = None,
        timeout_ms: int | None = None,
        expect_response: bool = True,
        override: Overrides | None = None,
        snapshot: object | None = None,
    ) -> TransactionHandle:
        return FakeInnerTx()

    def release(self) -> None:
        pass


def test_build_header_channel_summary_and_version_branches() -> None:
    doc = ExperimentDocument(
        id="e",
        name="n",
        roles=(Role(id="r1", protocol=ProtocolRef(id="px", version="9", digest="q" * 64)),),
    )
    c = ClockStub()
    h1 = build_header("run-h1", doc, {"r1": "s1"}, {"s1": HWithTitle("ok")}, clock=c)
    assert h1.bindings["r1"].channel_summary == "My Device"
    assert h1.bindings["r1"].protocol_version == "9"
    h2 = build_header("run-h2", doc, {"r1": "s1"}, {"s1": HWithTitle("raise")}, clock=c)
    assert h2.bindings["r1"].channel_summary == "s1"
    h3 = build_header("run-h3", doc, {"r1": "s1"}, {"s1": HWithTitle("empty")}, clock=c)
    assert h3.bindings["r1"].channel_summary == "s1"
    h4 = build_header(
        "run-h4", doc, {"r1": "s1"}, {}, clock=c, channel_summaries={"s1": "override"}
    )
    assert h4.bindings["r1"].channel_summary == "override"
    h5 = build_header("run-h5", doc, {"r1": "s1"}, {}, clock=c)  # h None -> summary sid
    assert h5.bindings["r1"].channel_summary == "s1" and h5.bindings["r1"].protocol_version == "9"


class _SimpleTH:
    def __init__(self) -> None:
        self.cancelled = False

    def cancel(self) -> None:
        self.cancelled = True


class SimpleTimer:
    def __init__(self, clock: ClockStub) -> None:
        self.clock = clock
        self.entries: list[tuple[int, Callable[[], None]]] = []

    def call_at(self, t_ns: int, cb: Callable[[], None]) -> TimerHandle:
        h = _SimpleTH()
        self.entries.append((t_ns, cb))
        return h

    def run_all(self) -> None:
        pending, self.entries = list(self.entries), []
        for _t, cb in pending:
            cb()


def make_timer_runner_service(
    tmp_path: Path, listener: Callable[[Any], None] | None = None
) -> tuple[ClockStub, SimpleTimer, RunJournalWriter, JournaledProgramService]:
    clock = ClockStub()
    timer = SimpleTimer(clock)
    j = RunJournalWriter.create(tmp_path, header=hdr("run-jps"), clock=clock)
    jps = JournaledProgramService(clock, timer, j, listener=listener)
    return clock, timer, j, jps


def test_jps_properties_operator_events_sync_mapping_and_pop_hint(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, translator: Any
) -> None:
    clock, timer, j, jps = make_timer_runner_service(tmp_path)
    assert jps.journal is j and jps.service is jps.service and jps.state is RunState.IDLE
    assert (
        jps.done is None
        and jps.runner is None
        and jps.preflight_issues == ()
        and not jps.journal_failed
    )
    assert format_journal_issue(translator, issue("journal.error.path_escape")) != ""
    jps._after_driver_turn()  # runner None branch
    jps._on_journal_error()
    timer.run_all()

    # _record_operator_event for TimerEvent returns without operator record; others recorded.
    jps._record_operator_event(TimerEvent(123))
    jps._record_operator_event(PauseCommand(clock.ns))

    # Seed runner journal via monkeypatched ProgramService.runner property.
    entries = (
        JournalEntry(seq=0, run_ns=0, kind="state", detail="running"),
        JournalEntry(seq=1, run_ns=1, kind="step", step_id="s1", detail="w"),
        JournalEntry(seq=2, run_ns=2, kind="overrun", detail="1"),
        JournalEntry(seq=3, run_ns=3, kind="skew", detail="2"),
        JournalEntry(seq=4, run_ns=4, kind="answer", detail="1"),
        JournalEntry(seq=5, run_ns=5, kind="cleanup_send", detail="x"),
        JournalEntry(seq=6, run_ns=6, kind="send", detail="cmd"),
        JournalEntry(seq=7, run_ns=7, kind="tx", detail="skip"),
    )
    fake_runner = SimpleNamespace(journal=entries)
    monkeypatch.setattr(ProgramService, "runner", property(lambda self: fake_runner))
    jps._sync_runner()
    jps._sync_runner()  # all entries skipped by last_runner_seq

    # _pop_send_hint empty/non-empty/fallback branches.
    with jps._lock:
        jps._send_hints["s"] = deque([_SendHint("r", "s1", "c", 1), _SendHint("r", "s2", "c", 2)])
    assert jps._pop_send_hint("s", "c", None).step_id == "s1"
    assert jps._pop_send_hint("s", "c", None).step_id == "s2"
    fallback = jps._pop_send_hint("s", "other", 99)
    assert fallback.command_id == "other" and fallback.at_ns == 99

    # _pop_send_hint for unknown session key without deque.
    assert jps._pop_send_hint("never", "c2", None).at_ns is None

    # Error handler scheduling when timer port raises.

    def bad_call_at(t_ns: int, cb: Callable[[], None]) -> TimerHandle:
        raise RuntimeError("timer dead")

    monkeypatch.setattr(jps._timer, "call_at", bad_call_at)
    jps._on_journal_error()  # except Exception branch
    monkeypatch.undo()

    assert jps._close_journal is True
    jps.close()
    assert j.close(timeout_s=3.0)


def test_jps_close_on_done_false_and_sample_sink_and_non_numeric_field(tmp_path: Path) -> None:
    from protobench.domain.program.runner import Done, RunOutcome, Record

    clock = ClockStub()
    timer = SimpleTimer(clock)
    j = RunJournalWriter.create(tmp_path, header=hdr("run-dnf"), clock=clock)
    samples: list[object] = []

    class Sink:
        def append(self, key: object, t_ns: int, value: float) -> None:
            samples.append((key, t_ns, value))

    jps = JournaledProgramService(clock, timer, j, sample_sink=Sink(), close_journal_on_done=False)
    # Drive _on_action directly with Record and Done without session handles.

    jps._on_action(Record(series=("expr",), values={"expr": 2}, at_ns=clock.ns, step_id="r"))
    jps._handle_done(Done(outcome=RunOutcome.COMPLETED, at_ns=clock.ns, verdicts={}))
    assert samples and j.is_alive  # close_journal_on_done False
    # Non-numeric tx value for field series -> skipped (no field sample).
    inner = FakeInnerTx()
    inner.status = TxStatus.ANSWERED
    inner.values = {"A": "not-numeric", "B": 7.5}

    h = _JournaledTransactionHandle(
        inner,
        session_id="s1",
        command_id="read",
        hint=_SendHint("r1", "st", "read", None),
        t_tx_ns=clock.ns,
        on_complete=jps._on_tx_complete,
    )
    jps._field_series = {
        ("r1", "read"): [
            Series(id="a", source=SeriesSource("r1", "read", "A")),
            Series(id="b", source=SeriesSource("r1", "read", "B")),
        ]
    }
    jps._on_tx_complete(h, h.hint, clock.ns, 0)
    assert len(samples) == 1  # Only the expression sample until the runner accepts the reply.
    jps._on_answer(h, h.values)
    assert samples[1:] == [(("run-dnf", "b"), clock.ns, 7.5)]
    assert j.close(timeout_s=3.0)


def test_jps_journal_error_triggers_stop_with_cleanup(tmp_path: Path) -> None:
    clock = ClockStub()
    timer = SimpleTimer(clock)
    doc = ExperimentDocument(
        id="e",
        name="n",
        roles=(Role(id="r1", response_timeout_ms=500),),
        program=(SendStep(id="s1", send=SendSpec(role="r1", command="slow")),),
    )
    j = RunJournalWriter.create(tmp_path, header=hdr("run-jerr"), clock=clock)
    jps = JournaledProgramService(clock, timer, j)

    class SlowHandle:
        session_id = "s1"

        def protocol(self) -> object:
            return SimpleNamespace(version=1, digest="d", default_timeout_ms=500)

        def send(
            self,
            command_id: str,
            params: Mapping[str, Value],
            *,
            at_ns: int | None = None,
            timeout_ms: int | None = None,
            expect_response: bool = True,
            override: Overrides | None = None,
            snapshot: object | None = None,
        ) -> FakeInnerTx:
            t = FakeInnerTx()
            t.status = TxStatus.SENT  # stays pending until step timeout
            return t

        def release(self) -> None:
            pass

    jps.start(doc, {"r1": "s1"}, {"s1": cast("SessionHandle", SlowHandle())})
    assert jps.state is RunState.RUNNING
    jps._on_journal_error()  # schedule stop on driver timer
    timer.run_all()
    assert jps._stop_on_error_sent or jps.state is not RunState.RUNNING
    jps._stop_after_journal_error()  # second call hits _stop_on_error_sent guard
    j.close(timeout_s=3.0)


def test_recording_bounds_context_and_errors(tmp_path: Path) -> None:
    base = tmp_path / "ok"
    base.mkdir()
    kw_rec: list[dict[str, Any]] = [
        {"flush_interval_s": 2.0},
        {"max_pending_samples": 0},
        {"max_pending_raw_bytes": 10},
    ]
    for kw in kw_rec:
        with pytest.raises(ValueError):
            RunRecording(base, clock=ClockStub(), **kw)
    missing = tmp_path / "does-not-exist"
    with pytest.raises(ValueError):
        RunRecording(missing, clock=ClockStub())
    sym = tmp_path / "sym"
    try:
        sym.symlink_to(base, target_is_directory=True)
        with pytest.raises(ValueError):
            RunRecording(sym, clock=ClockStub())
    except OSError:
        pass

    # Contexts cap and set_context/append + post-close refusals.
    rec = RunRecording(base, clock=ClockStub(), flush_interval_s=0.1)
    assert rec.thread_id is not None
    k0 = ("s", "a")
    rec.set_context(k0, unit="mA", role="r", row_id=4, step_id="st", t_tx_ns=1, t_rx_ns=2)
    rec.append(k0, 100, 3.5)
    rec.append(("s", "b"), 101, 4.5)
    # Context dict max 4096 bound branch.
    for i in range(4100):
        rec.set_context(("s", f"n{i}"), unit="u")
    assert rec.record_raw("s", b"data") is True
    assert rec.flush_now(timeout_s=3.0)
    assert rec.close(timeout_s=3.0)
    assert rec.close(timeout_s=1.0)  # already closed
    assert rec.flush_now(timeout_s=0.1) is True
    assert not rec.record_sample(("s", "z"), 1, 1.0)
    assert rec.record_raw("s", b"after") is False

    # Partial init failure: raw_capture exists so second open fails -> csv stream closed.
    pdir = tmp_path / "partial"
    pdir.mkdir()
    (pdir / "raw_capture.jsonl").write_bytes(b"exists")
    with pytest.raises(FileExistsError):
        RunRecording(pdir, clock=ClockStub())
    # Partial init failure inside try after raw open (fsync failure on 3rd fsync).
    pdir2 = tmp_path / "partial2"
    pdir2.mkdir()
    real_fsync = os.fsync
    cnt = [0]
    fail_at = [2]

    def fsync_fail_third(fd: int) -> None:
        cnt[0] += 1
        if cnt[0] == fail_at[0]:
            raise OSError("injected fsync failure")
        real_fsync(fd)

    import unittest.mock as mock

    fail_at[0] = 2
    with mock.patch("os.fsync", fsync_fail_third):
        with pytest.raises(OSError):
            RunRecording(pdir2, clock=ClockStub())
    pdir3 = tmp_path / "partial3"
    pdir3.mkdir()
    fail_at[0] = 1
    cnt[0] = 0
    with mock.patch("os.fsync", fsync_fail_third):
        with pytest.raises(OSError):
            RunRecording(pdir3, clock=ClockStub())

    # Runtime writer OSError sets error and close returns False; close stream error tolerated.
    base2 = tmp_path / "recerr"
    base2.mkdir()
    import unittest.mock as m2

    with m2.patch("os.fsync", return_value=None):
        rec2 = RunRecording(base2, clock=ClockStub(), flush_interval_s=0.05)
    fail = [False]
    with m2.patch(
        "os.fsync",
        side_effect=lambda fd: (_ for _ in ()).throw(OSError("disk")) if fail[0] else None,
    ):
        fail[0] = True
        rec2.record_sample(("s", "x"), 1, 1.0)
        import time

        t0 = time.monotonic()
        while rec2.stats.error is None and time.monotonic() - t0 < 3.0:
            time.sleep(0.01)
    assert rec2.stats.error is not None
    assert rec2.close(timeout_s=2.0) is False


def test_reader_manifest_and_parser_edge_cases(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Manifest non-dict JSON / NaN / bad format / oversized / open OSError / symlink.
    assert rec_mod._map(5) is None
    for content in (b"[1]", b'{"format": NaN}', b'{"format":"other"}', b"x" * 50):
        p = tmp_path / "run.json"
        p.write_bytes(content)
        assert rec_mod._read_capped_manifest(p, max_bytes=20)[0] is None
    missing = tmp_path / "absent.json"
    assert rec_mod._read_capped_manifest(missing) == (None, False)

    # Direct _skip_rest_of_line hitting EOF before newline.
    import io

    bio = io.BytesIO(b"abc")
    assert rec_mod._skip_rest_of_line(bio, 100) == 3

    # Parser max_corrupt and policy branches with middle corruption & oversize & duplicate headers.
    hline = encode_record(JournalRecord(0, "header", 0, 1, hdr("run-h").to_data()))
    ev1 = encode_record(JournalRecord(1, "event", 1, 2, {}))
    bad = b'{"broken":1}\n'
    many_bad = hline + bad * 5 + ev1
    r_stop = read_journal_from_bytes(
        tmp_path / "m1.jsonl", many_bad, max_corrupt_records=10, policy="stop"
    )
    assert r_stop.stopped_early and r_stop.corrupt_lines == 1
    r_cap = read_journal_from_bytes(
        tmp_path / "m2.jsonl", many_bad, max_corrupt_records=2, policy="skip"
    )
    assert r_cap.stopped_early and r_cap.corrupt_lines == 3
    assert "journal.recovery.damage_limit" in [i.code for i in r_cap.issues]

    mlb = max(1024, len(hline) + 64)
    over = b"x" * (mlb + 50) + b"\n"
    over_b = hline + over + over + ev1
    (tmp_path / "m3.jsonl").write_bytes(over_b)
    r_o = read_journal(
        tmp_path / "m3.jsonl", max_line_bytes=mlb, max_corrupt_records=1, damage_policy="skip"
    )
    assert r_o.stopped_early and r_o.corrupt_lines == 2
    (tmp_path / "m4.jsonl").write_bytes(over_b)
    r_o2 = read_journal(
        tmp_path / "m4.jsonl", max_line_bytes=mlb, max_corrupt_records=5, damage_policy="stop"
    )
    assert r_o2.stopped_early and r_o2.corrupt_lines == 1
    # Oversize with no newline to EOF and budget > remaining -> _skip_rest_of_line empty branch.
    (tmp_path / "m5.jsonl").write_bytes(hline + b"y" * (mlb + 30))
    r_o3 = read_journal(
        tmp_path / "m5.jsonl", max_line_bytes=mlb, max_corrupt_records=5, max_read_bytes=100000
    )
    assert r_o3.corrupt_lines == 1
    # Budget exhausted inside skip loop (line longer than remaining max_read_bytes).
    (tmp_path / "m6.jsonl").write_bytes(hline + b"z" * 5000)
    r_o4 = read_journal(
        tmp_path / "m6.jsonl",
        max_line_bytes=mlb,
        max_corrupt_records=5,
        max_read_bytes=len(hline) + mlb + 80,
    )
    assert r_o4.stopped_early

    # Duplicate header in middle under skip, stop, and damage limit policies.
    ev2 = encode_record(JournalRecord(2, "event", 2, 3, {}))
    dup = hline + ev1 + hline + ev2 + hline
    p_dup = tmp_path / "dup.jsonl"
    p_dup.write_bytes(dup)
    r_d1 = read_journal(p_dup, damage_policy="skip", max_corrupt_records=5)
    assert r_d1.corrupt_lines == 2 and r_d1.is_clean_finished is False and len(r_d1.records) == 2
    p_dup_repeat = tmp_path / "dup_repeat_seq.jsonl"
    p_dup_repeat.write_bytes(hline + ev1 + ev1)
    r_dup_seq = read_journal(p_dup_repeat)
    assert len(r_dup_seq.records) == 1 and r_dup_seq.sequence_valid is False
    r_d2 = read_journal(p_dup, damage_policy="stop", max_corrupt_records=5)
    assert r_d2.stopped_early and r_d2.corrupt_lines == 1
    r_d3 = read_journal(p_dup, damage_policy="skip", max_corrupt_records=0)
    assert r_d3.stopped_early and r_d3.corrupt_lines == 1

    # Exact budget ending on newline boundary + _peek_eof False bottom branch.
    # Build valid header line and find budget = len(header line) + some full lines exact sum.
    l2 = encode_record(JournalRecord(1, "event", 1, 2, {"pad": "x" * 20}))
    exact_budget = len(hline) + len(l2)
    p_ex = tmp_path / "exact.jsonl"
    p_ex.write_bytes(hline + l2 + b"more bytes after budget")
    r_ex = read_journal(p_ex, max_read_bytes=exact_budget)
    assert r_ex.stopped_early and "journal.recovery.truncated_file" in [i.code for i in r_ex.issues]
    r_z2 = read_journal(tmp_path / "m2.jsonl", max_issues=0)
    assert r_z2.issues == () and r_z2.total_issues > 0

    with pytest.raises(ValueError):
        read_journal(p_ex, max_line_bytes=1)
    with pytest.raises(ValueError):
        read_journal(p_ex, max_corrupt_records=-1)
    with pytest.raises(ValueError):
        read_journal(p_ex, max_read_bytes=0)


def read_journal_from_bytes(
    path: Path, data: bytes, max_corrupt_records: int, policy: str
) -> JournalReadResult:
    path.write_bytes(data)
    return read_journal(path, max_corrupt_records=max_corrupt_records, damage_policy=policy)


def test_reader_rows_invalid_rowrecord_and_open_manifest_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = ClockStub()
    w = RunJournalWriter.create(tmp_path, header=hdr("run-badrow"), clock=clock)
    w.record_event("row", {"not_a_valid_row": True})
    w.record_row(values={"a": 1}, row_id=1, t_mono_ns=clock.ns)
    w.finish("completed", timeout_s=3.0)
    res = read_journal(w.layout.journal)
    assert len(res.rows()) == 1  # invalid row record skipped without crash

    # Manifest open raising OSError inside _read_capped_manifest.
    wdir = w.run_dir / "manifest_case"
    wdir.mkdir()
    mp = wdir / "run.json"
    mp.write_text("{}")
    real_open = open

    def deny_open(file: Any, *a: Any, **k: Any) -> Any:
        if str(file).endswith("run.json"):
            raise PermissionError("denied")
        return real_open(file, *a, **k)

    monkeypatch.setattr("builtins.open", deny_open)
    assert rec_mod._read_capped_manifest(mp)[1] is True
    monkeypatch.undo()

    # Manifest symlink branch.
    link = tmp_path / "mlink.json"
    target = tmp_path / "target.json"
    target.write_text('{"format": "protobench-run-journal"}')
    try:
        link.symlink_to(target)
        assert rec_mod._read_capped_manifest(link)[1] is True
    except OSError:
        pass


def test_scanner_extra_folder_cases(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # data_root is a regular file -> not dir branch.
    froot = tmp_path / "afile"
    froot.write_text("x")
    assert RecoveryScanner(froot).scan().runs == ()

    root = tmp_path / "data"
    root.mkdir()
    (root / ".hidden").mkdir()

    # iterdir OSError branch.
    orig_iterdir = Path.iterdir

    def bad_iter(self: Path) -> Iterator[Path]:
        if self.resolve() == root.resolve():
            raise PermissionError("no iter")
        return orig_iterdir(self)

    monkeypatch.setattr(Path, "iterdir", bad_iter)
    rep_err = RecoveryScanner(root).scan()
    assert rep_err.runs == () and rep_err.issues
    monkeypatch.undo()

    # Folder with manifest but no journal -> UNREADABLE summary.
    noj = root / "run-nojournal"
    noj.mkdir()
    (noj / "run.json").write_text(
        json.dumps({"format": "protobench-run-journal", "state": "running", "started_wall_ns": 123})
    )
    # Folder with journal directory instead of file -> also unsafe branch.
    jdir = root / "run-jdir"
    jdir.mkdir()
    (jdir / "journal.jsonl").mkdir()
    # Folder with mismatched header run_id vs folder name -> UNREADABLE.
    mismatch = root / "run-mismatch"
    mismatch.mkdir()
    (mismatch / "journal.jsonl").write_bytes(
        encode_record(JournalRecord(0, "header", 0, 1, hdr("run-other").to_data()))
    )
    # Path.resolve returning escaping path for non-symlink folder -> containment branch.
    weird = root / "run-escape-res"
    weird.mkdir()

    orig_res = Path.resolve

    def fake_res(self: Path, strict: bool = False) -> Path:
        if self.name == "run-escape-res":
            return root.parent / "escaped-dir"
        return orig_res(self, strict)

    monkeypatch.setattr(Path, "resolve", fake_res)
    try:
        rep = RecoveryScanner(root).scan()
    finally:
        monkeypatch.setattr(Path, "resolve", orig_res)

    by = {r.run_id: r for r in rep.runs}
    assert by["run-nojournal"].status is RunStatusClass.UNREADABLE
    assert by["run-jdir"].status is RunStatusClass.UNREADABLE
    assert by["run-mismatch"].status is RunStatusClass.UNREADABLE
    assert "run-escape-res" not in by and rep.issues


@needs_symlinks
def test_scanner_never_follows_external_journal(tmp_path: Path) -> None:
    root = tmp_path / "data"
    jlink_dir = root / "run-jlink"
    jlink_dir.mkdir(parents=True)
    outside_j = tmp_path / "external.jsonl"
    outside_j.write_bytes(
        encode_record(JournalRecord(0, "header", 0, 1, hdr("run-jlink").to_data()))
    )
    (jlink_dir / "journal.jsonl").symlink_to(outside_j)
    by = {r.run_id: r for r in RecoveryScanner(root).scan().runs}
    assert by["run-jlink"].status is RunStatusClass.UNREADABLE


def test_export_input_variants_and_hostile_recording_csv(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = ClockStub()
    w = RunJournalWriter.create(tmp_path, header=hdr("run-exp"), clock=clock)
    w.record_row(values={"a": 1.0}, value_times_ns={"a": None}, row_id=1, t_mono_ns=clock.ns)
    w.record_event("final", {"outcome": "stopped"})  # final without dropped_samples
    assert w.close(timeout_s=3.0)

    # Path argument & include_value_times=False & dropped_samples absent in final.
    b_path = export_run(Path(w.run_dir), include_value_times=False)
    assert b_path.dropped_samples == 0 and b_path.row_count == 1
    with open(b_path.rows_csv, encoding="utf-8") as f:
        hdr_line = f.readline().strip()
    assert "t_a_s" not in hdr_line

    # Str path argument without data_root; file missing error; symlink journal refusal.
    b_str = export_run(str(w.run_dir))
    assert b_str.row_count == 1
    with pytest.raises(FileNotFoundError):
        export_run(tmp_path / "nope")

    # Corrupt recording.csv existing with wrong header -> falls back to journal samples.
    (w.run_dir / "recording.csv").write_text("wrong,header\n1,2\n")
    b_fb = export_run(w.run_dir)
    assert b_fb.sample_count == 0  # no journal sample records in this run -> 0, header only

    # Hostile recording.csv: formula cells, wrong width, oversized field.
    # Quoted fields need proper CSV quoting via csv module.
    import csv as csvm

    bad_cells = ["0.1", "'=x", "nan", "=u", "+r", "notdigit", "=s", "abc", "0.2"]
    rows_ok = [["0.2", "norm", "1.5", "ok", "r", "7", "st", "0.1", "0.2"]]
    import io

    buf = io.StringIO()
    cw = csvm.writer(buf)
    cw.writerow(["t_s", "series", "value", "unit", "role", "row", "step", "t_tx_s", "t_rx_s"])
    cw.writerow(bad_cells)
    cw.writerow(["only", "five"])
    for r in rows_ok:
        cw.writerow(r)
    cw.writerow(
        ["0.3", "big", "1.0", "z" * 70000, "r", "8", "s", "0", "0"]
    )  # triggers csv.Error cap
    (w.run_dir / "recording.csv").write_bytes(buf.getvalue().encode("utf-8"))
    b_h = export_run(w.run_dir)
    assert b_h.sample_count == 2  # first valid row + second valid row before oversized error stops
    lines = list(csvm.reader(open(b_h.long_csv, encoding="utf-8")))
    assert (
        lines[1][1] == "'=x"
    )  # already ' prefixed from recording then safe_csv_text? See formula rule
    assert lines[1][2] == "" and lines[1][3] == "'=u" and lines[1][7] == ""

    # Invalid header journal -> export ValueError; symlink journal -> path_escape ValueError.
    badj_dir = tmp_path / "badj"
    badj_dir.mkdir()
    (badj_dir / "journal.jsonl").write_bytes(b"not json\n")
    with pytest.raises(ValueError):
        export_run(badj_dir)

    # Atomic helper failures clean up temporary files (rows.csv replace failure).
    w2 = RunJournalWriter.create(tmp_path, header=hdr("run-exp-atomic"), clock=clock)
    w2.record_row(values={"a": 1}, row_id=1)
    w2.finish("completed", timeout_s=3.0)
    real_replace = os.replace

    def fail_rows_replace(src: Any, dst: Any) -> None:
        if str(dst).endswith("rows.csv"):
            raise OSError("atomic rows fail")
        real_replace(src, dst)

    monkeypatch.setattr(os, "replace", fail_rows_replace)
    with pytest.raises(OSError):
        export_run(w2.run_dir)
    monkeypatch.undo()
    assert not list((w2.run_dir / "export").glob(".*.tmp"))

    def fail_j_replace(src: Any, dst: Any) -> None:
        if str(dst).endswith("journal.jsonl") and "export" in str(dst):
            raise OSError("journal copy fail")
        real_replace(src, dst)

    monkeypatch.setattr(os, "replace", fail_j_replace)
    with pytest.raises(OSError):
        export_run(w2.run_dir)
    monkeypatch.undo()
    assert not list((w2.run_dir / "export").glob(".*.tmp"))

    # _atomic_copy_prefix break on EOF before limit consumed.
    dst = tmp_path / "prefix-copy.jsonl"
    rec_mod._atomic_copy_prefix(w2.layout.journal, dst, limit=10**9, platform=sys.platform)
    assert dst.read_bytes() == w2.layout.journal.read_bytes()


@needs_symlinks
def test_export_and_scanner_refuse_symlinked_run_files(tmp_path: Path) -> None:
    w2 = RunJournalWriter.create(tmp_path, header=hdr("run-exp-atomic"), clock=ClockStub())
    w2.record_row(values={"a": 1}, row_id=1)
    assert w2.finish("completed", timeout_s=3.0)

    # journal_src.is_symlink refusal in export_run.
    jlink_run = tmp_path / "jlink-export"
    jlink_run.mkdir()
    (jlink_run / "journal.jsonl").symlink_to(w2.layout.journal)
    with pytest.raises(ValueError):
        export_run(jlink_run)

    # Scanner hidden/non-dir file entries covered above; also scanner run.json symlink manifest.
    mp = w2.run_dir / "run.json"
    mp.unlink()
    (tmp_path / "othermanifest.json").write_text("{}")
    mp.symlink_to(tmp_path / "othermanifest.json")
    rep_s = RecoveryScanner(tmp_path).scan()
    s_s = next(r for r in rep_s.runs if r.run_id == w2.run_id)
    assert "journal.recovery.manifest_invalid" in [i.code for i in s_s.issues]


def test_retention_extra_branches(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # mtime fallback when started_wall_ns == 0: header with started_wall_ns=0 valid int
    clock = ClockStub()
    h0 = JournalHeader("run-zero-w", 0, 0, {"id": "x"}, "a" * 64, {})
    w = RunJournalWriter.create(tmp_path, header=h0, clock=clock)
    assert w.finish("completed", timeout_s=3.0)
    rep = enforce_retention(
        tmp_path,
        RetentionPolicy(max_runs=5, max_age_s=10**15, max_total_bytes=10**15),
        now_wall_ns=0,
    )
    assert rep.removed == () and rep.kept_complete == 1

    # Retention rmtree and resolve failures produce typed issues.
    import protobench_storage.recording as rmod

    orig_rmtree = shutil.rmtree

    def fail_rmtree(p: Any, *a: Any, **k: Any) -> None:
        raise OSError("busy file")

    monkeypatch.setattr(shutil, "rmtree", fail_rmtree)
    rep_fail = enforce_retention(
        tmp_path,
        RetentionPolicy(max_runs=0, max_age_s=10**15, max_total_bytes=10**15),
        now_wall_ns=0,
    )
    assert rep_fail.removed == () and any(
        i.code == "journal.error.writer_failed" for i in rep_fail.issues
    )
    monkeypatch.setattr(shutil, "rmtree", orig_rmtree)

    # resolve_run_dir raising inside executor.remove -> unsafe_path issue.
    monkeypatch.setattr(
        rmod, "resolve_run_dir", lambda *a, **k: (_ for _ in ()).throw(ValueError("bad"))
    )
    rep_val = enforce_retention(
        tmp_path,
        RetentionPolicy(max_runs=0, max_age_s=10**15, max_total_bytes=10**15),
        now_wall_ns=0,
    )
    assert any(i.code == "journal.retention.unsafe_path" for i in rep_val.issues)
    monkeypatch.undo()

    # _folder_size OSError in lstat and _mtime_ns OSError branch via monkeypatch.
    orig_lstat = os.lstat

    def bad_lstat(p: Any) -> os.stat_result:
        if str(p).endswith("journal.jsonl"):
            raise PermissionError("lstat")
        return orig_lstat(p)

    monkeypatch.setattr(os, "lstat", bad_lstat)
    assert rmod._folder_size(w.run_dir) >= 0
    monkeypatch.undo()

    orig_stat = Path.stat
    monkeypatch.setattr(
        Path,
        "stat",
        lambda self: (
            (_ for _ in ()).throw(OSError("stat")) if self.name == "run-zero-w" else orig_stat(self)
        ),
    )
    assert rmod._mtime_ns(w.run_dir) == 0


def test_idle_writers_do_not_busy_spin_cpu(tmp_path: Path) -> None:
    import time

    clock = PerfCounterClockReal()
    w = RunJournalWriter.create(
        tmp_path, header=hdr("run-quiet"), clock=clock, flush_interval_s=0.05
    )
    folder = tmp_path / "run-quiet"
    rec = RunRecording(folder, clock=clock, flush_interval_s=0.05)
    time.sleep(0.2)  # pass several intervals idle
    t0 = time.monotonic()
    cpu0 = time.process_time()
    time.sleep(0.5)
    cpu_used = time.process_time() - cpu0
    elapsed = time.monotonic() - t0
    assert rec.close(timeout_s=3.0) and w.close(timeout_s=3.0)
    assert cpu_used / elapsed < 0.25, f"idle writers used {cpu_used:.3f}s CPU in {elapsed:.3f}s"


class PerfCounterClockReal:
    def monotonic_ns(self) -> int:
        import time as _t

        return _t.perf_counter_ns()


def test_close_timeout_bounded_when_writer_blocked_on_disk_io(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import time

    w = RunJournalWriter.create(tmp_path, header=hdr("run-stuck"), clock=ClockStub())
    gate = threading.Event()
    real_fsync = os.fsync

    def blocking_fsync(fd: int) -> None:
        gate.wait(timeout=3.0)
        real_fsync(fd)

    monkeypatch.setattr(os, "fsync", blocking_fsync)
    try:
        w.record_event("event", {"block": True})
        t0 = time.monotonic()
        ok = w.close(timeout_s=0.1)
        elapsed = time.monotonic() - t0
        assert ok is False and elapsed < 1.0  # bounded non-hanging close
    finally:
        gate.set()
        w.close(timeout_s=3.0)
