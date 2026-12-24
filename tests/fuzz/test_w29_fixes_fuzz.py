"""Additional W29 review-fix fuzz invariants: hostile numerics, torn/dup seq, durability ack."""

from __future__ import annotations

import json
import math
import shutil
import tempfile
import time
import zlib
from pathlib import Path

from hypothesis import example, given
from hypothesis import strategies as st

from protobench.application.programs import PerfCounterClock
from protobench.application.run_journal import RunJournalWriter
from protobench.application.run_journal_recovery import RecoveryScanner, read_journal
from protobench.domain.program.journal import (
    JOURNAL_FORMAT,
    JOURNAL_VERSION,
    JournalHeader,
    JournalRecord,
    encode_record,
)

_HOSTILE_NUMBERS = st.one_of(
    st.integers(min_value=-(10**420), max_value=10**420),
    st.floats(allow_nan=True, allow_infinity=True),
    st.text(max_size=120),
    st.lists(st.integers(min_value=-(10**30), max_value=10**30), max_size=6),
    st.none(),
    st.booleans(),
)
_HEADER_FIELDS = st.sampled_from(
    ["time_scale", "t0_mono_ns", "started_wall_ns", "version", "run_id", "clock", "bindings"]
)


def _envelope_with_raw_data(data_json: bytes, seq: int = 0) -> bytes:
    body = (
        b'{"data":'
        + data_json
        + f',"run_ns":0,"seq":{seq},"type":"header","v":1,"wall_ns":1'.encode("ascii")
        + b"}"
    )
    crc = f"{zlib.crc32(body) & 0xFFFFFFFF:08x}"
    return b'{"crc":"' + crc.encode("ascii") + b'",' + body[1:] + b"\n"


@st.composite
def _hostile_line(draw: st.DrawFn) -> bytes:
    field = draw(_HEADER_FIELDS)
    val = draw(_HOSTILE_NUMBERS)
    h = JournalHeader("run-hostile", 10, 1_700_000_000, {"id": "x"}, "a" * 64, {}).to_data()
    h[field] = val
    if isinstance(val, float) and (math.isnan(val) or math.isinf(val)):
        tok = b"NaN" if math.isnan(val) else (b"Infinity" if val > 0 else b"-Infinity")
        rest = {k: v for k, v in h.items() if k != field}
        rest_bytes = json.dumps(rest, sort_keys=True, allow_nan=False).encode("utf-8")
        data_json = b"{" + json.dumps(field).encode("ascii") + b":" + tok + b"," + rest_bytes[1:]
    else:
        data_json = json.dumps(h, sort_keys=True, allow_nan=False).encode("utf-8")
    return _envelope_with_raw_data(data_json)


@given(line=_hostile_line())
def test_fuzz_hostile_header_fields_never_raise_or_poison_scan(line: bytes) -> None:
    base = Path(tempfile.mkdtemp(prefix="w29-hf-"))
    try:
        good_dir = base / "run-good"
        good_dir.mkdir()
        gh = JournalHeader("run-good", 1, time.time_ns(), {"a": 1}, "b" * 64, {})
        (good_dir / "journal.jsonl").write_bytes(
            encode_record(JournalRecord(0, "header", 0, gh.started_wall_ns, gh.to_data()))
            + encode_record(JournalRecord(1, "row", 1, 2, {"row_id": 1}))
        )
        (good_dir / "run.json").write_text(
            json.dumps(
                {
                    "format": JOURNAL_FORMAT,
                    "version": JOURNAL_VERSION,
                    "state": "running",
                    "t0_mono_ns": 1,
                    "started_wall_ns": gh.started_wall_ns,
                }
            ),
            encoding="utf-8",
        )
        bad_dir = base / "run-hostile"
        bad_dir.mkdir()
        (bad_dir / "journal.jsonl").write_bytes(
            line + encode_record(JournalRecord(1, "row", 1, 2, {"row_id": 1}))
        )
        res = read_journal(bad_dir / "journal.jsonl")
        if res.header is not None:
            assert math.isfinite(res.header.time_scale) and res.header.time_scale > 0
        rep = RecoveryScanner(base).scan()
        by_id = {r.run_id: r for r in rep.runs}
        assert "run-good" in by_id
        assert "run-hostile" in by_id and by_id["run-hostile"].status.value == "unreadable"
        rec_ids = {r.run_id for r in RecoveryScanner(base).recoverable_runs()}
        assert "run-good" in rec_ids
    finally:
        shutil.rmtree(base, ignore_errors=True)


@given(
    cut=st.integers(min_value=0, max_value=20_000),
    tail=st.binary(max_size=80),
    dup_seq=st.integers(min_value=1, max_value=4),
)
def test_fuzz_truncation_torn_and_duplicate_seq_invariants(
    cut: int, tail: bytes, dup_seq: int
) -> None:
    h = JournalHeader("run-torn", 1000, 1_700_000_000, {"a": 1}, "c" * 64, {}).to_data()
    lines = [encode_record(JournalRecord(0, "header", 0, 1, h))]
    for i in range(1, 5):
        lines.append(encode_record(JournalRecord(i, "row", i, i + 1, {"row_id": i})))
    stream = b"".join(lines)
    k = cut % (len(stream) + 1)
    blob = stream[:k] + tail
    if k == len(stream):
        blob = stream + lines[dup_seq]
    base = Path(tempfile.mkdtemp(prefix="w29-tr-"))
    try:
        p = base / "journal.jsonl"
        p.write_bytes(blob)
        res = read_journal(p)
        seqs = [r.seq for r in res.records]
        assert len(seqs) == len(set(seqs))
        assert all(b > a for a, b in zip(seqs, seqs[1:], strict=False))
        if any(i.code == "journal.recovery.seq_gap" for i in res.issues):
            assert res.is_clean_finished is False
    finally:
        shutil.rmtree(base, ignore_errors=True)


@given(sizes=st.lists(st.integers(min_value=0, max_value=2500), min_size=1, max_size=24))
@example(sizes=[100, 5000, 100, 5000])
def test_fuzz_oversize_rejection_durability_ack_consistency(sizes: list[int]) -> None:
    base = Path(tempfile.mkdtemp(prefix="w29-ack-"))
    try:
        w = RunJournalWriter.create(
            base,
            header=JournalHeader("run-ack", 1000, time.time_ns(), {"id": "a"}, "d" * 64, {}),
            clock=PerfCounterClock(),
            max_line_bytes=1024,
            flush_interval_s=0.05,
        )
        accepted: list[int] = []
        for sz in sizes:
            seq = w.record_event("event", {"blob": "z" * sz})
            if seq > 0:
                accepted.append(seq)
            else:
                assert seq == -1
        assert w.flush_now(timeout_s=3.0)
        if accepted:
            assert w.wait_for_durable(accepted[-1], timeout_s=2.0)
        missing = (accepted[-1] if accepted else 0) + 1
        assert w.wait_for_durable(missing, timeout_s=0.0) is False
        assert w.close(timeout_s=3.0)
        res = read_journal(w.layout.journal)
        assert [r.seq for r in res.records] == list(range(1, len(accepted) + 1))
        assert all(i.code != "journal.recovery.seq_gap" for i in res.issues)
    finally:
        shutil.rmtree(base, ignore_errors=True)
