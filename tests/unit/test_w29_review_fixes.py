"""Regression tests for W29 independent review findings F1-F7 and P3-1..P3-7."""

from __future__ import annotations

import json
import os
import threading
import time
import zlib
from collections.abc import Callable, Mapping
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from support import needs_symlinks

from protobench.application.i18n.translator import Translator
from protobench.application.ports import TransactionHandle
from protobench.application.programs import PerfCounterClock
from protobench.application.run_journal import (
    JournaledProgramService,
    RunJournalWriter,
    _JournaledTransactionHandle,
    _SendHint,
    format_journal_issue,
)
from protobench.application.run_journal_recovery import (
    RecoveryScanner,
    export_run,
    read_journal,
)
from protobench.application.series_store import SeriesStore
from protobench.domain.expr import Value
from protobench.domain.model.experiment import ExperimentDocument, Role, SendSpec, SendStep
from protobench.domain.program.journal import (
    JOURNAL_ISSUE_CODES,
    JournalHeader,
    JournalRecord,
    RunStatusClass,
    encode_record,
)
from protobench.domain.program.runner import RunnerPreflightError, RunState
from protobench.domain.transport import TxStatus
from protobench.domain.validation import issue
from protobench.infrastructure.run_recording import (
    RetentionPolicy,
    RunRecording,
    enforce_retention,
)


class MutableClock:
    def __init__(self, ns: int = 1_700_000_000_000_000_000) -> None:
        self.ns = ns

    def monotonic_ns(self) -> int:
        return self.ns


def make_header(run_id: str = "run-fix-1", wall: int | None = None) -> JournalHeader:
    now = time.time_ns() if wall is None else wall
    return JournalHeader(
        run_id=run_id,
        t0_mono_ns=1_000_000,
        started_wall_ns=now,
        experiment_snapshot={"id": "exp-fix"},
        experiment_digest="a" * 64,
        bindings={},
    )


def raw_envelope_line(seq: int, rtype: str, data: Mapping[str, Any]) -> bytes:
    payload: dict[str, Any] = {
        "v": 1,
        "seq": seq,
        "type": rtype,
        "run_ns": 0,
        "wall_ns": 1,
        "data": dict(data),
    }
    body = json.dumps(payload, sort_keys=True, separators=(",", ":"), allow_nan=True).encode(
        "utf-8"
    )
    env = dict(payload)
    env["crc"] = f"{zlib.crc32(body) & 0xFFFFFFFF:08x}"
    return (json.dumps(env, sort_keys=True, separators=(",", ":")) + "\n").encode("utf-8")


def make_run(root: Path, run_id: str, rows: int = 2, clean: bool = False) -> RunJournalWriter:
    w = RunJournalWriter.create(
        root, header=make_header(run_id), clock=PerfCounterClock(), flush_interval_s=0.05
    )
    for i in range(rows):
        w.record_row(values={"x": float(i)}, row_id=i + 1)
    if clean:
        assert w.finish("completed", timeout_s=3.0)
    else:
        assert w.close(timeout_s=3.0)
    return w


# --- F1: export containment and symlink safety ---------------------------------


def test_f1a_export_refuses_other_run_root_nested_and_data_root(tmp_path: Path) -> None:
    a = make_run(tmp_path, "run-f1-a", rows=3, clean=False)
    b = make_run(tmp_path, "run-f1-b", rows=7, clean=True)
    b_j = (b.run_dir / "journal.jsonl").read_bytes()
    b_m = (b.run_dir / "run.json").read_bytes()
    for bad_dest in (b.run_dir, b.run_dir / "nested", tmp_path, a.run_dir):
        with pytest.raises(ValueError):
            export_run(a.run_dir, dest_dir=bad_dest)
    assert (b.run_dir / "journal.jsonl").read_bytes() == b_j
    assert (b.run_dir / "run.json").read_bytes() == b_m
    assert RecoveryScanner(tmp_path).scan().runs


def test_f1b_default_export_symlink_dir_and_target_files_refused(tmp_path: Path) -> None:
    w = make_run(tmp_path / "data", "run-f1-sym", rows=2, clean=True)
    victim = tmp_path / "victim_outside"
    victim.mkdir()
    sentinel = victim / "rows.csv"
    sentinel.write_text("VICTIM ORIGINAL", encoding="utf-8")
    export_link = w.run_dir / "export"
    try:
        export_link.symlink_to(victim, target_is_directory=True)
    except OSError:
        pytest.skip("symlink unsupported")  # pragma: no cover
    with pytest.raises(ValueError):
        export_run(w.run_dir)
    assert sentinel.read_text(encoding="utf-8") == "VICTIM ORIGINAL"
    assert sorted(p.name for p in victim.iterdir()) == ["rows.csv"]
    export_link.unlink()

    # Pre-symlinked individual output files inside a real export directory are not followed.
    export_dir = w.run_dir / "export"
    export_dir.mkdir()
    (export_dir / "rows.csv").symlink_to(sentinel)
    with pytest.raises(ValueError):
        export_run(w.run_dir)
    assert sentinel.read_text(encoding="utf-8") == "VICTIM ORIGINAL"


def test_f1_repeat_export_idempotent_and_external_dest_ok(tmp_path: Path) -> None:
    w = make_run(tmp_path / "data", "run-f1-idem", rows=3, clean=True)
    b1 = export_run(w.run_dir)
    b2 = export_run(w.run_dir)
    assert b1.row_count == b2.row_count == 3
    assert sorted(p.name for p in b2.folder.iterdir()) == sorted(
        [
            p.name
            for p in (b2.rows_csv, b2.long_csv, b2.run_json, b2.experiment_json, b2.journal_jsonl)
        ]
    )
    ext_dest = tmp_path / "external_bundle"
    b_ext = export_run(w.run_dir, dest_dir=ext_dest)
    assert b_ext.rows_csv.is_file() and b_ext.rows_csv.parent == ext_dest


# --- F2: hostile numeric headers and scanner per-folder isolation ---------------


@pytest.mark.parametrize("scale", [10**400, -(10**400), float("inf"), float("nan"), -1.0, 0.0])
def test_f2_hostile_time_scale_never_raises_or_hides_healthy_runs(
    tmp_path: Path, scale: float
) -> None:
    make_run(tmp_path, "run-f2-healthy", rows=4, clean=False)
    bad_dir = tmp_path / "run-f2-hostile"
    bad_dir.mkdir()
    h_bad = make_header("run-f2-hostile").to_data()
    h_bad["time_scale"] = scale
    line1 = raw_envelope_line(0, "header", h_bad)
    line2 = encode_record(JournalRecord(1, "row", 0, 2, {"row_id": 1}))
    (bad_dir / "journal.jsonl").write_bytes(line1 + line2)

    res = read_journal(bad_dir / "journal.jsonl")
    assert res.header is None
    rep = RecoveryScanner(tmp_path).scan()
    by_id = {r.run_id: r for r in rep.runs}
    assert "run-f2-healthy" in by_id
    healthy_sum = by_id["run-f2-healthy"]
    assert healthy_sum.status is RunStatusClass.INTERRUPTED
    assert healthy_sum in RecoveryScanner(tmp_path).recoverable_runs()
    bad_sum = by_id.get("run-f2-hostile")
    assert bad_sum is None or bad_sum.status is RunStatusClass.UNREADABLE
    b = export_run(healthy_sum)
    assert b.row_count == 4


