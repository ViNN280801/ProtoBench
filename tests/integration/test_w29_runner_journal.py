"""Integration of W25 ProgramService with W29 run journal, series store and recording."""

from __future__ import annotations

import threading
from collections.abc import Callable, Mapping
from typing import cast
from pathlib import Path


from protobench.application.ports import TimerHandle, TransactionHandle
from protobench.application.run_journal import (
    JournaledProgramService,
    RunJournalWriter,
    build_header,
)
from protobench.application.run_journal_recovery import RecoveryScanner, export_run, read_journal
from protobench.application.series_store import SeriesStore
from protobench.domain.expr import Value
from protobench.domain.model.experiment import (
    PromptMode,
    CleanupBlock,
    ExperimentDocument,
    FaultAction,
    FaultPolicy,
    LogStep,
    OnError,
    PromptStep,
    RecordStep,
    Role,
    SendSpec,
    SendStep,
    Series,
    SeriesSource,
    Variable,
    VariableType,
)
from protobench.domain.model.protocol import Overrides
from protobench.domain.program.runner import (
    Action,
    HoldChoice,
    HoldDecisionEvent,
    PromptAnswerEvent,
    Prompt,
    RunOutcome,
    RunState,
)
from protobench.domain.transport import TxStatus
from protobench.infrastructure.run_recording import RunRecording


class FakeClock:
    def __init__(self, now_ns: int = 1_000_000_000) -> None:
        self.now_ns = now_ns

    def monotonic_ns(self) -> int:
        return self.now_ns


class _FakeTimerHandle:
    def __init__(self) -> None:
        self.cancelled = False

    def cancel(self) -> None:
        self.cancelled = True


class FakeTimer:
    def __init__(self, clock: FakeClock) -> None:
        self.clock = clock
        self.entries: list[tuple[int, int, Callable[[], None], _FakeTimerHandle]] = []
        self._seq = 0

    def call_at(self, t_ns: int, cb: Callable[[], None]) -> TimerHandle:
        h = _FakeTimerHandle()
        self.entries.append((t_ns, self._seq, cb, h))
        self._seq += 1
        return h

    def advance_to(self, t_ns: int, max_calls: int = 10_000) -> None:
        assert t_ns >= self.clock.now_ns
        self.clock.now_ns = t_ns
        calls = 0
        while True:
            due = [e for e in self.entries if not e[3].cancelled and e[0] <= t_ns]
            if not due:
                return
            e = min(due, key=lambda x: (x[0], x[1]))
            self.entries.remove(e)
            e[3].cancelled = True
            e[2]()
            calls += 1
            assert calls <= max_calls


class FakeSnapshot:
    version = 1
    digest = "snap-digest"
    default_timeout_ms = 200


class FakeTx:
    def __init__(self, tx_id: int) -> None:
        self.tx_id = tx_id
        self.status = TxStatus.QUEUED
        self.values: Mapping[str, Value] = {}
        self._cbs: list[Callable[[TransactionHandle], None]] = []
        self._done = False

    def on_done(self, cb: Callable[[TransactionHandle], None]) -> None:
        if self._done:
            cb(self)
        else:
            self._cbs.append(cb)

    def cancel(self) -> None:
        if not self._done:
            self.finish(TxStatus.CANCELLED, {})

    def finish(self, status: TxStatus, values: Mapping[str, Value] | None = None) -> None:
        if self._done:
            return
        self.status = status
        self.values = dict(values or {})
        self._done = True
        cbs, self._cbs = self._cbs, []
        for cb in cbs:
            cb(self)


class FakeHandle:
    def __init__(self, session_id: str, auto_values: Mapping[str, Value] | None = None) -> None:
        self.session_id = session_id
        self.auto_values = auto_values
        self.sent: list[tuple[str, FakeTx]] = []
        self.released = 0

    def protocol(self) -> object:
        return FakeSnapshot()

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
    ) -> FakeTx:
        tx = FakeTx(len(self.sent) + 1)
        self.sent.append((command_id, tx))
        if self.auto_values is not None:
            tx.finish(TxStatus.ANSWERED, self.auto_values)
        return tx

    def release(self) -> None:
        self.released += 1


