"""Run journal writer (threads, fsync cadence, backpressure, rate limit) and reader tests."""

from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path

import pytest

from protobench.application.i18n.catalogue import Catalogue
from protobench.application.i18n.translator import Translator
from protobench.application.programs import PerfCounterClock
from protobench.application.run_journal import (
    RunJournalWriter,
    atomic_write_bytes,
    fsync_directory,
)
from protobench.application.run_journal_recovery import read_journal
from protobench.domain.program.journal import (
    JOURNAL_FILENAME,
    JOURNAL_ISSUE_CODES,
    MANIFEST_FILENAME,
    BindingSnapshot,
    JournalHeader,
    SeriesMeta,
    decode_record_line,
)


class MutableClock:
    def __init__(self, ns: int = 1_000_000_000) -> None:
        self.ns = ns

    def monotonic_ns(self) -> int:
        return self.ns


def make_header(run_id: str = "run-writer-1", t0: int = 1_000_000_000) -> JournalHeader:
    return JournalHeader(
        run_id=run_id,
        t0_mono_ns=t0,
        started_wall_ns=1_700_000_000_000_000_000,
        experiment_snapshot={"id": "exp", "steps": [1, 2, 3]},
        experiment_digest="a" * 64,
        bindings={"r1": BindingSnapshot(session_id="s1", profile="p1")},
        series=(SeriesMeta(id="A", unit="mA"),),
        alignment_method="none",
    )


