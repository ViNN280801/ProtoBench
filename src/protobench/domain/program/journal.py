"""Pure domain types and framing for run journals, rows, series keys and CSV safety.

Spec citations:
- ES 6.1 (lines 562-575): series key ``(run id, series id)`` [D17], ints/bools as floats,
  text fields are not series, failed decode gives no sample.
- ES 6.2 (lines 579-583): row id counter, run time of ``record`` step, per-value sample time.
- ES 6.3 (lines 592-605): JSONL journal header (experiment snapshot + digest, bindings,
  clock anchor), events, flush >= 1 s, at most 1 s lost on kill.
- ES 6.4 (lines 616-631): CSV layouts, formula-safe text cells (numeric cells unprefixed),
  UTF-8 and decimal point.
- AD 6.7 (lines 826-828, A65) and ``infrastructure.capture._safe``: formula-safe rule.
- AD 7.3 (lines 973-982, A47) and ES E19/D17: one folder per run, retention defaults.
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import math
import re
import zlib
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from enum import Enum, StrEnum
from pathlib import Path
from typing import TypeGuard, cast

JOURNAL_FORMAT = "protobench-run-journal"
JOURNAL_VERSION = 1

JOURNAL_FILENAME = "journal.jsonl"
RECORDING_FILENAME = "recording.csv"
RAW_CAPTURE_FILENAME = "raw_capture.jsonl"
MANIFEST_FILENAME = "run.json"
EXPERIMENT_FILENAME = "experiment.json"
EXPORT_DIRNAME = "export"
BINDINGS_HEADER = "bindings"

# ES 6.3 line 600 requires >= 1 s; 0.25 s gives margin under the 1 s T13 loss bound.
DEFAULT_FLUSH_INTERVAL_S = 0.25
MAX_FLUSH_INTERVAL_S = 1.0

# Routine bounded defaults where A47 names a cap without a number (AD 6.7 uses 200k too).
DEFAULT_MAX_POINTS_PER_SERIES = 200_000
SERIES_CHUNK_SIZE = 4096

# Routine A47/E19 retention defaults (spec names retention without numeric caps).
DEFAULT_RETENTION_MAX_RUNS = 100
DEFAULT_RETENTION_MAX_AGE_S = 30.0 * 24.0 * 3600.0
DEFAULT_RETENTION_MAX_BYTES = 10 * 1024 * 1024 * 1024

MAX_LINE_BYTES = 4 * 1024 * 1024
MAX_CORRUPT_RECORDS = 32
MAX_RECORDED_ISSUES = 128
MAX_DATA_FIELDS = 256
MAX_JOURNAL_READ_BYTES = 512 * 1024 * 1024
MAX_MANIFEST_BYTES = 4 * 1024 * 1024
CSV_DELIMITERS = (",", ";", "\t")

# ES 6.4 line 617 long sample layout.
LONG_CSV_HEADER: tuple[str, ...] = (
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

RUN_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,127}$")
JOURNAL_TYPE_RE = re.compile(r"^[a-z][a-z0-9_]{0,31}$")
CRC_RE = re.compile(r"^[0-9a-f]{8}$")
WINDOWS_RESERVED_NAMES = frozenset(
    {"con", "prn", "aux", "nul"}
    | {f"com{i}" for i in range(1, 10)}
    | {f"lpt{i}" for i in range(1, 10)}
)

JOURNAL_ISSUE_CODES: frozenset[str] = frozenset(
    {
        "journal.recovery.torn_tail",
        "journal.recovery.corrupt_line",
        "journal.recovery.damage_limit",
        "journal.recovery.seq_gap",
        "journal.recovery.bad_header",
        "journal.recovery.line_too_large",
        "journal.recovery.truncated_file",
        "journal.recovery.manifest_invalid",
        "journal.error.run_id_invalid",
        "journal.error.path_escape",
        "journal.error.writer_failed",
        "journal.retention.unsafe_path",
    }
)

type SeriesKey = tuple[str, str]


class RunStatusClass(StrEnum):
    """Restart classification of a run folder."""

    CLEAN = "clean"
    INTERRUPTED = "interrupted"
    UNREADABLE = "unreadable"


class KnownType(StrEnum):
    HEADER = "header"
    EVENT = "event"
    STEP = "step"
    STATE = "state"
    TX = "tx"
    ROW = "row"
    SAMPLE = "sample"
    OVERRUN = "overrun"
    SKEW = "skew"
    FAULT = "fault"
    OPERATOR = "operator"
    GUARD = "guard"
    CLEANUP = "cleanup"
    LOG = "log"
    FINAL = "final"


KNOWN_JOURNAL_TYPES: frozenset[str] = frozenset(k.value for k in KnownType)
IMMEDIATE_FLUSH_TYPES: frozenset[str] = frozenset(
    {
        KnownType.STATE.value,
        KnownType.STEP.value,
        KnownType.FAULT.value,
        KnownType.CLEANUP.value,
        KnownType.FINAL.value,
    }
)

REQUIRED_RECORD_KEYS = frozenset({"v", "seq", "type", "run_ns", "wall_ns", "data", "crc"})
PAYLOAD_KEYS = ("data", "run_ns", "seq", "type", "v", "wall_ns")


def _empty_data() -> dict[str, object]:
    return {}


@dataclass(frozen=True, slots=True)
class RunFolderLayout:
    folder: Path
    journal: Path
    recording_csv: Path
    raw_capture: Path
    manifest: Path


def folder_layout(folder: Path) -> RunFolderLayout:
    return RunFolderLayout(
        folder=folder,
        journal=folder / JOURNAL_FILENAME,
        recording_csv=folder / RECORDING_FILENAME,
        raw_capture=folder / RAW_CAPTURE_FILENAME,
        manifest=folder / MANIFEST_FILENAME,
    )


def is_valid_run_id(run_id: str) -> bool:
    if not RUN_ID_RE.fullmatch(run_id):
        return False
    stem = run_id.split(".", 1)[0].lower()
    return stem not in WINDOWS_RESERVED_NAMES


def validate_run_id(run_id: str) -> str:
    if not is_valid_run_id(run_id):
        raise ValueError("journal.error.run_id_invalid")
    return run_id


def resolve_run_dir(data_root: Path, run_id: str) -> Path:
    validate_run_id(run_id)
    root = data_root.resolve()
    candidate = (root / run_id).resolve()
    if candidate.parent != root:
        raise ValueError("journal.error.path_escape")
    return root / run_id


def _csv_formula_risky(text: str) -> bool:
    return text.startswith(("\t", "\n", "\r")) or text.lstrip().startswith(("=", "+", "-", "@"))


def safe_csv_text(text: str) -> str:
    """Identical BOM/NUL-safe guard to ``infrastructure.capture._safe`` (AD 6.7, A65)."""
    cleaned = text.lstrip("\ufeff")
    if _csv_formula_risky(cleaned):
        return "'" + cleaned
    bare = cleaned.lstrip("\x00\ufeff")
    if bare != cleaned and _csv_formula_risky(bare):
        return "'" + bare
    return cleaned


def validate_csv_delimiter(delimiter: str) -> str:
    if delimiter not in CSV_DELIMITERS:
        raise ValueError("unsupported csv delimiter")
    return delimiter


def render_csv_row(cells: Iterable[str], delimiter: str = ",") -> str:
    validate_csv_delimiter(delimiter)
    buf = io.StringIO(newline="")
    csv.writer(buf, delimiter=delimiter, lineterminator="\r\n").writerow(cells)
    return buf.getvalue()


def format_csv_number(value: object) -> str:
    """Numeric CSV cell: never prefixed, non-finite/missing is an empty field (ES 6.4)."""
    if value is None:
        return ""
    if isinstance(value, bool):
        return "1.0" if value else "0.0"
    if isinstance(value, int):
        return str(value) if value.bit_length() <= 4096 else ""
    if isinstance(value, float):
        return repr(value) if math.isfinite(value) else ""
    return ""


def format_csv_seconds(ns: int | None) -> str:
    if ns is None or isinstance(ns, bool):
        return ""
    try:
        seconds = round(ns / 1_000_000_000.0, 9)
    except OverflowError:
        return ""
    if seconds == 0.0:
        seconds = 0.0
    return repr(seconds)


def to_series_float(value: object) -> float | None:
    """ES 6.1 conversion: int/bool -> float, non-finite and text are not samples."""
    if isinstance(value, bool):
        return 1.0 if value else 0.0
    if isinstance(value, int):
        try:
            out = float(value)
        except OverflowError:
            return None
        return out if math.isfinite(out) else None
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    return None


def _safe_json_value(value: object, depth: int) -> object:
    if value is None or isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value[:1_048_576]
    if isinstance(value, int):
        return value if value.bit_length() <= 4096 else hex(value)
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, Enum):
        return _safe_json_value(value.value, depth + 1)
    if isinstance(value, (bytes, bytearray)):
        return bytes(value).hex()
    if depth >= 24:
        return None
    if isinstance(value, Mapping):
        mapping = cast("Mapping[object, object]", value)
        out: dict[str, object] = {}
        for k, v in mapping.items():
            key = k if isinstance(k, str) else str(k)
            out[key[:256]] = _safe_json_value(v, depth + 1)
            if len(out) >= MAX_DATA_FIELDS * 16:
                break
        return out
    if isinstance(value, (list, tuple)):
        seq = cast("list[object] | tuple[object, ...]", value)
        return [_safe_json_value(item, depth + 1) for item in seq[:4096]]
    return str(value)[:4096]


def json_safe(value: object) -> object:
    """Convert values to strict-JSON-safe structures (no NaN, bytes/enum supported)."""
    return _safe_json_value(value, 0)


def canonical_json_bytes(obj: object) -> bytes:
    return json.dumps(
        json_safe(obj), sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False
    ).encode("utf-8")


def experiment_digest(snapshot: Mapping[str, object]) -> str:
    return hashlib.sha256(canonical_json_bytes(snapshot)).hexdigest()


@dataclass(frozen=True, slots=True)
class JournalRecord:
    seq: int
    type: str
    run_ns: int
    wall_ns: int
    data: Mapping[str, object] = field(default_factory=_empty_data)


def _as_map(obj: object) -> dict[str, object] | None:
    if not isinstance(obj, dict):
        return None
    return cast("dict[str, object]", obj)


def _as_list(obj: object) -> list[object] | None:
    if not isinstance(obj, list):
        return None
    return cast("list[object]", obj)


def _strict_int(value: object) -> TypeGuard[int]:
    return isinstance(value, int) and not isinstance(value, bool)


def _opt_str(d: Mapping[str, object], key: str) -> str | None:
    v = d.get(key, "")
    return v if isinstance(v, str) else None


def _strict_int_field(d: Mapping[str, object], key: str) -> int | None:
    v = d.get(key)
    return v if _strict_int(v) else None


def _payload_dict(
    seq: int, rtype: str, run_ns: int, wall_ns: int, data: object
) -> dict[str, object]:
    return {
        "v": JOURNAL_VERSION,
        "seq": seq,
        "type": rtype,
        "run_ns": run_ns,
        "wall_ns": wall_ns,
        "data": data,
    }


def _dumps_bytes(obj: object) -> bytes:
    return json.dumps(
        obj, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False
    ).encode("utf-8")


def encode_record(record: JournalRecord, max_line_bytes: int = MAX_LINE_BYTES) -> bytes:
    payload = _payload_dict(
        record.seq, record.type, record.run_ns, record.wall_ns, json_safe(record.data)
    )
    raw = _dumps_bytes(payload)
    envelope = dict(payload)
    envelope["crc"] = f"{zlib.crc32(raw) & 0xFFFFFFFF:08x}"
    line = _dumps_bytes(envelope) + b"\n"
    if len(line) > max_line_bytes:
        raise ValueError("journal.recovery.line_too_large")
    return line


class JournalLineError(ValueError):
    """Typed journal line rejection; ``reason`` is a stable machine code."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def _reject_constant(_token: str) -> object:
    raise ValueError("non-finite JSON constant")