def build_doc() -> ExperimentDocument:
    return ExperimentDocument(
        id="exp-w29",
        name="Integration A(T)",
        app_version="0.1.0.0",
        roles=(
            Role(
                id="r1",
                response_timeout_ms=500,
                cleanup=CleanupBlock(
                    deadline_ms=500,
                    stage=1,
                    steps=(SendStep(id="clean1", send=SendSpec(role="r1", command="lamp_off")),),
                ),
            ),
        ),
        series=(
            Series(id="a", title="Abs", unit="A", source=SeriesSource("r1", "read", "A")),
            Series(id="double_a", title="2A", unit="A", expression="r1.read.A * 2"),
        ),
        variables=(Variable(id="v1", type=VariableType.FLOAT, initial=1.0, unit="A"),),
        program=(
            SendStep(id="s1", send=SendSpec(role="r1", command="read")),
            LogStep(id="log1", message="after read"),
            RecordStep(id="rec1", series=("a", "double_a")),
            SendStep(id="s_read2", send=SendSpec(role="r1", command="read")),
            PromptStep(id="p1", message="Check lamp", mode=PromptMode.INPUT, variable="v1"),
            SendStep(
                id="s_timeout", send=SendSpec(role="r1", command="stuck"), on_error=OnError.INHERIT
            ),
            RecordStep(id="rec2", series=("a",)),
        ),
        fault_policy=FaultPolicy(on_step_error=FaultAction.HOLD),
    )


def test_program_service_records_journal_series_rows_hold_cleanup_and_clean_end(
    tmp_path: Path,
) -> None:
    doc = build_doc()
    clock = FakeClock(1_000_000_000)
    timer = FakeTimer(clock)
    handles = {"s1": FakeHandle("s1")}
    header = build_header("run-int1", doc, {"r1": "s1"}, handles, clock=clock)
    j = RunJournalWriter.create(tmp_path, header=header, clock=clock)
    rec = RunRecording(j.run_dir, clock=clock, t0_mono_ns=j.header.t0_mono_ns)
    store = SeriesStore(max_points_per_series=1000, sink=rec)
    prompts: list[Prompt] = []
    listener_actions: list[type[Action]] = []
    drv_tid = threading.get_ident()
    listener_tids: list[int] = []

    def listener(a: Action) -> None:
        listener_tids.append(threading.get_ident())
        listener_actions.append(type(a))
        if isinstance(a, Prompt):
            prompts.append(a)

    jps = JournaledProgramService(clock, timer, j, series_store=store, listener=listener)
    jps.start(doc, {"r1": "s1"}, handles)
    assert header.bindings["r1"].session_id == "s1" and header.experiment_digest
    h = handles["s1"]

    def worker_finish() -> None:
        h.sent[0][1].finish(TxStatus.ANSWERED, {"A": 0.5, "text_field": "abc"})

    wt = threading.Thread(target=worker_finish)
    wt.start()
    wt.join(timeout=2.0)
    assert len(h.sent) == 1  # worker thread never advanced runner actions
    timer.advance_to(clock.now_ns + 30_000_000)
    assert len(h.sent) == 2  # second read command sent
    h.sent[1][1].finish(TxStatus.ANSWERED, {"A": 0.75})
    timer.advance_to(clock.now_ns + 40_000_000)
    assert prompts, "prompt step did not open after both read + record steps"
    jps.on_event(PromptAnswerEvent(prompts[-1].prompt_id, 2.5, at_ns=clock.now_ns))
    timer.advance_to(clock.now_ns + 10_000_000)
    for _ in range(50):
        if run_state_of(jps) is RunState.HOLD:
            break
        pending = [e[0] for e in timer.entries if not e[3].cancelled]
        timer.advance_to(min(pending) if pending else clock.now_ns + 500_000_000)
    assert run_state_of(jps) is RunState.HOLD
    jps.on_event(HoldDecisionEvent(HoldChoice.SKIP, at_ns=clock.now_ns))
    for _ in range(200):
        if run_state_of(jps) is RunState.FINISHED:
            break
        for _cmd, tx in list(h.sent):
            if tx.status is TxStatus.QUEUED:
                tx.finish(TxStatus.ANSWERED, {"A": 0.7})
        pending = [e[0] for e in timer.entries if not e[3].cancelled]
        timer.advance_to(min(pending) if pending else clock.now_ns + 10_000_000)
    assert run_state_of(jps) is RunState.FINISHED
    assert jps.done is not None and jps.done.outcome is RunOutcome.COMPLETED
    assert all(tid == drv_tid for tid in listener_tids)
    assert rec.close(timeout_s=3.0)

    res = read_journal(j.layout.journal)
    assert res.header is not None and res.is_clean_finished
    types = [r.type for r in res.records]
    assert (
        "row" in types
        and "tx" in types
        and "sample" in types
        and "state" in types
        and "final" in types
    )
    assert "operator" in types and "log" in types and "cleanup" in types or "event" in types
    assert any(r.type == "event" and r.data.get("runner_kind") == "send" for r in res.records)
    assert any(r.type == "state" and r.data.get("state") == "hold" for r in res.records)
    assert any(
        r.type == "operator" and r.data.get("action") == "PromptAnswerEvent" for r in res.records
    )
    rows = res.rows()
    assert [r.row_id for r in rows][:2] == [1, 2]
    assert rows[0].values.get("double_a") == 1.0  # 2 * 0.5 from expression series
    assert rows[0].value_times_ns.get("a") is not None
    final_rec = res.final_record
    assert final_rec is not None and final_rec.data["outcome"] == "completed"
    assert cast("Mapping[str, object]", final_rec.data["verdicts"])["r1"] == "done"
    tx_recs = [r for r in res.records if r.type == "tx"]
    assert any(
        r.data.get("t_tx_ns") is not None and r.data.get("t_rx_ns") is not None for r in tx_recs
    )

    key = ("run-int1", "a")
    all_a: list[tuple[int, float]] = []
    cur = 0
    while True:
        sl = store.slice(key, cur)
        all_a.extend(sl.points)
        cur = sl.next_cursor
        if cur >= sl.end_cursor:
            break
    assert sorted(round(v, 6) for _t, v in all_a) == [0.5, 0.75]  # two read exchanges, no lamp_off

    scanner = RecoveryScanner(tmp_path)
    assert scanner.recoverable_runs() == ()
    summary = next(r for r in scanner.scan().runs if r.run_id == "run-int1")
    assert summary.status.value == "clean"
    bundle = export_run(summary)
    assert bundle.row_count == len(rows)
    import csv

    with open(bundle.rows_csv, encoding="utf-8", newline="") as f:
        csv_rows = list(csv.reader(f))
    assert len(csv_rows) == bundle.row_count + 1
    long_rows = list(csv.reader(open(bundle.long_csv, encoding="utf-8")))
    assert len(long_rows) - 1 == bundle.sample_count and bundle.sample_count == 3


