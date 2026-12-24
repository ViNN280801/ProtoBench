"""ES T13: real child process kill in the middle of a run (ES line 1539).

Acceptance: "Crash in the middle (the process is killed): The journal is readable up
to at most 1 s before the kill; the run is offered for export on restart."

Measurement design:
- Child writes ``row`` records continuously (~10 ms cadence) after initial durable
  sync marker; ``RunJournalWriter`` stamps each record's ``wall_ns`` at enqueue time
  with ``time.time_ns()``. Child uses default flush/fsync interval (0.25 s < 1 s) and
  performs NO explicit flushes after the ready signal, so the test exercises the
  autonomous writer-thread crash-safety cadence.
- Parent waits past several fsync windows (observing new durable rows on disk), reads
  ``t_kill_wall_ns = time.time_ns()`` immediately before portable ``proc.kill()``
  (SIGKILL on POSIX / TerminateProcess on Windows) and ``proc.wait()``.
- Fresh scanner in parent finds run in ``recoverable_runs()``; last committed row's
  ``wall_ns`` is within <= 1.0 s of ``t_kill_wall_ns`` (same wall clock domain across
  parent and child). Committed row ids form a contiguous prefix with zero gaps.
"""

from __future__ import annotations

import csv
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from protobench.application.programs import PerfCounterClock
from protobench.application.run_journal import RunJournalWriter, new_run_id
from protobench.application.run_journal_recovery import RecoveryScanner, export_run, read_journal
from protobench.domain.program.journal import (
    DEFAULT_FLUSH_INTERVAL_S,
    LONG_CSV_HEADER,
    JournalHeader,
    RunStatusClass,
    decode_record_line,
)

SRC_DIR = Path(__file__).resolve().parents[2] / "src"

CHILD_CODE = r"""
import sys
import time
from pathlib import Path

sys.path.insert(0, sys.argv[4])
from protobench.application.programs import PerfCounterClock
from protobench.application.run_journal import RunJournalWriter
from protobench.domain.program.journal import BindingSnapshot, JournalHeader

data_root = Path(sys.argv[1])
ready = Path(sys.argv[2])
run_id = sys.argv[3]

clock = PerfCounterClock()
t0 = clock.monotonic_ns()
wall0 = time.time_ns()
header = JournalHeader(
    run_id=run_id,
    t0_mono_ns=t0,
    started_wall_ns=wall0,
    experiment_snapshot={"id": "exp-t13", "name": "kill test"},
    experiment_digest="a" * 64,
    bindings={"r1": BindingSnapshot(session_id="s1", profile="p")},
)
w = RunJournalWriter.create(data_root, header=header, clock=clock)
row_id = 0
for i in range(25):
    row_id += 1
    now = clock.monotonic_ns()
    w.record_row(
    values={"a": float(i)},
    value_times_ns={"a": now},
    t_mono_ns=now,
    row_id=row_id,
    step_id="s1",
)
if not w.flush_now(timeout_s=5.0):
    sys.exit(9)
ready.write_text(str(time.time_ns()), encoding="utf-8")

deadline = time.monotonic() + 30.0
while time.monotonic() < deadline:
    row_id += 1
    now = clock.monotonic_ns()
    w.record_row(
    values={"a": float(row_id) * 0.5},
    value_times_ns={"a": now},
    t_mono_ns=now,
    row_id=row_id,
    step_id="s1",
)
    time.sleep(0.01)
sys.exit(3)
"""


def _child_env() -> dict[str, str]:
    env = dict(os.environ)
    env.pop("TMPDIR", None)
    return env


