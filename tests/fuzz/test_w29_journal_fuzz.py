"""Hypothesis property, hostile-stream and stateful fuzz for W29 journal/store/CSV.

Profiles and example counts come from ``tests/conftest.py``
(``PROTOBENCH_FUZZ_PROFILE`` quick/full and ``PROTOBENCH_FUZZ_EXAMPLES``).
Full-profile proof uses fresh seeds at ``-n 0`` and ``-n 2 --dist loadfile``.
"""

from __future__ import annotations

import csv
import io
import shutil
import tempfile
from pathlib import Path
from typing import Any, cast

import pytest
from hypothesis import example, given
from hypothesis import strategies as st
from hypothesis.stateful import RuleBasedStateMachine, invariant, precondition, rule

from protobench.application.programs import PerfCounterClock
from protobench.application.run_journal import RunJournalWriter, new_run_id
from protobench.application.run_journal_recovery import (
    RecoveryScanner,
    export_run,
    read_journal,
)
from protobench.application.series_store import SeriesStore
from protobench.domain.program.journal import (
    JournalHeader,
    JournalRecord,
    SeriesKey,
    decode_record_line,
    encode_record,
    format_csv_number,
    is_valid_run_id,
    make_row_record,
    render_csv_row,
    safe_csv_text,
    validate_run_id,
)
from protobench.infrastructure.run_recording import (
    RetentionPolicy,
    enforce_retention,
)

_TEXT_ALPHABET = st.characters(blacklist_categories=cast("Any", ("Cs",)))
_TEXT_STRATEGY = st.one_of(
    st.text(alphabet=_TEXT_ALPHABET, max_size=60).map(lambda s: f"={s}"),
    st.text(alphabet="abcXYZ012=+-@ ,;\"'\t\r\n\\\n", max_size=80),
)
_VALUE_STRATEGY = st.one_of(
    st.none(),
    st.booleans(),
    st.integers(min_value=-(10**15), max_value=10**15),
    st.floats(allow_nan=False, allow_infinity=False, min_value=-1e12, max_value=1e12),
    st.text(alphabet='ab=,-"\n', max_size=20),
)
_RECORD_TYPES = st.sampled_from(
    [
        "header",
        "event",
        "step",
        "state",
        "tx",
        "row",
        "sample",
        "fault",
        "cleanup",
        "final",
        "custom1",
    ]
)


def _record_strategy() -> st.SearchStrategy[JournalRecord]:
    return st.builds(
        JournalRecord,
        seq=st.integers(min_value=0, max_value=10**9),
        type=_RECORD_TYPES,
        run_ns=st.integers(min_value=-(10**15), max_value=10**15),
        wall_ns=st.integers(min_value=-(10**15), max_value=10**15),
        data=st.dictionaries(
            st.text(alphabet="abc_k1", min_size=1, max_size=8),
            _VALUE_STRATEGY,
            max_size=8,
        ),
    )


@given(_record_strategy())
def test_record_framing_roundtrip(rec: JournalRecord) -> None:
    line = encode_record(rec)
    assert line.endswith(b"\n") and b"\n" not in line[:-1]
    back = decode_record_line(line)
    assert back.seq == rec.seq and back.type == rec.type
    assert back.run_ns == rec.run_ns and back.wall_ns == rec.wall_ns
    assert dict(back.data) == dict(rec.data)
    assert encode_record(back) == line


@given(
    text=_TEXT_STRATEGY,
    num=st.one_of(
        st.integers(min_value=-(10**9), max_value=10**9),
        st.floats(allow_nan=False, allow_infinity=False, min_value=-1e9, max_value=1e9),
    ),
    delimiter=st.sampled_from([",", ";", "\t"]),
)
@example("=SUM(A1:B2)\n@cmd", 1.0, ",")
@example("\t-1+2", -5.25, ";")
def test_csv_cells_formula_safe_and_roundtrip(text: str, num: float, delimiter: str) -> None:
    safe = safe_csv_text(text)
    if text.startswith(("\t", "\n", "\r")) or text.lstrip().startswith(("=", "+", "-", "@")):
        assert safe == "'" + text
    num_cell = format_csv_number(num)
    assert num_cell == "" or not num_cell.startswith("'")
    row = render_csv_row((safe, num_cell, format_csv_number(None)), delimiter)
    back = next(csv.reader(io.StringIO(row, newline=""), delimiter=delimiter))
    assert back == [safe, num_cell, ""]


@given(run_id=st.text(max_size=140))
def test_run_id_validation_never_allows_separators(run_id: str) -> None:
    ok = is_valid_run_id(run_id)
    if ok:
        assert validate_run_id(run_id) == run_id
        assert "/" not in run_id and "\\" not in run_id and run_id not in (".", "..")
        assert not run_id.startswith((".", "-"))
    else:
        with pytest.raises(ValueError):
            validate_run_id(run_id)