def test_f2_nan_inf_json_constants_and_huge_time_fields_and_toctou(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Raw NaN / Infinity tokens inside header JSON with valid CRC: parse_constant rejects.
    payload = (
        b'{"data":{"format":"protobench-run-journal","version":1,"run_id":"run-f2-nan",'
        b'"t0_mono_ns":1,"started_wall_ns":2,"experiment":{"snapshot":{},"digest":"d"},'
        b'"bindings":{},"time_scale":NaN},"run_ns":0,"seq":0,"type":"header","v":1,"wall_ns":1}'
    )
    import zlib as zl

    crc = f"{zl.crc32(payload) & 0xFFFFFFFF:08x}"
    raw_line = payload[:-1] + b',"crc":"' + crc.encode() + b'"}\n'
    # Recompute with sorted keys to match envelope decoding rule.
    env = json.loads(raw_line)
    canon = json.dumps(
        {k: env[k] for k in ("data", "run_ns", "seq", "type", "v", "wall_ns")},
        sort_keys=True,
        separators=(",", ":"),
    ).encode()
    env["crc"] = f"{zl.crc32(canon) & 0xFFFFFFFF:08x}"
    line = (json.dumps(env, sort_keys=True, separators=(",", ":")) + "\n").encode()
    p = tmp_path / "nan.jsonl"
    p.write_bytes(line)
    assert read_journal(p).header is None

    for key, bad_val in (
        ("t0_mono_ns", 10**400),
        ("started_wall_ns", -(10**400)),
        ("started_wall_ns", 10**400),
    ):
        h_data = make_header("run-f2-bounds").to_data()
        h_data[key] = bad_val
        assert JournalHeader.from_data(h_data) is None

    # TOCTOU: read_journal raising FileNotFoundError or folder error inside scan must not escape.
    make_run(tmp_path, "run-f2-toctou-ok", rows=1, clean=False)
    bad2 = tmp_path / "run-f2-toctou-bad"
    bad2.mkdir()
    (bad2 / "journal.jsonl").write_bytes(b"{}\n")
    import protobench.application.run_journal_recovery as rec_mod

    orig_read = rec_mod.read_journal

    def flaky_read(path: Path, **kw: Any) -> Any:
        if "toctou-bad" in str(path):
            raise FileNotFoundError(str(path))
        return orig_read(path, **kw)

    monkeypatch.setattr(rec_mod, "read_journal", flaky_read)
    rep = RecoveryScanner(tmp_path).scan()
    assert any(r.run_id == "run-f2-toctou-ok" for r in rep.runs)


# --- F3: oversize and invalid payload pre-encode refusal, exact queue bytes ------


def test_f3_oversize_refused_before_seq_no_gap_no_false_durable(tmp_path: Path) -> None:
    w = RunJournalWriter.create(
        tmp_path,
        header=make_header("run-f3-mixed"),
        clock=PerfCounterClock(),
        max_line_bytes=1024,
        flush_interval_s=0.05,
    )
    try:
        s1 = w.record_event("event", {"small": "a" * 10})
        s2 = w.record_event("event", {"blob": "x" * 5000})
        s3 = w.record_event("event", {"small": "b" * 10})
        assert s1 == 1 and s2 == -1 and s3 == 2
        assert w.flush_now(timeout_s=3.0)
        assert w.wait_for_durable(s3, timeout_s=2.0)
        assert w.stats.last_durable_seq == 2
        assert w.stats.oversize_dropped == 1
        assert w.stats.dropped_events == 1
    finally:
        assert w.close(timeout_s=3.0)
    res = read_journal(w.layout.journal)
    assert [r.seq for r in res.records] == [1, 2]
    assert all(i.code != "journal.recovery.seq_gap" for i in res.issues)

    # All-oversize batch case: seq 1 never consumed and wait_for_durable(1) is False.
    w4b = RunJournalWriter.create(
        tmp_path,
        header=make_header("run-f3-allover"),
        clock=PerfCounterClock(),
        max_line_bytes=1024,
        flush_interval_s=0.5,
    )
    bigseq = w4b.record_event("event", {"blob": "y" * 5000})
    assert bigseq == -1
    assert w4b.wait_for_durable(1, timeout_s=0.2) is False
    assert w4b.wait_for_durable(bigseq, timeout_s=0.1) is False
    assert w4b.stats.last_durable_seq == 0
    assert w4b.close(timeout_s=2.0)
    assert read_journal(w4b.layout.journal).records == ()

    # Non-finite and unserializable payloads refused synchronously, writer survives.
    w3 = RunJournalWriter.create(
        tmp_path, header=make_header("run-f3-badtype"), clock=PerfCounterClock()
    )
    assert w3.record_event("event", {"p": Path("/tmp/x")}) == -1
    assert w3.record_event("event", {"v": float("nan")}) == -1
    assert w3.record_event("event", {"v": float("inf")}) == -1
    assert w3.record_event("event", {"ok": 7}) == 1
    assert w3.finish("completed", timeout_s=3.0)
    seqs = [r.seq for r in read_journal(w3.layout.journal).records]
    assert seqs == list(range(1, len(seqs) + 1))


# --- F4: finish extra validation and manifest consistency -----------------------


def test_f4_finish_unserializable_extra_refused_before_state_change(tmp_path: Path) -> None:
    w = RunJournalWriter.create(
        tmp_path, header=make_header("run-f4-extra"), clock=PerfCounterClock()
    )
    with pytest.raises((TypeError, ValueError)):
        w.finish("completed", extra={"p": Path("/tmp/x")}, timeout_s=1.0)
    with pytest.raises((TypeError, ValueError)):
        w.finish("completed", extra={"v": float("nan")}, timeout_s=1.0)
    assert w.stats.error is None and w.is_alive
    res_mid = read_journal(w.layout.journal)
    assert res_mid.final_record is None
    assert w.finish("completed", extra={"note": "ok"}, timeout_s=3.0)
    assert w.stats.error is None
    s = next(r for r in RecoveryScanner(tmp_path).scan().runs if r.run_id == "run-f4-extra")
    assert s.status is RunStatusClass.CLEAN and s.manifest_state == "finished"


def test_f4_manifest_write_failure_returns_false_and_not_clean(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import protobench.application.run_journal as rj

    w = RunJournalWriter.create(
        tmp_path / "failmanifest", header=make_header("run-f4-mfail"), clock=PerfCounterClock()
    )
    orig_write = rj.atomic_write_bytes

    def fail_finished_manifest(path: Path, data: bytes, **kw: Any) -> None:
        if b'"finished"' in data:
            raise OSError(28, "ENOSPC simulated")
        orig_write(path, data, **kw)

    monkeypatch.setattr(rj, "atomic_write_bytes", fail_finished_manifest)
    assert w.finish("completed", timeout_s=3.0) is False
    assert w.stats.error is not None
    s = next(
        r
        for r in RecoveryScanner(tmp_path / "failmanifest").scan().runs
        if r.run_id == "run-f4-mfail"
    )
    assert s.status is not RunStatusClass.CLEAN
    assert s.manifest_state == "running"
    monkeypatch.setattr(rj, "atomic_write_bytes", orig_write)

    # Journal final present while run.json says running must NOT classify CLEAN.
    w2 = RunJournalWriter.create(
        tmp_path / "split", header=make_header("run-f4-split"), clock=PerfCounterClock()
    )
    assert w2.finish("completed", timeout_s=3.0)
    mpath = w2.run_dir / "run.json"
    m = json.loads(mpath.read_text("utf-8"))
    m["state"] = "running"
    mpath.write_text(json.dumps(m), encoding="utf-8")
    s2 = next(
        r for r in RecoveryScanner(tmp_path / "split").scan().runs if r.run_id == "run-f4-split"
    )
    assert s2.status is not RunStatusClass.CLEAN


# --- F5: non-finite sample values and non-OSError writer crashes ----------------


def test_f5_sample_overflow_and_non_finite_rejected_in_writer_and_recording(tmp_path: Path) -> None:
    w = RunJournalWriter.create(
        tmp_path, header=make_header("run-f5-smp"), clock=PerfCounterClock()
    )
    assert w.record_sample(("r", "s"), 100, float("nan")) == -1
    assert w.record_sample(("r", "s"), 101, float("inf")) == -1
    assert w.record_sample(("r", "s"), 102, float("-inf")) == -1
    assert w.record_sample(("r", "s"), 103, 10**400) == -1
    assert w.stats.dropped_samples >= 4
    assert w.record_sample(("r", "s"), 104, 2.5) > 0
    assert w.finish("completed", timeout_s=3.0)
    res = read_journal(w.layout.journal)
    samples = [r for r in res.records if r.type == "sample"]
    assert len(samples) == 1 and samples[0].data["value"] == 2.5

    rec_dir = tmp_path / "recs"
    rec_dir.mkdir()
    rec = RunRecording(rec_dir, clock=PerfCounterClock(), flush_interval_s=0.05)
    assert rec.record_sample(("r", "s"), 10**400, 1.0) is False
    assert rec.record_sample(("r", "s"), 1, float("nan")) is False
    assert rec.record_sample(("r", "s"), 2, float("inf")) is False
    assert rec.record_sample(("r", "s"), 3, 1.0) is True
    assert rec.close(timeout_s=3.0)
    assert rec.stats.samples_written == 1 and rec.stats.error is None


@pytest.mark.parametrize("exc_cls", [ValueError, RuntimeError, OverflowError])
@pytest.mark.parametrize("target", ["journal", "recording"])
def test_f5_non_oserror_writer_crash_never_false_success(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, exc_cls: type[Exception], target: str
) -> None:
    import protobench.infrastructure.run_recording as rec_mod

    folder = tmp_path / f"{target}-{exc_cls.__name__}"
    folder.mkdir()
    if target == "journal":
        wj = RunJournalWriter.create(
            folder, header=make_header(f"run-f5-{exc_cls.__name__}"), clock=PerfCounterClock()
        )

        def boom(*_a: Any, **_k: Any) -> Any:
            raise exc_cls("injected non-OSError")

        monkeypatch.setattr(wj, "_write_batch", boom)
        wj.record_event("state", {"state": "running"})
        deadline = time.monotonic() + 3.0
        while wj.stats.error is None and time.monotonic() < deadline:
            time.sleep(0.01)
        assert wj.stats.error is not None
        assert wj.flush_now(timeout_s=0.3) is False
        assert wj.close(timeout_s=2.0) is False
        assert wj.wait_for_durable(1, timeout_s=0.2) is False
    else:
        rec = RunRecording(folder, clock=PerfCounterClock(), flush_interval_s=0.05)

        def boom_rec(*_a: Any, **_k: Any) -> Any:
            raise exc_cls("injected non-OSError")

        monkeypatch.setattr(rec, "_write_batch", boom_rec)
        rec.record_sample(("r", "s"), 10, 1.0)
        deadline = time.monotonic() + 3.0
        while rec.stats.error is None and time.monotonic() < deadline:
            time.sleep(0.01)
        assert rec.stats.error is not None
        assert rec.flush_now(timeout_s=0.3) is False
        assert rec.close(timeout_s=2.0) is False
        assert rec_mod is not None


# --- F6: SeriesStore reentrant sink without deadlock and sink ordering -----------


def test_f6_sink_reentrancy_count_slice_slices_no_deadlock() -> None:
    store_box: list[SeriesStore] = []

    class ReentrantSink:
        def __init__(self) -> None:
            self.seen_counts: list[int] = []

        def append(self, key: tuple[str, str], t_ns: int, value: float) -> None:
            st = store_box[0]
            self.seen_counts.append(st.count(key))
            st.slice(key)
            st.slices([key])

    sink = ReentrantSink()
    store = SeriesStore(sink=sink)
    store_box.append(store)
    done = threading.Event()

    def run() -> None:
        try:
            for i in range(10):
                store.append(("r", "s"), 100 + i, float(i))
        finally:
            done.set()

    t = threading.Thread(target=run, daemon=True)
    t.start()
    assert done.wait(timeout=2.0), "reentrant sink deadlocked"
    t.join(timeout=1.0)
    assert not t.is_alive()
    assert sink.seen_counts == list(range(1, 11))
    assert store.count(("r", "s")) == 10


def test_f6_slow_sink_does_not_hold_store_lock_and_concurrent_order() -> None:
    release = threading.Event()
    entered = threading.Event()
    lock = threading.Lock()
    delivered: list[tuple[int, float]] = []

    class SlowSink:
        def append(self, key: tuple[str, str], t_ns: int, value: float) -> None:
            if t_ns == 1:
                entered.set()
                release.wait(timeout=3.0)
            with lock:
                delivered.append((t_ns, value))

    store = SeriesStore(sink=SlowSink(), max_points_per_series=10_000)
    key = ("r", "s")

    def first() -> None:
        store.append(key, 1, 1.0)

    t1 = threading.Thread(target=first, daemon=True)
    t1.start()
    assert entered.wait(timeout=2.0)
    t_read0 = time.monotonic()
    assert store.count(key) == 1
    assert store.slice(key).points
    assert time.monotonic() - t_read0 < 0.3
    release.set()
    t1.join(timeout=2.0)
    assert not t1.is_alive()

    # Concurrent producers: per-series sink delivery order matches memory order.
    sink_list: list[tuple[int, float]] = []

    class OrderedSink:
        def append(self, key: tuple[str, str], t_ns: int, value: float) -> None:
            sink_list.append((t_ns, value))

    st2 = SeriesStore(sink=OrderedSink(), max_points_per_series=10_000)
    threads = [
        threading.Thread(
            target=lambda tid=tid: [
                st2.append(key, tid * 1_000_000 + i, float(i)) for i in range(50)
            ]
        )
        for tid in range(4)
    ]
    for th in threads:
        th.start()
    for th in threads:
        th.join(timeout=3.0)
    slice_ts = [t for t, _ in st2.slice(key).points]
    assert [t for t, _ in sink_list] == slice_ts
    assert slice_ts == sorted(slice_ts)


# --- F7: double start and failed start leave journal and bookkeeping intact ------


class _StubTx:
    tx_id = 1
    status = TxStatus.QUEUED
    values: Mapping[str, Value] = {}

    def on_done(self, cb: Callable[[TransactionHandle], None]) -> None:
        pass

    def cancel(self) -> None:
        pass


class _StubHandle:
    session_id = "s1"

    def protocol(self) -> object:
        from types import SimpleNamespace

        return SimpleNamespace(version=1, digest="d" * 16, default_timeout_ms=200)

    def send(self, *a: Any, **kw: Any) -> _StubTx:
        return _StubTx()

    def release(self) -> None:
        pass


class _NoopTimer:
    def call_at(self, t_ns: int, cb: Callable[[], None]) -> Any:
        return type("H", (), {"cancel": lambda self: None})()


def _active_doc() -> ExperimentDocument:
    return ExperimentDocument(
        id="exp-double",
        name="Double start",
        app_version="0.1.0.0",
        roles=(Role(id="r1", response_timeout_ms=500),),
        program=(SendStep(id="s1", send=SendSpec(role="r1", command="read")),),
    )


def test_f7_double_start_refused_before_touching_journal_or_hints(tmp_path: Path) -> None:
    clock = PerfCounterClock()
    j = RunJournalWriter.create(tmp_path, header=make_header("run-f7-double"), clock=clock)
    jps = JournaledProgramService(clock, _NoopTimer(), j)
    doc = _active_doc()
    jps.start(doc, {"r1": "s1"}, {"s1": _StubHandle()})
    assert j.flush_now(timeout_s=2.0)
    assert jps.state is RunState.RUNNING
    before_bytes = j.layout.journal.read_bytes()
    before_seq = jps._last_runner_seq
    before_hints = dict(jps._send_hints)
    before_enqueued = j.stats.enqueued

    with pytest.raises(RuntimeError, match="already active"):
        jps.start(doc, {"r1": "s1"}, {"s1": _StubHandle()})
    assert j.flush_now(timeout_s=2.0)
    assert j.layout.journal.read_bytes() == before_bytes
    assert jps._last_runner_seq == before_seq
    assert list(jps._send_hints) == list(before_hints)
    assert j.stats.enqueued == before_enqueued

    # Clean finish still works after rejected double start and has no duplicate runner_seq.
    jps.close()
    j.close(timeout_s=2.0)
    rows = read_journal(j.layout.journal)
    runner_seqs = [
        r.data.get("runner_seq") for r in rows.records if isinstance(r.data.get("runner_seq"), int)
    ]
    assert len(runner_seqs) == len(set(runner_seqs))


def test_f7_failed_start_no_partial_records_or_leftover_folder(tmp_path: Path) -> None:
    clock = PerfCounterClock()
    j = RunJournalWriter.create(tmp_path, header=make_header("run-f7-preflight"), clock=clock)
    jps = JournaledProgramService(clock, _NoopTimer(), j)
    bad_doc = ExperimentDocument(
        id="exp-bad",
        name="Bad",
        app_version="0.1.0.0",
        roles=(Role(id="r1", response_timeout_ms=500),),
        program=(SendStep(id="s1", send=SendSpec(role="missing_role", command="read")),),
    )
    with pytest.raises(RunnerPreflightError):
        jps.start(bad_doc, {"r1": "s1"}, {"s1": _StubHandle()})
    assert j.flush_now(timeout_s=2.0)
    assert len(read_journal(j.layout.journal).records) == 0  # header only
    assert j.close(timeout_s=2.0)

    # Partial writer init (oversize header) leaves no folder and run_id is reusable.
    big_h = make_header(
        "run-f7-reuse",
    )
    big_h = replace(big_h, experiment_snapshot={"blob": "z" * 50_000})
    with pytest.raises(ValueError):
        RunJournalWriter.create(tmp_path, header=big_h, clock=clock, max_line_bytes=1024)
    assert not (tmp_path / "run-f7-reuse").exists()
    w_retry = RunJournalWriter.create(tmp_path, header=make_header("run-f7-reuse"), clock=clock)
    assert w_retry.close(timeout_s=2.0)


# --- P3-1: late on_done callback invoked, late tx after finish safe ---------------


def test_p3_1_late_on_done_and_late_completion_after_close() -> None:
    class FakeInnerTx:
        tx_id = 42
        status = TxStatus.ANSWERED
        values: Mapping[str, Value] = {"a": 1.0}

        def __init__(self) -> None:
            self.cb: Callable[[TransactionHandle], None] | None = None

        def on_done(self, cb: Callable[[TransactionHandle], None]) -> None:
            self.cb = cb

        def cancel(self) -> None:
            pass

    inner = FakeInnerTx()
    h = _JournaledTransactionHandle(
        inner,
        session_id="s1",
        command_id="c",
        hint=_SendHint("r", "st", "c", None),
        t_tx_ns=10,
        on_complete=lambda *_a: None,
    )
    early: list[int] = []
    late: list[int] = []
    h.on_done(lambda tx: early.append(tx.tx_id))
    assert inner.cb is not None
    inner.cb(inner)
    h.on_done(lambda tx: late.append(tx.tx_id))
    assert early == [42] and late == [42]


# --- P3-2: writer-thread self-reentrancy and bounded finish ------------------------


def test_p3_2_writer_thread_error_handler_calls_never_self_join_or_block(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    w = RunJournalWriter.create(
        tmp_path,
        header=make_header("run-p3-reentr"),
        clock=PerfCounterClock(),
        flush_interval_s=0.05,
    )
    outcome: dict[str, Any] = {}

    def boom(*_a: Any, **_k: Any) -> Any:
        raise RuntimeError("writer fail for handler reentrancy")

    monkeypatch.setattr(w, "_write_batch", boom)

    def handler() -> None:
        t0 = time.monotonic()
        try:
            # Other thread can acquire _cond while handler runs (no lock held across callback).
            cond_free = threading.Event()

            def try_cond() -> None:
                with w._cond:
                    cond_free.set()

            threading.Thread(target=try_cond, daemon=True).start()
            outcome["cond_free"] = cond_free.wait(timeout=0.5)
            outcome["close"] = w.close(timeout_s=1.0)
            outcome["finish"] = w.finish("completed", timeout_s=1.0)
            outcome["flush"] = w.flush_now(timeout_s=1.5)
            outcome["wait"] = w.wait_for_durable(99, timeout_s=1.5)
        except BaseException as exc:  # pragma: no cover - failure diagnostics
            outcome["exc"] = repr(exc)
        outcome["elapsed"] = time.monotonic() - t0

    w.set_error_handler(handler)
    w.record_event("state", {"state": "running"})
    deadline = time.monotonic() + 3.0
    while "elapsed" not in outcome and time.monotonic() < deadline:
        time.sleep(0.01)
    assert "exc" not in outcome
    assert outcome["cond_free"] is True
    assert outcome["elapsed"] < 0.5
    w.close(timeout_s=1.0)

    # close() and flush_now() called directly on writer thread never join or wait on self.
    w2 = RunJournalWriter.create(
        tmp_path, header=make_header("run-p3-close"), clock=PerfCounterClock()
    )
    orig_wb = w2._write_batch
    reent: dict[str, Any] = {}
    fired = [False]

    def on_batch(batch: Any, stream: Any) -> Any:
        if not fired[0]:
            fired[0] = True
            reent["close"] = w2.close(timeout_s=1.0)
            reent["flush"] = w2.flush_now(timeout_s=1.5)
        return orig_wb(batch, stream)

    monkeypatch.setattr(w2, "_write_batch", on_batch)
    w2.record_event("state", {"state": "running"})
    deadline = time.monotonic() + 2.0
    while "close" not in reent and time.monotonic() < deadline:
        time.sleep(0.01)
    assert "close" in reent and reent["close"] is True and reent["flush"] is True
    assert w2.close(timeout_s=2.0) is True


def test_p3_2_jps_finish_timeout_default_bounded(tmp_path: Path) -> None:
    j = RunJournalWriter.create(
        tmp_path, header=make_header("run-p3-bound"), clock=PerfCounterClock()
    )
    jps = JournaledProgramService(PerfCounterClock(), _NoopTimer(), j)
    assert jps._finish_timeout_s <= 0.5
    j.close(timeout_s=2.0)


# --- P3-3: exact max_queue_bytes budget and create(time_mono=...) -----------------


def test_p3_3_max_queue_bytes_exact_for_nested_lists_and_time_mono(tmp_path: Path) -> None:
    fake_t = [100.0]
    w = RunJournalWriter.create(
        tmp_path,
        header=make_header("run-p3-bytes"),
        clock=PerfCounterClock(),
        max_queue_bytes=50_000,
        max_pending_records=1_000,
        time_mono=lambda: fake_t[0],
    )
    try:
        assert w._time_mono() == 100.0
        # Each item serializes to roughly 28 KB, so at most 1 fits in 50 KB budget.
        with w._cond:
            results = [
                w.record_event("event", {"arr": [1234567] * 4000}, critical=False) for _ in range(3)
            ]
            queued_bytes = w._queue_bytes
        assert results[0] > 0 and results[1] == -1 and results[2] == -1
        assert 0 < queued_bytes <= 50_000
        assert w.stats.dropped_events >= 2
        # Drain and confirm admitted serialized lines sum within budget.
        assert w.flush_now(timeout_s=3.0)
        res = read_journal(w.layout.journal)
        encoded_len = sum(len(encode_record(r)) for r in res.records)
        assert encoded_len <= 50_000 + 4096  # header excluded tolerance check below
        user_len = sum(len(encode_record(r)) for r in res.records)
        assert user_len <= 50_000
    finally:
        w.close(timeout_s=2.0)


# --- P3-5: retention future timestamp, dup seq, partial recording init -----------


def test_p3_5_future_started_wall_not_immortal_and_ages_normally(tmp_path: Path) -> None:
    now = time.time_ns()
    r1 = make_run(tmp_path, "run-fut-real1", clean=True)
    r2 = make_run(tmp_path, "run-fut-real2", clean=True)
    rf = RunJournalWriter.create(
        tmp_path, header=make_header("run-fut-future", wall=now + 10**15), clock=PerfCounterClock()
    )
    assert rf.finish("completed", timeout_s=3.0)
    # Make future run's folder mtime deterministic and oldest of all three.
    old_wall = now - 500 * 10**9
    os.utime(r1.run_dir, ns=(old_wall + 100 * 10**9, old_wall + 100 * 10**9))
    os.utime(r2.run_dir, ns=(old_wall + 200 * 10**9, old_wall + 200 * 10**9))
    os.utime(rf.run_dir, ns=(old_wall, old_wall))

    rep = enforce_retention(
        tmp_path,
        RetentionPolicy(max_runs=2, max_age_s=10**9, max_total_bytes=10**15),
        now_wall_ns=now,
    )
    assert "run-fut-future" in rep.removed
    assert (tmp_path / "run-fut-real1").is_dir() and (tmp_path / "run-fut-real2").is_dir()

    # Far-future started_wall_ns also ages out normally from folder mtime reference.
    age_root = tmp_path / "age"
    age_root.mkdir()
    ra = make_run(age_root, "run-fut-age", clean=True)
    os.utime(ra.run_dir, ns=(old_wall, old_wall))
    from protobench.domain.program.journal import decode_record_line

    lines_old = (ra.run_dir / "journal.jsonl").read_bytes().splitlines(keepends=True)
    orig_rec = decode_record_line(lines_old[0])
    fh = dict(orig_rec.data)
    fh["started_wall_ns"] = now + 10**15
    h_obj = JournalHeader.from_data(fh)
    assert h_obj is not None
    clean_lines = [
        encode_record(JournalRecord(0, "header", 0, now + 10**15, h_obj.to_data())),
        encode_record(JournalRecord(1, "final", 1, now, {"outcome": "completed"})),
    ]
    (ra.run_dir / "journal.jsonl").write_bytes(b"".join(clean_lines))
    rep_age = enforce_retention(
        age_root,
        RetentionPolicy(max_runs=10, max_age_s=60.0, max_total_bytes=10**15),
        now_wall_ns=now,
    )
    assert "run-fut-age" in rep_age.removed and not ra.run_dir.exists()


def test_p3_5_duplicate_and_backward_seq_flagged_and_not_clean(tmp_path: Path) -> None:
    run_dir = tmp_path / "run-dup-seq"
    run_dir.mkdir()
    h = make_header("run-dup-seq").to_data()
    lines = [
        encode_record(JournalRecord(0, "header", 0, 1, h)),
        encode_record(
            JournalRecord(
                1,
                "row",
                1,
                2,
                {
                    "row_id": 1,
                    "t_run_ns": 1,
                    "t_mono_ns": 1,
                    "step_id": "",
                    "values": {},
                    "value_times_ns": {},
                },
            )
        ),
        encode_record(
            JournalRecord(
                1,
                "row",
                1,
                2,
                {
                    "row_id": 2,
                    "t_run_ns": 1,
                    "t_mono_ns": 1,
                    "step_id": "",
                    "values": {},
                    "value_times_ns": {},
                },
            )
        ),
        encode_record(JournalRecord(2, "final", 2, 3, {"outcome": "completed"})),
    ]
    (run_dir / "journal.jsonl").write_bytes(b"".join(lines))
    (run_dir / "run.json").write_text(
        json.dumps({"format": "protobench-run-journal", "version": 1, "state": "finished"}),
        encoding="utf-8",
    )
    res = read_journal(run_dir / "journal.jsonl")
    assert any(i.code == "journal.recovery.seq_gap" for i in res.issues)
    assert res.is_clean_finished is False
    s = next(r for r in RecoveryScanner(tmp_path).scan().runs if r.run_id == "run-dup-seq")
    assert s.status is not RunStatusClass.CLEAN


def test_p3_5_recording_partial_init_cleanup_preserves_preexisting(tmp_path: Path) -> None:
    pdir = tmp_path / "rec-partial"
    pdir.mkdir()
    (pdir / "raw_capture.jsonl").write_bytes(b"keep")
    with pytest.raises(FileExistsError):
        RunRecording(pdir, clock=PerfCounterClock())
    assert (pdir / "raw_capture.jsonl").read_bytes() == b"keep"
    assert not (pdir / "recording.csv").exists()

    pdir2 = tmp_path / "rec-partial-fsync"
    pdir2.mkdir()
    real_fsync = os.fsync
    calls = [0]

    def fail_third(fd: int) -> None:
        calls[0] += 1
        if calls[0] == 2:
            raise OSError(5, "simulated raw fsync error")
        real_fsync(fd)

    import unittest.mock as mock

    with mock.patch("os.fsync", fail_third):
        with pytest.raises(OSError):
            RunRecording(pdir2, clock=PerfCounterClock())
    assert not (pdir2 / "recording.csv").exists()
    assert not (pdir2 / "raw_capture.jsonl").exists()


# --- P3-6: i18n clean errno reason, no orphan keys ------------------------------


def test_p3_6_writer_failed_issue_uses_errno_not_raw_os_text(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, catalogues: dict[str, Any]
) -> None:
    assert "journal.error.closed" not in JOURNAL_ISSUE_CODES
    for cat in catalogues.values():
        assert "journal.error.closed" not in cat.messages
    for lang in ("ru", "en"):
        tr = Translator(catalogues, lang)
        s = format_journal_issue(tr, issue("journal.error.writer_failed", errno=28))
        assert "28" in s and "OSError" not in s and "No space" not in s and "Errno" not in s
        assert "{" not in s and "}" not in s

    import shutil

    def fail_rm(*_a: Any, **_k: Any) -> None:
        raise OSError(28, "No space left on device")

    make_run(tmp_path, "run-p3-i18n", clean=True)
    monkeypatch.setattr(shutil, "rmtree", fail_rm)
    rep = enforce_retention(
        tmp_path, RetentionPolicy(max_runs=0), now_wall_ns=time.time_ns() + 10**15
    )
    assert rep.issues
    iss = next(i for i in rep.issues if i.code == "journal.error.writer_failed")
    assert "reason" not in dict(iss.args) and "errno" in dict(iss.args)
    tr_en = Translator(catalogues, "en")
    rendered = format_journal_issue(tr_en, iss)
    assert "No space left on device" not in rendered and "OSError" not in rendered


# --- P3-7: shared t0_mono_ns between journal header and RunRecording -------------


def test_p3_7_recording_default_t0_matches_journal_header(tmp_path: Path) -> None:
    for sub in ("default", "explicit"):
        root = tmp_path / sub
        root.mkdir()
        w = RunJournalWriter.create(root, header=make_header("run-p3-t0"), clock=PerfCounterClock())
        t0 = w.header.t0_mono_ns
        if sub == "default":
            rec = RunRecording(w.run_dir, clock=PerfCounterClock())
        else:
            rec = RunRecording(w.run_dir, clock=PerfCounterClock(), t0_mono_ns=t0)
        assert rec.t0_mono_ns == t0
        t_sample = t0 + 1_500_000_000
        assert rec.record_sample(("r", "s"), t_sample, 1.0)
        assert rec.close(timeout_s=2.0)
        w.close(timeout_s=2.0)
        b = export_run(w.run_dir)
        lines = b.long_csv.read_text("utf-8-sig").splitlines()
        assert lines[1].startswith("1.5,")


# --- Additional branch coverage for new containment and reader guards ----------


def test_extra_reader_safety_nets_and_format_overflow(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import protobench.application.run_journal_recovery as rmod
    from protobench.domain.program.journal import format_csv_seconds

    assert format_csv_seconds(10**400) == ""
    hline = encode_record(JournalRecord(0, "header", 0, 1, make_header("run-x").to_data()))
    eline = encode_record(JournalRecord(1, "event", 1, 2, {"a": 1}))
    p = tmp_path / "j.jsonl"
    p.write_bytes(hline + eline)

    monkeypatch.setattr(
        JournalHeader,
        "from_data",
        classmethod(lambda cls, obj: (_ for _ in ()).throw(RuntimeError("bad header"))),
    )
    assert read_journal(p).header is None
    monkeypatch.undo()

    orig_handle = rmod._handle_chunk
    calls = [0]

    def flaky_handle(*a: Any, **kw: Any) -> Any:
        calls[0] += 1
        if calls[0] == 2:
            raise RuntimeError("chunk boom")
        return orig_handle(*a, **kw)

    monkeypatch.setattr(rmod, "_handle_chunk", flaky_handle)
    r_mid = read_journal(p)
    assert r_mid.header is not None and r_mid.stopped_early is False

    monkeypatch.undo()

    def boom_peek(f: Any) -> bool:
        raise OSError("eof io error")

    monkeypatch.setattr(rmod, "_peek_eof", boom_peek)
    r_eof = read_journal(p, max_read_bytes=len(hline) + len(eline))
    assert r_eof.header is not None and r_eof.stopped_early
    monkeypatch.undo()

    import builtins

    real_open = builtins.open

    class BrokenStream:
        def __init__(self, raw: Any) -> None:
            self.raw = raw

        def __enter__(self) -> "BrokenStream":
            return self

        def __exit__(self, *a: Any) -> None:
            self.raw.close()

        def fileno(self) -> int:
            return int(self.raw.fileno())

        def readline(self, *a: Any) -> bytes:
            raise OSError("immediate read failure")

    monkeypatch.setattr(
        builtins, "open", lambda path, *a, **kw: BrokenStream(real_open(path, *a, **kw))
    )
    assert read_journal(p).header is None
    monkeypatch.undo()


@needs_symlinks
def test_scanner_rejects_linked_journal_and_folder(tmp_path: Path) -> None:
    w = make_run(tmp_path, "run-sc-ok", clean=False)
    sym_j = tmp_path / "run-sym-j"
    sym_j.mkdir()
    (sym_j / "journal.jsonl").symlink_to(w.layout.journal)
    (tmp_path / "_badname").symlink_to(w.run_dir, target_is_directory=True)
    rep = RecoveryScanner(tmp_path).scan()
    assert {r.run_id for r in rep.runs} == {"run-sc-ok", "run-sym-j"}
    linked = next(r for r in rep.runs if r.run_id == "run-sym-j")
    assert linked.header is None
    assert any(i.code == "journal.retention.unsafe_path" for i in linked.issues)


def test_extra_scanner_folder_guards(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import protobench.application.run_journal_recovery as rmod

    make_run(tmp_path, "run-sc-ok", clean=False)
    only_m = tmp_path / "run-only-manifest"
    only_m.mkdir()
    (only_m / "run.json").write_text(
        json.dumps({"format": "protobench-run-journal", "state": "running"}), encoding="utf-8"
    )
    orig_summary = rmod._summary_from_folder

    def flaky_summary(entry: Path, *a: Any, **kw: Any) -> Any:
        if entry.name == "run-only-manifest":
            raise RuntimeError("summary boom")
        return orig_summary(entry, *a, **kw)

    monkeypatch.setattr(rmod, "_summary_from_folder", flaky_summary)
    rep = RecoveryScanner(tmp_path).scan()
    ids = {r.run_id for r in rep.runs}
    assert "run-sc-ok" in ids and "run-only-manifest" not in ids
    assert any(i.code == "journal.recovery.bad_header" for i in rep.issues)
    monkeypatch.undo()

    orig_resolve = Path.resolve

    def flaky_resolve(self: Path, *a: Any, **kw: Any) -> Path:
        if self.name == "run-only-manifest":
            raise OSError("resolve denied")
        return orig_resolve(self, *a, **kw)

    monkeypatch.setattr(Path, "resolve", flaky_resolve)
    rep2 = RecoveryScanner(tmp_path).scan()
    assert any(i.code == "journal.retention.unsafe_path" for i in rep2.issues)
    monkeypatch.undo()


def test_extra_export_destination_guards_and_cleanup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import protobench.application.run_journal_recovery as rmod

    data = tmp_path / "data"
    data.mkdir()
    a = make_run(data, "run-g-a", clean=True)
    make_run(data, "run-g-b", clean=True)

    # Direct custom export dir at data_root top level is refused.
    with pytest.raises(ValueError):
        export_run(a.run_dir, dest_dir=data / "direct-export")

    nested_dest = a.run_dir / "nested" / "exp"
    b1 = export_run(a.run_dir, dest_dir=nested_dest)
    (nested_dest / ".rows.csv.old.tmp").write_bytes(b"stale")
    b2 = export_run(a.run_dir, dest_dir=nested_dest)
    assert b2.row_count == b1.row_count
    assert not (nested_dest / ".rows.csv.old.tmp").exists()

    orig_rcm = rmod._read_capped_manifest

    def flaky_rcm(path: Path, *a: Any, **kw: Any) -> Any:
        if path.parent.name == "run-g-b":
            raise OSError("stat race")
        return orig_rcm(path, *a, **kw)

    monkeypatch.setattr(rmod, "_read_capped_manifest", flaky_rcm)
    assert rmod._is_run_source_dir(data / "run-g-b") is False


@needs_symlinks
def test_export_symlink_guards_and_cleanup(tmp_path: Path) -> None:
    import protobench.application.run_journal_recovery as rmod

    data = tmp_path / "data"
    data.mkdir()
    a = make_run(data, "run-g-a", clean=True)

    # Custom dest_dir that is itself a symlink is refused.
    real_target = tmp_path / "real-target"
    real_target.mkdir()
    link_dest = tmp_path / "link-dest"
    link_dest.symlink_to(real_target, target_is_directory=True)
    with pytest.raises(ValueError):
        export_run(a.run_dir, dest_dir=link_dest)

    # Intermediate symlink inside run_root or inside data_root chain is refused.
    outside_sub = tmp_path / "outside-sub"
    outside_sub.mkdir()
    (a.run_dir / "sub_link").symlink_to(outside_sub, target_is_directory=True)
    with pytest.raises(ValueError):
        export_run(a.run_dir, dest_dir=a.run_dir / "sub_link" / "exp")

    nested_data_link = data / "data_link"
    nested_data_link.symlink_to(outside_sub, target_is_directory=True)
    with pytest.raises(ValueError):
        export_run(a.run_dir, dest_dir=nested_data_link / "exp")

    # Valid nested custom subdir inside run_root succeeds; stale temp files are cleaned safely.
    nested_dest = a.run_dir / "nested" / "exp"
    b1 = export_run(a.run_dir, dest_dir=nested_dest)
    victim = tmp_path / "stale_victim.txt"
    victim.write_text("keep", encoding="utf-8")
    (nested_dest / ".rows.csv.old.tmp").write_bytes(b"stale")
    (nested_dest / ".long.csv.sym.tmp").symlink_to(victim)
    b2 = export_run(a.run_dir, dest_dir=nested_dest)
    assert b2.row_count == b1.row_count
    assert not (nested_dest / ".rows.csv.old.tmp").exists()
    assert (nested_dest / ".long.csv.sym.tmp").is_symlink()
    assert victim.read_text(encoding="utf-8") == "keep"

    # Atomic helpers refuse a symlink target right before os.replace (defense in depth).
    f_victim = tmp_path / "f_victim.csv"
    f_victim.write_text("old", encoding="utf-8")
    f_link = tmp_path / "f_link.csv"
    f_link.symlink_to(f_victim)
    with pytest.raises(ValueError):
        rmod._atomic_write_csv_chunks(f_link, iter(["a,b\n"]), bom=False, platform="linux")
    with pytest.raises(ValueError):
        rmod._atomic_copy_prefix(a.layout.journal, f_link, 50, platform="linux")
    assert f_victim.read_text(encoding="utf-8") == "old"


def test_extra_recording_flush_and_fallback_branches(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import protobench.infrastructure.run_recording as recmod

    d = tmp_path / "rec_cov"
    d.mkdir()
    (d / "run.json").write_text("{corrupt json", encoding="utf-8")
    clock = MutableClock(5_000_000)
    rec = RunRecording(d, clock=clock, flush_interval_s=0.05)
    assert rec.t0_mono_ns == 5_000_000

    orig_wb = rec._write_batch
    self_flush: list[bool] = []
    done_once = [False]

    def wrap_wb(batch: Any, cs: Any, rs: Any) -> Any:
        if not done_once[0]:
            done_once[0] = True
            self_flush.append(rec.flush_now())
        return orig_wb(batch, cs, rs)

    monkeypatch.setattr(rec, "_write_batch", wrap_wb)
    rec.record_sample(("r", "s"), 10, 1.0)
    assert rec.flush_now(timeout_s=2.0)
    assert self_flush == [True]

    def boom_line(*_a: Any, **_k: Any) -> str:
        raise ValueError("line render fail")

    monkeypatch.setattr(recmod, "_csv_sample_line", boom_line)
    assert rec.record_sample(("r", "s"), 20, 2.0) is False
    assert rec.close(timeout_s=2.0)


# --- Recheck residual P3-1 and P3-2 tests ----------------------------------------


def test_p3_axis_alignment_runner_and_journal_header_same_origin(tmp_path: Path) -> None:
    clock = MutableClock(1_000_000_000)
    header = JournalHeader(
        run_id="run-axis-align",
        t0_mono_ns=clock.monotonic_ns(),
        started_wall_ns=1_700_000_000_000_000_000,
        experiment_snapshot={"id": "exp-axis"},
        experiment_digest="b" * 64,
        bindings={},
    )
    j = RunJournalWriter.create(tmp_path, header=header, clock=clock, flush_interval_s=0.05)

    class AdvTimer:
        def __init__(self) -> None:
            self.items: list[tuple[int, int, Callable[[], None], Any]] = []
            self.seq = 0

        def call_at(self, t_ns: int, cb: Callable[[], None]) -> Any:
            self.seq += 1
            handle = type(
                "TH", (), {"cancelled": False, "cancel": lambda s: setattr(s, "cancelled", True)}
            )()
            self.items.append((t_ns, self.seq, cb, handle))
            return handle

        def advance_to(self, t_ns: int) -> None:
            clock.ns = t_ns
            for _ in range(1000):
                due = [e for e in self.items if not e[3].cancelled and e[0] <= clock.ns]
                if not due:
                    return
                e = min(due, key=lambda x: (x[0], x[1]))
                self.items.remove(e)
                e[3].cancelled = True
                e[2]()
            raise AssertionError("timer loop did not converge")

    timer = AdvTimer()

    class TxHandle:
        tx_id = 1
        status = TxStatus.QUEUED
        values: Mapping[str, Value] = {}

        def on_done(self, cb: Callable[[TransactionHandle], None]) -> None:
            self.cb = cb

        def cancel(self) -> None:
            pass

    class AxisSessionHandle:
        session_id = "s1"

        def protocol(self) -> object:
            from types import SimpleNamespace

            return SimpleNamespace(version=1, digest="d" * 16, default_timeout_ms=200)

        def send(self, *a: Any, **kw: Any) -> TxHandle:
            self.last_tx = TxHandle()
            return self.last_tx

        def release(self) -> None:
            pass

    jps = JournaledProgramService(clock, timer, j)
    # Setup work advances monotonic clock 50 ms after header t0 anchor before runner start.
    setup_offset_ns = 50_000_000
    clock.ns += setup_offset_ns
    jps.start(_active_doc(), {"r1": "s1"}, {"s1": AxisSessionHandle()})
    timer.advance_to(clock.monotonic_ns() + 20_000_000)
    assert j.flush_now(timeout_s=2.0)
    res = read_journal(j.layout.journal)
    runner_recs = [r for r in res.records if "runner_seq" in r.data]
    assert runner_recs
    runner_t0 = header.t0_mono_ns + setup_offset_ns
    # Reconstruct expected from runner journal entries directly.
    runner = jps.runner
    assert runner is not None
    entries = {e.seq: e for e in runner.journal}
    for rec in runner_recs:
        rseq = rec.data["runner_seq"]
        assert isinstance(rseq, int)
        entry = entries[rseq]
        expected = (runner_t0 - header.t0_mono_ns) + entry.run_ns
        assert rec.run_ns == expected, (rec.type, rec.run_ns, expected)
    # With initial state at runner-relative 0, aligned run_ns is exactly setup_offset_ns.
    first_state = next(r for r in runner_recs if r.data.get("runner_kind") == "state")
    assert first_state.run_ns == setup_offset_ns
    t_now = clock.monotonic_ns()
    row_seq = j.record_row(values={"x": 1.0}, t_mono_ns=t_now, row_id=1)
    assert row_seq > 0 and j.flush_now(timeout_s=2.0)
    res2 = read_journal(j.layout.journal)
    row_rec = next(r for r in res2.records if r.seq == row_seq)
    assert row_rec.run_ns == t_now - header.t0_mono_ns
    j.close(timeout_s=2.0)


@needs_symlinks
def test_p3_2_symlinked_ancestors_allowed_but_run_targets_still_safe(tmp_path: Path) -> None:
    real_parent = tmp_path / "real_parent"
    real_parent.mkdir()
    link_parent = tmp_path / "link_parent"
    link_parent.symlink_to(real_parent, target_is_directory=True)

    # data_root path passed through a symlinked ancestor (like macOS /tmp -> /private/tmp).
    data_root_via_link = link_parent / "runs_data"
    a = make_run(data_root_via_link, "run-sym-anc-a", rows=2, clean=True)
    b = make_run(data_root_via_link, "run-sym-anc-b", rows=3, clean=False)

    # Default <run>/export works when data_root is passed via symlinked ancestor path.
    b_def1 = export_run("run-sym-anc-a", data_root=data_root_via_link)
    assert b_def1.row_count == 2 and b_def1.rows_csv.is_file()
    b_def2 = export_run(Path(data_root_via_link) / "run-sym-anc-a", data_root=data_root_via_link)
    assert b_def2.row_count == 2

    # Custom external dest_dir under symlinked ancestor is resolved and written inside real dir.
    custom_via_link = link_parent / "custom_exports" / "out1"
    b_ext = export_run(a.run_dir, dest_dir=custom_via_link)
    assert b_ext.row_count == 2 and b_ext.rows_csv.is_file()
    assert b_ext.folder == (real_parent / "custom_exports" / "out1").resolve()
    assert b_ext.rows_csv.read_bytes() == b_def1.rows_csv.read_bytes()

    # Pre-symlinked individual target file in external dest is still refused and victim intact.
    victim = tmp_path / "victim_keep.csv"
    victim.write_text("DO NOT TOUCH", encoding="utf-8")
    ext_dir2_real = real_parent / "custom_exports" / "out2"
    ext_dir2_real.mkdir(parents=True)
    (ext_dir2_real / "rows.csv").symlink_to(victim)
    with pytest.raises(ValueError):
        export_run(a.run_dir, dest_dir=link_parent / "custom_exports" / "out2")
    assert victim.read_text(encoding="utf-8") == "DO NOT TOUCH"

    # All round-1 F1 escapes remain refused (with data_root passed via symlink path too).
    for bad in (
        b.run_dir,
        b.run_dir / "nested",
        data_root_via_link,
        a.run_dir,
        data_root_via_link.parent,
    ):
        with pytest.raises(ValueError):
            export_run(a.run_dir, data_root=data_root_via_link, dest_dir=bad)
    # <run>/export symlink to external victim dir still refused.
    victim_ext = tmp_path / "victim_export_ext"
    victim_ext.mkdir()
    export_link = a.run_dir / "export"
    for child in export_link.iterdir():
        child.unlink()
    export_link.rmdir()
    export_link.symlink_to(victim_ext, target_is_directory=True)
    with pytest.raises(ValueError):
        export_run(a.run_dir, data_root=data_root_via_link)
    assert list(victim_ext.iterdir()) == []