def _loads_line_map(body: bytes) -> dict[str, object]:
    try:
        parsed: object = json.loads(body.decode("utf-8"), parse_constant=_reject_constant)
    except (UnicodeDecodeError, ValueError, RecursionError, OverflowError) as exc:
        raise JournalLineError("json") from exc
    mapping = _as_map(parsed)
    if mapping is None:
        raise JournalLineError("shape")
    return mapping


def _unpack_envelope(parsed: Mapping[str, object]) -> tuple[int, str, int, int, dict[str, object]]:
    if "v" not in parsed:
        raise JournalLineError("shape")
    if not _strict_int(parsed["v"]) or parsed["v"] != JOURNAL_VERSION:
        raise JournalLineError("version")
    if not REQUIRED_RECORD_KEYS.issubset(parsed.keys()):
        raise JournalLineError("shape")
    seq, run_ns, wall_ns = parsed["seq"], parsed["run_ns"], parsed["wall_ns"]
    max_i = (1 << 62) - 1
    if not (_strict_int(seq) and 0 <= seq <= max_i):
        raise JournalLineError("shape")
    if not (_strict_int(run_ns) and abs(run_ns) <= max_i):
        raise JournalLineError("shape")
    if not (_strict_int(wall_ns) and abs(wall_ns) <= (1 << 63)):
        raise JournalLineError("shape")
    rtype = parsed["type"]
    if not isinstance(rtype, str) or not JOURNAL_TYPE_RE.fullmatch(rtype):
        raise JournalLineError("type")
    data = _as_map(parsed["data"])
    if data is None or len(data) > MAX_DATA_FIELDS:
        raise JournalLineError("shape")
    return seq, rtype, run_ns, wall_ns, data