def test_abrupt_close_and_hold_operator_events_and_headless_recording(tmp_path: Path) -> None:
    clock = FakeClock(5_000_000_000)
    header = build_header("run-int2", build_doc(), {"r1": "s1"}, {}, clock=clock)
    j = RunJournalWriter.create(tmp_path, header=header, clock=clock)
    # Headless APIs from any thread without ProgramService.
    threads = [
        threading.Thread(
            target=lambda i=i: [j.record_event("event", {"i": i, "k": i}) for i in range(50)]
        )
        for i in range(4)
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert j.stats.enqueued == 200
    j.mark_state("hold")
    j.close(timeout_s=3.0)
    scanner = RecoveryScanner(tmp_path)
    recs = scanner.recoverable_runs()
    assert [r.run_id for r in recs] == ["run-int2"]
    b = export_run(recs[0], bom=True, delimiter=",")
    assert b.clean_finished is False and b.journal_record_count == 201


def run_state_of(jps: JournaledProgramService) -> RunState:
    return jps.state


def test_mid_run_abrupt_close_leaves_recoverable_journal(tmp_path: Path) -> None:
    doc = ExperimentDocument(
        id="exp-mid",
        name="Mid",
        app_version="0.1.0.0",
        roles=(Role(id="r1", response_timeout_ms=500),),
        series=(Series(id="a", source=SeriesSource("r1", "read", "A")),),
        program=(
            SendStep(id="s1", send=SendSpec(role="r1", command="read")),
            RecordStep(id="rec", series=("a",)),
            SendStep(id="s2", send=SendSpec(role="r1", command="slow")),
        ),
    )
    clock = FakeClock(1_000_000_000)
    timer = FakeTimer(clock)
    h = FakeHandle("s1")
    header = build_header("run-mid-abrupt", doc, {"r1": "s1"}, {"s1": h}, clock=clock)
    j = RunJournalWriter.create(tmp_path, header=header, clock=clock)
    store = SeriesStore(max_points_per_series=100)
    jps = JournaledProgramService(clock, timer, j, series_store=store)
    jps.start(doc, {"r1": "s1"}, {"s1": h})
    h.sent[0][1].finish(TxStatus.ANSWERED, {"A": 0.4})
    timer.advance_to(clock.now_ns + 20_000_000)
    assert jps.state is RunState.RUNNING  # second send s2 still pending -> run in flight
    # Simulated abrupt loss of driver/process without clean finish: writer closed without final.
    assert j.close(timeout_s=3.0)
    scanner = RecoveryScanner(tmp_path)
    recs = scanner.recoverable_runs()
    assert [r.run_id for r in recs] == ["run-mid-abrupt"]
    res = read_journal(j.layout.journal)
    assert res.is_clean_finished is False and res.header is not None
    assert res.rows() and res.rows()[0].values["a"] == 0.4
    assert store.count(("run-mid-abrupt", "a")) == 1
    b = export_run(recs[0])
    assert b.row_count == 1 and b.clean_finished is False