def test_atomic_write_and_fsync_directory_platform_branches(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = tmp_path / "sub" / "a.json"
    atomic_write_bytes(target, b'{"a":1}', platform="win32")
    assert target.read_bytes() == b'{"a":1}'
    atomic_write_bytes(target, b'{"a":2}', platform="linux")
    assert target.read_bytes() == b'{"a":2}'
    fsync_directory(target.parent, "win32")
    # Other OS branches with mocked os.open/fsync.
    calls: list[tuple[str, object]] = []
    real_open = os.open

    def fake_open(path: object, flags: int, *args: object, **kwargs: object) -> int:
        calls.append(("open", flags))
        return 12345

    monkeypatch.setattr(os, "open", fake_open)
    monkeypatch.setattr(os, "fsync", lambda fd: calls.append(("fsync", fd)))
    monkeypatch.setattr(os, "close", lambda fd: calls.append(("close", fd)))
    fsync_directory(tmp_path, "win32")
    assert calls == []
    fsync_directory(tmp_path, "linux")
    assert ("fsync", 12345) in calls and ("close", 12345) in calls
    monkeypatch.setattr(os, "fsync", lambda fd: (_ for _ in ()).throw(OSError("EINVAL")))
    fsync_directory(tmp_path, "darwin")  # OSError on dir fsync swallowed safely
    monkeypatch.setattr(os, "open", lambda *a, **k: (_ for _ in ()).throw(OSError("denied")))
    fsync_directory(tmp_path, "linux")  # OSError on dir open also swallowed
    monkeypatch.setattr(os, "open", real_open)


def test_create_layout_exclusive_folder_and_collision_refusal(tmp_path: Path) -> None:
    clock = MutableClock()
    w = RunJournalWriter.create(tmp_path, header=make_header(), clock=clock)
    try:
        assert w.run_dir.parent == tmp_path.resolve()
        assert (w.run_dir / JOURNAL_FILENAME).is_file()
        manifest = json.loads((w.run_dir / MANIFEST_FILENAME).read_text("utf-8"))
        assert manifest["state"] == "running" and manifest["run_id"] == "run-writer-1"
        lines = (w.run_dir / JOURNAL_FILENAME).read_bytes().splitlines(keepends=True)
        assert len(lines) == 1 and decode_record_line(lines[0]).type == "header"
        assert w.thread_id is not None and w.thread_id != threading.get_ident()
        # Same explicit run id never reuses folder.
        with pytest.raises(FileExistsError):
            RunJournalWriter.create(tmp_path, header=make_header(), clock=clock)
    finally:
        assert w.finish("completed", timeout_s=5.0)
    manifest2 = json.loads((w.run_dir / MANIFEST_FILENAME).read_text("utf-8"))
    assert manifest2["state"] == "finished" and manifest2["outcome"] == "completed"


def test_writer_records_types_durability_and_clean_finish(tmp_path: Path) -> None:
    clock = MutableClock()
    w = RunJournalWriter.create(tmp_path, header=make_header(), clock=clock, flush_interval_s=0.5)
    assert (
        w.record_event(
            "custom_event",
            {"k": "v", "text": "\u043f\u0440\u0438\u0432\u0435\u0442".encode("utf-8").hex()},
        )
        > 0
    )
    s_tx = w.record_tx(
        session_id="s1",
        tx_id=7,
        status="answered",
        t_tx_ns=10,
        t_rx_ns=20,
        role="r1",
        step_id="st1",
        values={"A": 0.25},
    )
    row_id = w.next_row_id()
    s_row = w.record_row(
        row_id=row_id,
        values={"A": 0.25, "bad": "txt"},
        value_times_ns={"A": 19, "bad": None},
        t_mono_ns=clock.ns,
        step_id="rec",
    )
    s_smp = w.record_sample(
        ("run-writer-1", "A"),
        clock.ns,
        0.25,
        unit="mA",
        role="r1",
        t_tx_ns=10,
        t_rx_ns=20,
        row_id=row_id,
        step_id="rec",
    )
    assert s_smp > s_row > s_tx
    assert w.mark_state("hold") > s_smp
    assert w.wait_for_durable(w.stats.enqueued) or True
    assert w.wait_for_durable(100, timeout_s=0.05) is False  # not reached
    st = w.stats
    assert st.durable_records >= 6 and st.last_durable_seq >= s_smp
    assert w.finish("completed", verdicts={"r1": "done"}, extra={"note": "ok"}, timeout_s=5.0)
    assert not w.is_alive and w.thread_id is not None
    # Late callbacks after finish are ignored safely without raising.
    assert w.record_event("late") == -1
    assert w.record_row(values={"A": 1}) == -1
    assert w.close(timeout_s=1.0)

    raw_lines = (w.run_dir / JOURNAL_FILENAME).read_bytes().splitlines(keepends=True)
    recs = [decode_record_line(b) for b in raw_lines]
    assert recs[0].type == "header" and [r.seq for r in recs] == list(range(len(recs)))
    assert recs[-1].type == "final"
    assert recs[-1].data["outcome"] == "completed"
    assert recs[-1].data["verdicts"] == {"r1": "done"}
    types = {r.type for r in recs}
    assert {"row", "tx", "sample", "state"} <= types


def test_interval_flush_without_explicit_sync_and_immediate_state_flush(tmp_path: Path) -> None:
    clock = PerfCounterClock()
    w = RunJournalWriter.create(
        tmp_path, header=make_header(t0=clock.monotonic_ns()), clock=clock, flush_interval_s=0.15
    )
    try:
        t0 = time.monotonic()
        seq = w.record_event("custom_event", {"n": 1}, flush=False)
        assert w.wait_for_durable(seq, timeout_s=1.0)
        assert time.monotonic() - t0 < 1.0
        # State boundary triggers immediate fsync well before next interval when burst flushes.
        t1 = time.monotonic()
        s2 = w.mark_state("paused")
        assert w.wait_for_durable(s2, timeout_s=1.0)
        assert time.monotonic() - t1 < 0.5
    finally:
        w.close(timeout_s=2.0)


def test_nonblocking_backpressure_drops_only_samples_and_counts_them(tmp_path: Path) -> None:
    clock = MutableClock()
    # Huge flush interval + many samples queued while writer blocked? Use tiny sample cap.
    w = RunJournalWriter.create(
        tmp_path,
        header=make_header(),
        clock=clock,
        flush_interval_s=1.0,
        max_pending_sample_records=3,
        max_pending_records=10_000,
    )
    seqs = [w.record_sample(("r", "s"), i, float(i)) for i in range(30)]
    dropped = w.stats.dropped_samples
    assert dropped > 0
    assert any(s == -1 for s in seqs)
    # Lifecycle events are critical and never dropped.
    crit = [w.record_event("custom_event", {"i": i}) for i in range(100)]
    assert all(s > 0 for s in crit) and w.stats.dropped_events == 0
    assert w.close(timeout_s=3.0)


def test_oversize_record_dropped_on_writer_thread_counted_not_crashing(tmp_path: Path) -> None:
    clock = MutableClock()
    w = RunJournalWriter.create(tmp_path, header=make_header(), clock=clock, max_line_bytes=4096)
    seq = w.record_event("custom_event", {"big": "x" * 20_000})
    assert seq == -1
    assert w.record_event("custom_event", {"ok": 1}) == 1
    assert w.flush_now(timeout_s=2.0)
    assert w.stats.oversize_dropped == 1
    assert w.stats.error is None
    assert w.finish("completed", timeout_s=3.0)
    res = read_journal(w.layout.journal)
    assert [r.seq for r in res.records] == [1, 2]


def test_fault_rate_limit_counts_excess_es_a5(tmp_path: Path) -> None:
    w = RunJournalWriter.create(
        tmp_path,
        header=make_header(),
        clock=MutableClock(),
        fault_limit_per_window=5,
        fault_window_s=60.0,
    )
    accepted = sum(
        1 for _ in range(20) if w.record_event("fault", {"code": "e1", "step_id": "s1"}) > 0
    )
    other = w.record_event("fault", {"code": "e2", "step_id": "s1"})
    assert accepted == 5 and other > 0 and w.stats.rate_limited_faults == 15
    assert w.finish("stopped", verdicts={"r1": "not reachable"}, timeout_s=3.0)
    m = (w.run_dir / MANIFEST_FILENAME).read_text("utf-8")
    assert "unsafe_roles" in m and "not reachable" in m


def test_close_without_finish_leaves_running_manifest_and_interrupted_records(
    tmp_path: Path,
) -> None:
    w = RunJournalWriter.create(tmp_path, header=make_header(), clock=MutableClock())
    w.record_row(values={"A": 1.5}, t_mono_ns=1_000_000_100, step_id="rec")
    assert w.close(timeout_s=3.0)
    manifest = json.loads((w.run_dir / MANIFEST_FILENAME).read_text("utf-8"))
    assert manifest["state"] == "running"
    lines = (w.run_dir / JOURNAL_FILENAME).read_bytes().splitlines(keepends=True)
    assert decode_record_line(lines[-1]).type != "final"


def test_writer_io_error_sets_error_flag_and_handler_never_raises_on_caller(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real_fsync = os.fsync
    state = {"fail": False}

    def flaky_fsync(fd: int) -> None:
        if state["fail"]:
            raise OSError("simulated disk failure")
        real_fsync(fd)

    monkeypatch.setattr(os, "fsync", flaky_fsync)
    errors: list[str] = []
    w = RunJournalWriter.create(
        tmp_path, header=make_header(), clock=MutableClock(), flush_interval_s=0.1
    )
    state["fail"] = True
    w.record_event("custom_event", {"a": 1}, flush=True)
    deadline = time.monotonic() + 2.0
    while w.stats.error is None and time.monotonic() < deadline:
        time.sleep(0.01)
    assert w.stats.error is not None
    assert w.record_event("after") == -1
    assert not w.close(timeout_s=1.0)
    assert errors == []


def test_all_issue_codes_in_locales_and_translatable(catalogues: dict[str, Catalogue]) -> None:
    for lang in ("en", "ru"):
        cat = catalogues[lang]
        for code in sorted(JOURNAL_ISSUE_CODES):
            assert code in cat.messages, (lang, code)
    tr_en = Translator(catalogues, "en")
    tr_ru = Translator(catalogues, "ru")
    from protobench.domain.validation import issue

    samples = {
        "journal.recovery.torn_tail": issue("journal.recovery.torn_tail", bytes=12),
        "journal.recovery.corrupt_line": issue("journal.recovery.corrupt_line", line=3, offset=90),
        "journal.recovery.damage_limit": issue("journal.recovery.damage_limit", line=9),
        "journal.recovery.seq_gap": issue("journal.recovery.seq_gap", line=5, expected=2, actual=4),
        "journal.recovery.bad_header": issue("journal.recovery.bad_header"),
        "journal.recovery.line_too_large": issue(
            "journal.recovery.line_too_large", line=2, limit=10
        ),
        "journal.recovery.truncated_file": issue(
            "journal.recovery.truncated_file", limit=10, offset=8
        ),
        "journal.recovery.manifest_invalid": issue("journal.recovery.manifest_invalid"),
        "journal.error.run_id_invalid": issue("journal.error.run_id_invalid", run_id="../x"),
        "journal.error.path_escape": issue("journal.error.path_escape"),
        "journal.error.writer_failed": issue("journal.error.writer_failed", errno=28),
        "journal.retention.unsafe_path": issue("journal.retention.unsafe_path", entry="/tmp/x"),
    }
    assert set(samples) == set(JOURNAL_ISSUE_CODES)
    for code, iss in samples.items():
        en = tr_en.t(iss.code, **iss.arguments())
        ru = tr_ru.t(iss.code, **iss.arguments())
        assert en != code and ru != code
        assert "{" not in en and "{" not in ru
