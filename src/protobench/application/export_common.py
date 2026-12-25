"""Shared export option types, destination safety checks and result dataclasses (W34).

Pure Python (stdlib only): safe for Qt-free unit tests and background worker threads.
Atomic file writes use a temporary file in the destination directory followed by
``os.replace`` only after a complete close; symlink targets and protected source files
(journal, manifest, recording) are refused before any bytes are written.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
import os
from pathlib import Path
import tempfile
from types import TracebackType

LAYOUTS: tuple[str, ...] = ("rows", "long", "aligned")
DATA_FORMATS: tuple[str, ...] = ("csv", "xlsx")
IMAGE_FORMATS: tuple[str, ...] = ("png", "svg", "pdf")
DELIMITER_TOKENS: tuple[str, ...] = ("comma", "semicolon", "tab")
DELIMITER_CHARS: dict[str, str] = {"comma": ",", "semicolon": ";", "tab": "\t"}
CHAR_TO_DELIMITER_TOKEN: dict[str, str] = {v: k for k, v in DELIMITER_CHARS.items()}
ALIGNMENT_METHODS: tuple[str, ...] = ("auto", "rows", "linear", "hold", "nearest")

PROTECTED_RUN_FILENAMES: tuple[str, ...] = (
    "run.json",
    "journal.jsonl",
    "recording.csv",
    "experiment.json",
    "raw_capture.jsonl",
)

type CellValue = int | float | str | None
type ProgressCallback = Callable[[int, int], None]
type CancelCheck = Callable[[], bool]

PROGRESS_EVERY_ROWS = 256


class ExportCancelledError(Exception):
    """Raised cooperatively when a caller cancels an in-progress export."""


@dataclass(frozen=True, slots=True)
class ExportOptions:
    """Dialog-independent options shared by CSV and XLSX run/plot exports."""

    layout: str = "rows"
    delimiter: str = ","
    bom: bool = False
    include_value_times: bool = True
    base_series: str = ""
    method: str = "auto"
    max_gap_ms: float | None = None
    max_row_skew_ms: float | None = None
    nominal_period_ms: float | None = None
    same_record_step: bool = False
    folder_bundle: bool = False
    include_xlsx: bool = False

    def validated(self) -> ExportOptions:
        if self.layout not in LAYOUTS:
            raise ValueError("unsupported layout")
        if self.delimiter not in (",", ";", "\t"):
            raise ValueError("unsupported csv delimiter")
        if self.method not in ALIGNMENT_METHODS:
            raise ValueError("unsupported alignment method")
        for limit in (self.max_gap_ms, self.max_row_skew_ms, self.nominal_period_ms):
            if limit is not None and (isinstance(limit, bool) or limit < 0):
                raise ValueError("invalid alignment limit")
        return self


@dataclass(frozen=True, slots=True)
class ExportSummary:
    """Result of a completed export: paths, row/drop counters and sanitization count."""

    paths: tuple[Path, ...]
    folder: Path
    format: str
    layout: str = ""
    rows_written: int = 0
    dropped_samples: int = 0
    sanitized_chars: int = 0
    extra: tuple[tuple[str, str], ...] = field(default=())


def check_cancel(cancel_check: CancelCheck | None) -> None:
    if cancel_check is not None and cancel_check():
        raise ExportCancelledError("export cancelled")


def report_progress(
    progress: ProgressCallback | None, done: int, total: int, *, force: bool = False
) -> None:
    if progress is not None:
        progress(done, total)


def protected_run_paths(run_dir: Path | str) -> tuple[Path, ...]:
    """Live source files of a run folder that exports must never overwrite."""
    root = Path(run_dir)
    return (root.resolve(), *(root / name for name in PROTECTED_RUN_FILENAMES))


def _resolve_protected(protected: Iterable[Path | str]) -> list[Path]:
    out: list[Path] = []
    for item in protected:
        p = Path(item)
        try:
            out.append(p.resolve())
        except OSError:
            out.append(p.absolute())
    return out


def _matches_any(path: Path, targets: list[Path]) -> bool:
    try:
        rp = path.resolve()
    except OSError:
        rp = path.absolute()
    return any(rp == t or path.absolute() == t for t in targets)


def _check_no_symlink_or_dir(path: Path) -> None:
    if path.is_symlink() or path.is_junction():
        raise ValueError("refuse symlink target")
    if path.exists() and not path.is_file():
        raise ValueError("target is not a regular file")


def _check_live_names(dest: Path) -> None:
    if dest.name not in PROTECTED_RUN_FILENAMES:
        return
    if dest.name == "journal.jsonl":
        raise ValueError("refuse journal file name")
    probe_journal = dest.parent / "journal.jsonl"
    if probe_journal.exists():
        raise ValueError("refuse live run manifest or recording")


def validate_target_path(
    target: Path | str,
    *,
    protected: Iterable[Path | str] = (),
    expected_suffix: str | None = None,
) -> Path:
    """Return normalized target after symlink/protected/containment checks (no writes)."""
    raw = Path(target)
    if not raw.name or raw.name in (".", ".."):
        raise ValueError("invalid target file name")
    protected_res = _resolve_protected(protected)
    _check_no_symlink_or_dir(raw)
    if _matches_any(raw, protected_res):
        raise ValueError("refuse protected source path")
    _check_live_names(raw)

    if expected_suffix is not None and raw.suffix.lower() != expected_suffix.lower():
        raw = raw.with_name(raw.name + expected_suffix)
    parent = raw.parent.resolve()
    dest = parent / raw.name
    if _matches_any(dest, protected_res):
        raise ValueError("refuse protected source path")
    _check_live_names(dest)
    return dest


class AtomicFile:
    """Temp file in target dir, ``os.replace`` on clean close, unlink on failure."""

    def __init__(
        self,
        target: Path | str,
        *,
        protected: Iterable[Path | str] = (),
        suffix: str = ".tmp",
        expected_suffix: str | None = None,
    ) -> None:
        self.target = validate_target_path(
            target, protected=protected, expected_suffix=expected_suffix
        )
        self.suffix = suffix
        self.tmp: Path | None = None
        self._fd: int | None = None

    def __enter__(self) -> Path:
        self.target.parent.mkdir(parents=True, exist_ok=True)
        fd, name = tempfile.mkstemp(
            prefix=f".{self.target.name}.", suffix=self.suffix, dir=str(self.target.parent)
        )
        os.close(fd)
        self.tmp = Path(name)
        return self.tmp

    def commit(self) -> None:
        """Close temp descriptor and atomically move it over ``target`` (no symlink)."""
        if self._fd is not None:
            os.close(self._fd)
            self._fd = None
        if self.target.is_symlink() or self.target.is_junction():
            raise ValueError("refuse symlink target")
        if self.tmp is None or not self.tmp.is_file():
            raise ValueError("export produced no output file")
        os.replace(self.tmp, self.target)
        self.tmp = None

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        if self._fd is not None:
            os.close(self._fd)
            self._fd = None
        if self.tmp is not None:
            self.tmp.unlink(missing_ok=True)
            self.tmp = None