def test_t13_killed_process_journal_readable_to_at_most_1s_and_offered_for_export(
    tmp_path: Path,
) -> None:
    assert DEFAULT_FLUSH_INTERVAL_S <= 1.0
    run_id = new_run_id()
    ready = tmp_path / "ready.marker"
    proc = subprocess.Popen(
        [sys.executable, "-c", CHILD_CODE, str(tmp_path), str(ready), run_id, str(SRC_DIR)],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=_child_env(),
    )
    try:
        deadline = time.monotonic() + 20.0
        while time.monotonic() < deadline:
            if ready.is_file() and ready.stat().st_size > 0:
                break
            if proc.poll() is not None:
                out, err = proc.communicate(timeout=5)
                pytest.fail(f"child exited early rc={proc.returncode}: {out!r} {err!r}")
            time.sleep(0.02)
        assert ready.is_file() and ready.stat().st_size > 0, "child never signalled ready"
        ready_wall_ns = int(ready.read_text("utf-8").strip())

        # Run past at least 4 default fsync windows and observe durable growth.
        run_dir = tmp_path / run_id
        journal_path = run_dir / "journal.jsonl"
        rows_at_ready = len(read_journal(journal_path).rows())
        settle_deadline = time.monotonic() + 4.0
        grew = False
        while time.monotonic() < settle_deadline:
            time.sleep(0.05)
            cur_rows = read_journal(journal_path).rows()
            if len(cur_rows) >= rows_at_ready + 25:
                grew = True
                break
        assert grew, "journal did not grow beyond initial flushed rows"

        t_kill_before = time.time_ns()
        proc.kill()  # SIGKILL on POSIX, TerminateProcess on Windows
        proc.wait(timeout=10)
        t_kill_after = time.time_ns()
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=10)

    assert proc.returncode != 0
    scanner = RecoveryScanner(tmp_path)
    recoverable = scanner.recoverable_runs()
    assert [r.run_id for r in recoverable] == [run_id]
    summary = recoverable[0]
    assert summary.status is RunStatusClass.INTERRUPTED and summary.header is not None

    res = read_journal(summary.journal_path)
    assert res.header is not None and not res.is_clean_finished and res.final_record is None
    rows = res.rows()
    assert len(rows) >= 25
    assert [r.row_id for r in rows] == list(range(1, len(rows) + 1))

    last_wall_ns = res.records[-1].wall_ns
    t_kill_mid = (t_kill_before + t_kill_after) // 2
    loss_ns = t_kill_mid - last_wall_ns
    loss_s = loss_ns / 1_000_000_000.0
    print(
        f"\nT13_KILL_EVIDENCE run_id={run_id} rows_durable={len(rows)} "
        f"loss_seconds={loss_s:.6f} kill_before_ns={t_kill_before} "
        f"last_record_wall_ns={last_wall_ns} returncode={proc.returncode}"
    )
    assert last_wall_ns >= ready_wall_ns - 50_000_000
    assert -0.05 <= loss_s <= 1.0, f"journal loss {loss_s:.4f}s exceeded ES T13 1.0s bound"

    bundle = export_run(summary)
    assert bundle.clean_finished is False and bundle.row_count == len(rows)
    re_read = read_journal(bundle.journal_jsonl)
    assert re_read.header is not None and len(re_read.records) == len(res.records)
    with open(bundle.rows_csv, encoding="utf-8", newline="") as f:
        csv_rows = list(csv.reader(f))
    assert len(csv_rows) - 1 == len(rows) and csv_rows[0][:2] == ["row", "t_s"]
    with open(bundle.long_csv, encoding="utf-8", newline="") as f:
        long_rows = list(csv.reader(f))
    assert tuple(long_rows[0]) == LONG_CSV_HEADER

    # Every line of the verified exported journal prefix decodes strictly (round-trip).
    raw_export = bundle.journal_jsonl.read_bytes()
    assert raw_export.endswith(b"\n")
    for line in raw_export.splitlines(keepends=True):
        decode_record_line(line)


def test_clean_finish_not_offered_on_restart_and_torn_tail_tolerated(tmp_path: Path) -> None:
    clock = PerfCounterClock()
    rid_clean = new_run_id()
    h = JournalHeader(
        run_id=rid_clean,
        t0_mono_ns=clock.monotonic_ns(),
        started_wall_ns=time.time_ns(),
        experiment_snapshot={"id": "clean"},
        experiment_digest="c" * 64,
        bindings={},
    )
    w = RunJournalWriter.create(tmp_path, header=h, clock=clock)
    w.record_row(values={"a": 1.0}, row_id=1, step_id="s")
    assert w.finish("stopped", verdicts={}, timeout_s=5.0)

    rid_crash = new_run_id()
    h2 = JournalHeader(
        run_id=rid_crash,
        t0_mono_ns=clock.monotonic_ns(),
        started_wall_ns=time.time_ns() + 1000,
        experiment_snapshot={"id": "crash"},
        experiment_digest="d" * 64,
        bindings={},
    )
    w2 = RunJournalWriter.create(tmp_path, header=h2, clock=clock)
    w2.record_row(values={"a": 2.0}, row_id=1, step_id="s")
    assert w2.close(timeout_s=5.0)
    # Simulate additional torn bytes at end of journal (partial line after a power cut).
    jpath = w2.layout.journal
    with open(jpath, "ab") as f:
        f.write(b'{"v":1,"seq":2,"type":"row","run_ns":12')
        f.flush()
        os.fsync(f.fileno())

    scanner = RecoveryScanner(tmp_path)
    ids = [r.run_id for r in scanner.recoverable_runs()]
    assert ids == [rid_crash] and rid_clean not in ids
    clean_summary = next(r for r in scanner.scan().runs if r.run_id == rid_clean)
    assert clean_summary.status is RunStatusClass.CLEAN and clean_summary.outcome == "stopped"
    b_clean = export_run(rid_clean, data_root=tmp_path)
    assert b_clean.clean_finished and b_clean.row_count == 1
    b_crash = export_run(rid_crash, data_root=tmp_path)
    assert b_crash.row_count == 1 and b_crash.clean_finished is False