def _hostile_lines() -> list[bytes]:
    h = JournalHeader("run-fz", 0, 1, {"id": "x"}, "d" * 64, {})
    hdr = JournalRecord(0, "header", 0, 1, h.to_data())
    lines = [encode_record(hdr)]
    for i in range(1, 5):
        row = make_row_record(i, i * 10, "s", {"a": i}, {"a": i * 10}, 0)
        lines.append(encode_record(JournalRecord(i, "row", i * 10, 100 + i, row.to_data())))
    return lines


@given(
    ops=st.lists(
        st.tuples(st.integers(min_value=0, max_value=8), st.integers(min_value=0, max_value=255)),
        min_size=0,
        max_size=10,
    ),
    extra=st.lists(_TEXT_STRATEGY, min_size=0, max_size=4),
    policy=st.sampled_from(["skip", "stop"]),
)
@example(ops=[], extra=[], policy="skip")
@example(ops=[(0, 255), (0, 0)], extra=["../../escape"], policy="skip")
def test_hostile_torn_garbage_journal_never_raises_and_bounded(
    tmp_path: Path, ops: list[tuple[int, int]], extra: list[str], policy: str
) -> None:
    buf = bytearray(b"".join(_hostile_lines()))
    for idx, val in ops:
        if 0 <= idx < len(buf):
            buf[idx] ^= (val | 1) & 0xFF
    for s in extra:
        buf.extend(b"\n" + s.encode("utf-8", errors="replace")[:500])
    if buf and ops and ops[-1][0] % 2 == 0:
        del buf[ops[-1][1] % len(buf) :]
    p = tmp_path / "hostile.jsonl"
    p.write_bytes(bytes(buf))
    res = read_journal(
        p,
        max_line_bytes=8192,
        max_corrupt_records=3,
        max_read_bytes=65536,
        max_issues=32,
        damage_policy=policy,
    )
    assert len(res.issues) <= 32 and res.total_issues >= len(res.issues)
    assert res.corrupt_lines <= (1 if policy == "stop" else 4)
    for rec in res.records:
        line = encode_record(rec)
        assert decode_record_line(line).seq == rec.seq

    scanner_root = tmp_path / "root"
    rdir = scanner_root / "run-hostile"
    rdir.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(p, rdir / "journal.jsonl")
    rep = RecoveryScanner(
        scanner_root, max_line_bytes=8192, max_corrupt_records=3, max_read_bytes=65536
    ).scan()
    for summary in rep.runs:
        assert summary.folder.resolve().parent == scanner_root.resolve()


@given(
    values=st.lists(
        st.floats(allow_nan=False, allow_infinity=False, min_value=-100.0, max_value=100.0),
        min_size=0,
        max_size=50,
    ),
    cursor=st.integers(min_value=0, max_value=80),
    limit=st.integers(min_value=0, max_value=20),
)
@example(values=[0.0, 0.0], cursor=3, limit=0)
@example(values=[0.0, 0.0], cursor=5, limit=10)
def test_slice_cursor_identity_property(values: list[float], cursor: int, limit: int) -> None:
    store = SeriesStore(max_points_per_series=32, chunk_size=8)
    key = ("run", "s")
    for i, v in enumerate(values):
        store.append(key, i, v)
    s = store.slice(key, cursor, limit=limit)
    start = max(cursor, s.first_available_cursor)
    assert s.next_cursor == min(s.end_cursor, start + len(s.points))
    assert len(s.points) <= limit
    assert s.next_cursor >= min(s.end_cursor, cursor) or cursor > s.end_cursor


class _ListSink:
    def __init__(self) -> None:
        self.items: list[tuple[SeriesKey, int, float]] = []

    def append(self, key: SeriesKey, t_ns: int, value: float) -> None:
        self.items.append((key, t_ns, value))