def decode_record_line(
    line: bytes, *, max_line_bytes: int = MAX_LINE_BYTES, check_newline: bool = True
) -> JournalRecord:
    if len(line) > max_line_bytes:
        raise JournalLineError("oversize")
    if check_newline and not line.endswith(b"\n"):
        raise JournalLineError("incomplete")
    body = line[:-1] if line.endswith(b"\n") else line
    parsed = _loads_line_map(body)
    seq, rtype, run_ns, wall_ns, data = _unpack_envelope(parsed)
    crc = parsed["crc"]
    if not isinstance(crc, str) or not CRC_RE.fullmatch(crc):
        raise JournalLineError("crc")
    try:
        raw = _dumps_bytes({k: parsed[k] for k in PAYLOAD_KEYS})
        expected = f"{zlib.crc32(raw) & 0xFFFFFFFF:08x}"
    except (ValueError, TypeError, RecursionError, OverflowError) as exc:
        raise JournalLineError("json") from exc
    if expected != crc:
        raise JournalLineError("crc")
    return JournalRecord(seq=seq, type=rtype, run_ns=run_ns, wall_ns=wall_ns, data=data)


@dataclass(frozen=True, slots=True)
class BindingSnapshot:
    session_id: str
    profile: str = ""
    channel_summary: str = ""
    protocol_id: str = ""
    protocol_version: str = ""
    protocol_digest: str = ""

    def to_data(self) -> dict[str, object]:
        return {
            "session_id": self.session_id,
            "profile": self.profile,
            "channel_summary": self.channel_summary,
            "protocol": {
                "id": self.protocol_id,
                "version": self.protocol_version,
                "digest": self.protocol_digest,
            },
        }

    @classmethod
    def from_data(cls, obj: object) -> BindingSnapshot | None:
        d = _as_map(obj)
        if d is None:
            return None
        sid = d.get("session_id")
        profile = _opt_str(d, "profile")
        summary = _opt_str(d, "channel_summary")
        proto = _as_map(d.get("protocol", {}))
        if not isinstance(sid, str) or profile is None or summary is None or proto is None:
            return None
        pid = proto.get("id", "")
        pver = proto.get("version", "")
        pdig = proto.get("digest", "")
        if not all(isinstance(x, str) for x in (pid, pver, pdig)):
            return None
        return cls(sid, profile, summary, str(pid), str(pver), str(pdig))


