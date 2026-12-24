"""Pure domain journal/row/header/framing/CSV tests (W29)."""

from __future__ import annotations

import ast
import csv
import io
import math
from pathlib import Path

import pytest

from protobench.domain.program.journal import (
    BINDINGS_HEADER,
    JOURNAL_FILENAME,
    JOURNAL_FORMAT,
    JOURNAL_ISSUE_CODES,
    JOURNAL_VERSION,
    KNOWN_JOURNAL_TYPES,
    LONG_CSV_HEADER,
    MAX_LINE_BYTES,
    BindingSnapshot,
    JournalHeader,
    JournalLineError,
    JournalRecord,
    RowRecord,
    RunStatusClass,
    SeriesMeta,
    classify_run_status,
    decode_record_line,
    encode_record,
    experiment_digest,
    format_csv_number,
    format_csv_seconds,
    is_valid_run_id,
    json_safe,
    make_row_record,
    render_csv_row,
    resolve_run_dir,
    rows_csv_header,
    safe_csv_text,
    to_series_float,
    validate_run_id,
)
from protobench.infrastructure.capture import _safe as capture_safe

SRC = Path(__file__).resolve().parents[2] / "src" / "protobench"


def make_header(**overrides: object) -> JournalHeader:
    kwargs: dict[str, object] = {
        "run_id": "run-abc_123",
        "t0_mono_ns": 1_000_000_000,
        "started_wall_ns": 1_700_000_000_000_000_000,
        "experiment_snapshot": {"id": "exp1", "name": "A(T)", "roles": []},
        "experiment_digest": "d" * 64,
        "bindings": {
            "r1": BindingSnapshot(
                session_id="s-1",
                profile="prof-a",
                channel_summary="tcp 127.0.0.1:9000",
                protocol_id="lumex.photometer",
                protocol_version="1",
                protocol_digest="e" * 64,
            )
        },
        "series": (
            SeriesMeta(
                id="A",
                title="Absorbance",
                unit="A",
                source_role="r1",
                source_command="read",
                source_field="A",
            ),
        ),
        "clock_name": "perf_counter_ns",
        "alignment_method": "nearest",
        "time_scale": 1.0,
    }
    kwargs.update(overrides)
    return JournalHeader(**kwargs)  # type: ignore[arg-type]


def test_run_id_validation_and_traversal_refused(tmp_path: Path) -> None:
    assert validate_run_id("run-2026_1") == "run-2026_1"
    assert is_valid_run_id("A0_-z")
    for bad in (
        "",
        ".",
        "..",
        "a/b",
        "a\\b",
        "a b",
        ".hidden",
        "-lead",
        "CON",
        "con",
        "NUL",
        "COM1",
        "LPT9",
        "a\x00b",
        "a\nb",
        "a" * 129,
        "\u043f\u0440\u043e\u0433\u043e\u043d",
    ):
        assert not is_valid_run_id(bad), bad
        with pytest.raises(ValueError, match="journal.error.run_id_invalid"):
            validate_run_id(bad)
    resolved = resolve_run_dir(tmp_path, "run-ok")
    assert resolved.parent == tmp_path.resolve()
    with pytest.raises(ValueError):
        resolve_run_dir(tmp_path, "../escape")
    assert JOURNAL_FILENAME == "journal.jsonl"


def test_formula_safe_cells_match_capture_guard() -> None:
    samples = [
        "=SUM(1,2)",
        "+1+1",
        "-2+3",
        "@cmd",
        "\t=1",
        "\r=1",
        "\n=1",
        "  = 1",
        "normal text",
        "",
        "'=already",
        'x, "quoted"\ny',
    ]
    for text in samples:
        assert safe_csv_text(text) == capture_safe(text)
    row = render_csv_row((safe_csv_text(s) for s in samples), ",")
    parsed = next(csv.reader(io.StringIO(row, newline="")))
    assert parsed == [capture_safe(s) for s in samples]
    assert row.endswith("\r\n")
    semi = render_csv_row(("a;b", safe_csv_text("=1")), ";")
    assert list(csv.reader(io.StringIO(semi, newline=""), delimiter=";")) == [["a;b", "'=1"]]
    with pytest.raises(ValueError):
        render_csv_row(("a",), "|")