class SeriesStoreMachine(RuleBasedStateMachine):
    def __init__(self) -> None:
        super().__init__()
        self.sink = _ListSink()
        self.store = SeriesStore(max_points_per_series=32, chunk_size=8, sink=self.sink)
        self.keys: list[SeriesKey] = [("run-1", "a"), ("run-1", "b"), ("s2", "a")]
        self.accepted: dict[SeriesKey, list[tuple[int, float]]] = {k: [] for k in self.keys}
        self.last_t: dict[SeriesKey, int] = {k: -(10**18) for k in self.keys}

    @rule(
        ki=st.integers(min_value=0, max_value=2),
        dt=st.integers(min_value=-3, max_value=20),
        val=st.integers(min_value=-100, max_value=100),
    )
    def append_point(self, ki: int, dt: int, val: int) -> None:
        key = self.keys[ki]
        t = self.last_t[key] + dt
        prev_t = self.last_t[key]
        had_prior = len(self.accepted[key]) > 0
        expected_ok = (not had_prior) or (t >= prev_t)
        ok = self.store.append(key, t, float(val))
        assert ok == expected_ok
        if ok:
            self.last_t[key] = t
            self.accepted[key].append((t, float(val)))
            assert self.sink.items[-1] == (key, t, float(val))
        assert self.store.count(key) <= 32

    @rule(
        ki=st.integers(min_value=0, max_value=2),
        cur_delta=st.integers(min_value=-10, max_value=40),
        lim=st.integers(min_value=0, max_value=15),
    )
    def slice_incremental(self, ki: int, cur_delta: int, lim: int) -> None:
        key = self.keys[ki]
        cursor = max(0, len(self.accepted[key]) + cur_delta)
        s = self.store.slice(key, cursor, limit=lim)
        start = max(cursor, s.first_available_cursor)
        expected_count = max(0, min(lim, s.end_cursor - start))
        assert len(s.points) == expected_count
        assert s.next_cursor == min(s.end_cursor, start + len(s.points))
        if not s.evicted_before:
            retained = self.accepted[key][s.first_available_cursor :]
            off = start - s.first_available_cursor
            assert list(s.points) == retained[off : off + len(s.points)]

    @invariant()
    def memory_capped(self) -> None:
        assert self.store.stats.retained_points <= 32 * len(self.keys)
        assert len(self.sink.items) == sum(len(v) for v in self.accepted.values())


class JournalRecoveryMachine(RuleBasedStateMachine):
    """One journal per instance: appends, flush, retention, one crash/finish + recovery."""

    def __init__(self) -> None:
        super().__init__()
        self.base = Path(tempfile.mkdtemp(prefix="w29-sm-"))
        self.clock = PerfCounterClock()
        self.run_id = new_run_id()
        t0 = self.clock.monotonic_ns()
        hdr = JournalHeader(self.run_id, t0, 1_700_000_000_000_000_000, {"id": "sm"}, "d" * 64, {})
        self.w = RunJournalWriter.create(
            self.base, header=hdr, clock=self.clock, flush_interval_s=0.2
        )
        self.rows_enqueued = 0
        self.closed = False
        self.clean_finished = False
        self.exported = False

    @precondition(lambda self: not self.closed)
    @rule(n=st.integers(min_value=1, max_value=5))
    def add_rows(self, n: int) -> None:
        for _ in range(n):
            rid = self.rows_enqueued + 1
            self.w.record_row(
                values={"a": float(rid), "t": "text"},
                t_mono_ns=self.clock.monotonic_ns(),
                step_id="s",
                row_id=rid,
            )
            self.rows_enqueued += 1

    @precondition(lambda self: not self.closed)
    @rule(msg=st.text(alphabet="ab=,;-\n", max_size=30))
    def add_event(self, msg: str) -> None:
        self.w.record_event("event", {"msg": msg})

    @precondition(lambda self: not self.closed)
    @rule()
    def flush(self) -> None:
        assert self.w.flush_now(timeout_s=2.0)

    @precondition(lambda self: not self.closed)
    @rule()
    def retention_protects_active(self) -> None:
        pol = RetentionPolicy(max_runs=0, max_age_s=0.0, max_total_bytes=0)
        rep = enforce_retention(self.base, pol, active_run_ids={self.run_id}, now_wall_ns=10**20)
        assert self.run_id not in rep.removed and self.w.run_dir.is_dir()

    @precondition(lambda self: not self.closed)
    @rule(clean=st.booleans())
    def end_run(self, clean: bool) -> None:
        assert self.w.flush_now(timeout_s=2.0)
        if clean:
            assert self.w.finish("completed", verdicts={"r1": "done"}, timeout_s=3.0)
            self.clean_finished = True
        else:
            assert self.w.close(timeout_s=3.0)
        self.closed = True

    @precondition(lambda self: self.closed and not self.exported)
    @rule()
    def verify_recovery_and_export(self) -> None:
        scanner = RecoveryScanner(self.base)
        recs = scanner.recoverable_runs()
        ids = [r.run_id for r in recs]
        assert (self.run_id in ids) == (not self.clean_finished)
        summary = next(r for r in scanner.scan().runs if r.run_id == self.run_id)
        res = read_journal(summary.journal_path)
        rows = res.rows()
        assert len(rows) == self.rows_enqueued  # no critical row ever lost
        assert [r.row_id for r in rows] == list(range(1, len(rows) + 1))
        b = export_run(summary)
        assert b.clean_finished == self.clean_finished and b.row_count == len(rows)
        self.exported = True

    @rule()
    def idle_step(self) -> None:
        assert self.rows_enqueued >= 0

    @invariant()
    def counters_consistent(self) -> None:
        assert self.w.stats.error is None

    def teardown(self) -> None:
        if not self.closed:
            self.w.close(timeout_s=3.0)
        shutil.rmtree(self.base, ignore_errors=True)


TestSeriesStoreMachine = SeriesStoreMachine.TestCase
TestJournalRecoveryMachine = JournalRecoveryMachine.TestCase