@dataclass(frozen=True, slots=True)
class SeriesMeta:
    id: str
    title: str = ""
    unit: str = ""
    source_role: str = ""
    source_command: str = ""
    source_field: str = ""

    def to_data(self) -> dict[str, object]:
        source = {
            "role": self.source_role,
            "command": self.source_command,
            "field": self.source_field,
        }
        return {"id": self.id, "title": self.title, "unit": self.unit, "source": source}

    @classmethod
    def from_data(cls, obj: object) -> SeriesMeta | None:
        d = _as_map(obj)
        if d is None:
            return None
        sid = d.get("id")
        title = _opt_str(d, "title")
        unit = _opt_str(d, "unit")
        src = _as_map(d.get("source", {}))
        if not isinstance(sid, str) or not sid or title is None or unit is None or src is None:
            return None
        sr, sc, sf = src.get("role", ""), src.get("command", ""), src.get("field", "")
        if not all(isinstance(x, str) for x in (sr, sc, sf)):
            return None
        return cls(sid, title, unit, str(sr), str(sc), str(sf))


def _parse_bindings(raw: object) -> dict[str, BindingSnapshot] | None:
    mapping = _as_map(raw)
    if mapping is None:
        return None
    out: dict[str, BindingSnapshot] = {}
    for role, b_raw in mapping.items():
        b = BindingSnapshot.from_data(b_raw)
        if b is None:
            return None
        out[role] = b
    return out