def test_csv_number_and_seconds_never_prefix_negative_numbers() -> None:
    assert format_csv_number(-2.5) == "-2.5"
    assert not format_csv_number(-2.5).startswith("'")
    assert format_csv_number(None) == ""
    assert format_csv_number(float("nan")) == ""
    assert format_csv_number(float("inf")) == ""
    assert format_csv_number(3) == "3"
    assert format_csv_number(True) == "1.0"
    assert format_csv_seconds(None) == ""
    assert format_csv_seconds(0) == "0.0"
    assert format_csv_seconds(-5_000_000) == "-0.005"
    assert format_csv_seconds(1_250_000_000) == "1.25"
    assert format_csv_seconds(0) != "-0.0"


def test_series_float_rules_es61() -> None:
    assert to_series_float(True) == 1.0
    assert to_series_float(False) == 0.0
    assert to_series_float(7) == 7.0
    assert to_series_float(2.25) == 2.25
    assert to_series_float("12.3") is None
    assert to_series_float(b"12") is None
    assert to_series_float(None) is None
    assert to_series_float(float("nan")) is None
    assert to_series_float(float("inf")) is None
    assert to_series_float(10**1000) is None


def test_rows_csv_header_layout() -> None:
    assert rows_csv_header(["A", "T"], True) == [
        "row",
        "t_s",
        "A",
        "t_A_s",
        "T",
        "t_T_s",
    ]
    assert rows_csv_header(["A"], False) == ["row", "t_s", "A"]
    assert LONG_CSV_HEADER == (
        "t_s",
        "series",
        "value",
        "unit",
        "role",
        "row",
        "step",
        "t_tx_s",
        "t_rx_s",
    )


def test_json_safe_handles_nan_huge_ints_bytes_enums_and_depth() -> None:
    from enum import StrEnum

    class K(StrEnum):
        A = "a"

    raw = {
        "f": float("inf"),
        "b": b"\x01\xab",
        "e": K.A,
        "big": 10**5000,
        "arr": (1, "x", None),
        "m": {"k": 2},
    }
    safe = json_safe(raw)
    assert isinstance(safe, dict)
    assert safe["f"] is None and safe["b"] == "01ab" and safe["e"] == "a"
    assert isinstance(safe["big"], str) and len(safe["big"]) > 100
    assert experiment_digest({"a": 1, "b": [2]}) == experiment_digest({"b": [2], "a": 1})
    deep: dict[str, object] = {}
    cur = deep
    for _ in range(50):
        nxt: dict[str, object] = {}
        cur["c"] = nxt
        cur = nxt
    json_safe(deep)


def test_record_encode_decode_roundtrip_and_strict_crc() -> None:
    rec = JournalRecord(
        seq=3,
        type="row",
        run_ns=123_456,
        wall_ns=1_700_000_000_000_000_123,
        data={"text": 'hello\n"world"', "n": -4.5, "none": None, "ok": True},
    )
    line = encode_record(rec)
    assert line.endswith(b"\n") and b"\n" not in line[:-1]
    back = decode_record_line(line)
    assert back == rec
    assert back.data == rec.data

    def expect_reason(bad_line: bytes, reason: str, **kw: object) -> None:
        with pytest.raises(JournalLineError) as ei:
            decode_record_line(bad_line, **kw)  # type: ignore[arg-type]
        assert ei.value.reason == reason

    expect_reason(line[:-1], "incomplete")
    tampered = line.replace(b'"n":-4.5', b'"n":-4.4')
    assert tampered != line
    expect_reason(tampered, "crc")
    expect_reason(b"not json\n", "json")
    expect_reason(b"[1,2]\n", "shape")
    expect_reason(b'{"v":2}\n', "version")
    expect_reason(b'{"v":1,"seq":true}\n', "shape")
    expect_reason(
        b'{"v":1,"seq":1,"type":"bad type","run_ns":0,"wall_ns":0,"data":{},"crc":"00000000"}\n',
        "type",
    )
    expect_reason(
        b'{"v":1,"seq":NaN,"type":"row","run_ns":0,"wall_ns":0,"data":{},"crc":"00000000"}\n',
        "json",
    )
    expect_reason(b"\xff\xfe\n", "json")
    expect_reason(b'{"a":' + b"[" * 200000 + b"]" * 200000 + b"}\n", "json")
    big = JournalRecord(seq=1, type="row", run_ns=0, wall_ns=0, data={"s": "x" * 1000})
    with pytest.raises(ValueError):
        encode_record(big, max_line_bytes=100)
    big_line = encode_record(big)
    expect_reason(big_line, "oversize", max_line_bytes=len(big_line) - 1)