def _parse_series_list(raw: object) -> tuple[SeriesMeta, ...] | None:
    items = _as_list(raw)
    if items is None:
        return None
    out: list[SeriesMeta] = []
    for item in items:
        s = SeriesMeta.from_data(item)
        if s is None:
            return None
        out.append(s)
    return tuple(out)


def _valid_scale(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        number = float(value)
    except (OverflowError, ValueError, TypeError):
        return None
    if not math.isfinite(number) or number <= 0.0 or number > 1_000_000_000.0:
        return None
    return number


def _bounded_int_field(d: Mapping[str, object], key: str, lo: int, hi: int) -> int | None:
    v = _strict_int_field(d, key)
    return v if v is not None and lo <= v <= hi else None


@dataclass(frozen=True, slots=True)
class JournalHeader:
    run_id: str
    t0_mono_ns: int
    started_wall_ns: int
    experiment_snapshot: Mapping[str, object]
    experiment_digest: str
    bindings: Mapping[str, BindingSnapshot]
    series: tuple[SeriesMeta, ...] = ()
    clock_name: str = "perf_counter_ns"
    alignment_method: str = ""
    time_scale: float = 1.0

    def to_data(self) -> dict[str, object]:
        return {
            "format": JOURNAL_FORMAT,
            "version": JOURNAL_VERSION,
            "run_id": self.run_id,
            "t0_mono_ns": self.t0_mono_ns,
            "started_wall_ns": self.started_wall_ns,
            "clock": {
                "name": self.clock_name,
                "anchor_mono_ns": self.t0_mono_ns,
                "anchor_wall_ns": self.started_wall_ns,
            },
            "experiment": {
                "snapshot": dict(self.experiment_snapshot),
                "digest": self.experiment_digest,
            },
            "bindings": {role: b.to_data() for role, b in self.bindings.items()},
            "series": [s.to_data() for s in self.series],
            "alignment_method": self.alignment_method,
            "time_scale": self.time_scale,
        }

    @classmethod
    def from_data(cls, obj: object) -> JournalHeader | None:
        d = _as_map(obj)
        if d is None or d.get("format") != JOURNAL_FORMAT:
            return None
        if not _strict_int(d.get("version")) or d["version"] != JOURNAL_VERSION:
            return None
        run_id = d.get("run_id")
        t0 = _bounded_int_field(d, "t0_mono_ns", -(1 << 62), (1 << 62) - 1)
        wall = _bounded_int_field(d, "started_wall_ns", 0, (1 << 63) - 1)
        exp = _as_map(d.get("experiment"))
        if not isinstance(run_id, str) or not is_valid_run_id(run_id):
            return None
        if t0 is None or wall is None or exp is None:
            return None
        snap = _as_map(exp.get("snapshot"))
        digest = exp.get("digest")
        if snap is None or not isinstance(digest, str):
            return None
        clock_map = _as_map(d.get("clock", {}))
        bindings = _parse_bindings(d.get("bindings", {}))
        series = _parse_series_list(d.get("series", []))
        clock_name = clock_map.get("name", "perf_counter_ns") if clock_map else None
        align = d.get("alignment_method", "")
        scale = _valid_scale(d.get("time_scale", 1.0))
        if bindings is None or series is None or not isinstance(clock_name, str):
            return None
        if not isinstance(align, str) or scale is None:
            return None
        return cls(
            run_id=run_id,
            t0_mono_ns=t0,
            started_wall_ns=wall,
            experiment_snapshot=snap,
            experiment_digest=digest,
            bindings=bindings,
            series=series,
            clock_name=clock_name,
            alignment_method=align,
            time_scale=scale,
        )


def _parse_row_values(raw: object) -> dict[str, float | None] | None:
    mapping = _as_map(raw)
    if mapping is None:
        return None
    vals: dict[str, float | None] = {}
    for k, v in mapping.items():
        if v is None:
            vals[k] = None
            continue
        fv = to_series_float(v) if not isinstance(v, bool) else None
        if fv is None:
            return None
        vals[k] = fv
    return vals


def _parse_sample_times(raw: object) -> dict[str, int | None] | None:
    mapping = _as_map(raw)
    if mapping is None:
        return None
    out: dict[str, int | None] = {}
    for k, v in mapping.items():
        if v is None:
            out[k] = None
        elif _strict_int(v) and abs(v) <= (1 << 62):
            out[k] = v
        else:
            return None
    return out


@dataclass(frozen=True, slots=True)
class RowRecord:
    row_id: int
    t_run_ns: int
    t_mono_ns: int
    step_id: str
    values: Mapping[str, float | None]
    value_times_ns: Mapping[str, int | None]

    def to_data(self) -> dict[str, object]:
        return {
            "row_id": self.row_id,
            "t_run_ns": self.t_run_ns,
            "t_mono_ns": self.t_mono_ns,
            "step_id": self.step_id,
            "values": dict(self.values),
            "value_times_ns": dict(self.value_times_ns),
        }

    @classmethod
    def from_data(cls, obj: object) -> RowRecord | None:
        d = _as_map(obj)
        if d is None:
            return None
        row_id = _bounded_int_field(d, "row_id", 1, (1 << 62) - 1)
        t_run = _bounded_int_field(d, "t_run_ns", -(1 << 62), (1 << 62) - 1)
        t_mono = _bounded_int_field(d, "t_mono_ns", -(1 << 62), (1 << 62) - 1)
        step_id = d.get("step_id")
        if row_id is None or t_run is None or t_mono is None:
            return None
        if not isinstance(step_id, str):
            return None
        vals = _parse_row_values(d.get("values"))
        times = _parse_sample_times(d.get("value_times_ns"))
        if vals is None or times is None:
            return None
        return cls(row_id, t_run, t_mono, step_id, vals, times)


def make_row_record(
    row_id: int,
    t_mono_ns: int,
    step_id: str,
    values: Mapping[str, object],
    value_times_ns: Mapping[str, int | None],
    t0_mono_ns: int,
) -> RowRecord:
    vals = {k: to_series_float(v) for k, v in values.items()}
    times = {k: value_times_ns.get(k) for k in values}
    return RowRecord(row_id, t_mono_ns - t0_mono_ns, t_mono_ns, step_id, vals, times)


def rows_csv_header(series_ids: Sequence[str], include_value_times: bool = True) -> list[str]:
    header = ["row", "t_s"]
    for sid in series_ids:
        header.append(sid)
        if include_value_times:
            header.append(f"t_{sid}_s")
    return header


def classify_run_status(
    has_final: bool, has_header: bool, manifest_state: str | None = None
) -> RunStatusClass:
    """CLEAN requires header + journal final AND a consistent clean ``run.json`` state.

    A live ``state="running"`` manifest never yields CLEAN. When ``run.json`` is absent
    (``manifest_state is None``) the fsynced journal is the source of truth.
    """
    if not has_header:
        return RunStatusClass.UNREADABLE
    if has_final and manifest_state in ("finished", None):
        return RunStatusClass.CLEAN
    return RunStatusClass.INTERRUPTED