def test_header_and_row_serialization_validation() -> None:
    h = make_header()
    h_back = JournalHeader.from_data(h.to_data())
    assert h_back == h
    data = dict(h.to_data())
    data["version"] = 99
    assert JournalHeader.from_data(data) is None
    data2 = dict(h.to_data())
    data2["format"] = "other"
    assert JournalHeader.from_data(data2) is None
    data3 = dict(h.to_data())
    data3["run_id"] = "../bad"
    assert JournalHeader.from_data(data3) is None
    data4 = dict(h.to_data())
    data4["bindings"] = {"r1": {"session_id": 42}}
    assert JournalHeader.from_data(data4) is None
    assert JournalHeader.from_data({}) is None
    assert h.experiment_digest == "d" * 64

    row = make_row_record(
        row_id=1,
        t_mono_ns=1_500_000_000,
        step_id="rec1",
        values={"A": 0.5, "T": "bad", "I": True},
        value_times_ns={"A": 1_490_000_000, "T": None, "I": 1_495_000_000},
        t0_mono_ns=1_000_000_000,
    )
    assert row.t_run_ns == 500_000_000
    assert row.values == {"A": 0.5, "T": None, "I": 1.0}
    assert RowRecord.from_data(row.to_data()) == row
    bad = row.to_data()
    bad["row_id"] = -1
    assert RowRecord.from_data(bad) is None
    bad2 = row.to_data()
    bad2["values"] = {"A": "notfloat"}
    assert RowRecord.from_data(bad2) is None


def test_row_from_data_sample_time_keys_and_none() -> None:
    row = make_row_record(2, 100, "s", {"A": None}, {"A": None}, 50)
    assert row.values == {"A": None}
    assert row.value_times_ns == {"A": None}
    assert RowRecord.from_data(row.to_data()) == row


def test_classify_status_and_known_types_and_digest_length() -> None:
    assert classify_run_status(True, True, "finished") is RunStatusClass.CLEAN
    assert classify_run_status(True, True, "running") is RunStatusClass.INTERRUPTED
    assert classify_run_status(True, True, None) is RunStatusClass.CLEAN
    assert classify_run_status(False, True, "running") is RunStatusClass.INTERRUPTED
    assert classify_run_status(False, True, "finished") is RunStatusClass.INTERRUPTED
    assert classify_run_status(False, False, "running") is RunStatusClass.UNREADABLE
    assert {
        "header",
        "final",
        "row",
        "tx",
        "step",
        "state",
        "fault",
        "cleanup",
    } <= KNOWN_JOURNAL_TYPES
    assert len(JOURNAL_ISSUE_CODES) >= 10
    assert all(k.startswith("journal.") for k in JOURNAL_ISSUE_CODES)
    assert JOURNAL_FORMAT == "protobench-run-journal" and JOURNAL_VERSION == 1
    assert BINDINGS_HEADER == "bindings"
    assert MAX_LINE_BYTES >= 1_048_576
    assert math.isfinite(1.0)


def test_core_w29_modules_import_no_qt_or_outer_layers() -> None:
    files = [
        SRC / "domain" / "program" / "journal.py",
        SRC / "application" / "series_store.py",
        SRC / "application" / "run_journal.py",
        SRC / "application" / "run_journal_recovery.py",
    ]
    for path in files:
        if not path.exists():
            continue
        text = path.read_text(encoding="utf-8")
        assert "PySide6" not in text and "shiboken6" not in text
        tree = ast.parse(text)
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom):
                assert node.level == 0
                if node.module and path.parts[-2] in ("domain", "application"):
                    assert not node.module.startswith("protobench.infrastructure")
        imported = __import__("protobench.domain.program.journal", fromlist=["x"])
        assert imported.__name__ == "protobench.domain.program.journal"
    infra_text = (SRC / "infrastructure" / "run_recording.py").read_text(encoding="utf-8")
    assert "PySide6" not in infra_text
