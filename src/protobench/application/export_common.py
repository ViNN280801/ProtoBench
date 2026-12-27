"""Shared export option types, destination safety checks and result dataclasses (W34).

Pure Python (stdlib only): safe for Qt-free unit tests and background worker threads.
Atomic file writes use a temporary file in the destination directory followed by
``os.replace`` only after a complete close; symlink targets and protected source files
(journal, manifest, recording) are refused before any bytes are written.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from contextlib import ExitStack
from dataclasses import dataclass, field
import json
import os
from pathlib import Path
import shutil
import stat
import tempfile
from types import TracebackType
from typing import Any, cast

from protobench.domain.program.journal import (
    EXPORT_DIRNAME,
    JOURNAL_FILENAME,
    MANIFEST_FILENAME,
    MAX_MANIFEST_BYTES,
)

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
        cancel_check: CancelCheck | None = None,
        guard_temp: bool = False,
    ) -> None:
        self.target = validate_target_path(
            target, protected=protected, expected_suffix=expected_suffix
        )
        self.suffix = suffix
        self.cancel_check = cancel_check
        self.tmp: Path | None = None
        self._guard_temp = guard_temp
        self._temp_identity: os.stat_result | None = None
        self._fd: int | None = None

    def __enter__(self) -> Path:
        self.target.parent.mkdir(parents=True, exist_ok=True)
        fd, name = tempfile.mkstemp(
            prefix=f".{self.target.name}.", suffix=self.suffix, dir=str(self.target.parent)
        )
        os.close(fd)
        self.tmp = Path(name)
        if self._guard_temp:
            self._temp_identity = self.tmp.lstat()
        return self.tmp

    def _owns_temp(self) -> bool:
        if self.tmp is None:
            return False
        if self._temp_identity is None:
            return True
        try:
            return os.path.samestat(self._temp_identity, self.tmp.lstat())
        except FileNotFoundError:
            return False

    def staged_path(self) -> Path:
        if self.tmp is None or not self._owns_temp():
            raise ValueError("missing or replaced staged export")
        return self.tmp

    def commit(self, *, before_replace: Callable[[], None] | None = None) -> None:
        """Close temp descriptor and atomically move it over ``target`` (no symlink)."""
        if self._fd is not None:
            os.close(self._fd)
            self._fd = None
        if self.target.is_symlink() or self.target.is_junction():
            raise ValueError("refuse symlink target")
        if self.tmp is None or not self.tmp.is_file():
            raise ValueError("export produced no output file")
        check_cancel(self.cancel_check)
        if before_replace is not None:
            before_replace()
        os.replace(self.staged_path(), self.target)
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
        if self.tmp is not None and self._owns_temp():
            self.tmp.unlink(missing_ok=True)
        self.tmp = None


@dataclass(frozen=True, slots=True)
class _FileVersion:
    device: int
    inode: int
    size: int
    modified_ns: int

    @staticmethod
    def read(path: Path) -> _FileVersion | None:
        try:
            info = path.lstat()
        except FileNotFoundError:
            return None
        if not stat.S_ISREG(info.st_mode) or path.is_junction():
            raise ValueError("export target is not a regular file")
        # A rename can advance ctime even when all file contents are unchanged.
        return _FileVersion(info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns)


class CsvFilePair:
    """Restore the previous manifest if publication of the CSV fails.

    Each rename is atomic individually. Only the small manifest needs a backup.
    A concurrent replacement belongs to its writer and must not be rolled back.
    """

    def __init__(self, csv: AtomicFile, manifest: AtomicFile):
        if csv.target == manifest.target or csv.target.parent != manifest.target.parent:
            raise ValueError("CSV and manifest must be distinct files in the same directory")
        self.csv = csv
        self.manifest = manifest
        self._directory = csv.target.parent.stat()
        self._csv_version = _FileVersion.read(csv.target)
        self._manifest_version = _FileVersion.read(manifest.target)

    def _check_manifest(self) -> None:
        path = self.manifest.target
        if (
            not os.path.samestat(self._directory, path.parent.lstat())
            or _FileVersion.read(path) != self._manifest_version
        ):
            raise ValueError("export manifest changed")

    def _check_pair(self) -> None:
        self._check_manifest()
        _check_live_names(self.manifest.target)
        if _FileVersion.read(self.csv.target) != self._csv_version:
            raise ValueError("export CSV changed")

    def commit(self) -> None:
        self._check_pair()
        installed = _FileVersion.read(self.manifest.staged_path())
        if installed is None:
            raise ValueError("missing staged manifest")
        with ExitStack() as stack:
            backup = None
            if self._manifest_version is not None:
                backup = AtomicFile(self.manifest.target, guard_temp=True)
                shutil.copy2(self.manifest.target, stack.enter_context(backup))
            self.manifest.commit(before_replace=self._check_pair)
            self._manifest_version = installed
            try:
                self.csv.commit(before_replace=self._check_pair)
            except BaseException:
                self._check_manifest()
                if backup is None:
                    self.manifest.target.unlink()
                else:
                    try:
                        backup.commit(before_replace=self._check_manifest)
                    except OSError:
                        # Keep the original bytes if even the rollback rename fails.
                        backup.tmp = None
                        raise
                raise


def _reject_json_constant(token: str) -> Any:
    raise ValueError("non-finite json constant")


def _read_local_manifest(path: Path) -> dict[str, Any] | None:
    """Capped manifest reader mirroring W29 ``_read_capped_manifest`` (lines 153-172)."""
    if path.is_symlink() or not path.is_file():
        return None
    try:
        with open(path, "rb") as handle:
            raw = handle.read(MAX_MANIFEST_BYTES + 1)
        if len(raw) > MAX_MANIFEST_BYTES:
            return None
        parsed: Any = json.loads(raw.decode("utf-8"), parse_constant=_reject_json_constant)
    except (OSError, UnicodeDecodeError, ValueError, RecursionError, OverflowError):
        return None
    return cast("dict[str, Any]", parsed) if isinstance(parsed, dict) else None


def is_run_source_dir(path: Path) -> bool:
    """Local equivalent of W29 ``_is_run_source_dir`` (``run_journal_recovery.py:874-885``)."""
    try:
        if not path.is_dir() or path.is_symlink() or path.is_junction():
            return False
        manifest = _read_local_manifest(path / MANIFEST_FILENAME)
        is_export_manifest = (
            manifest is not None
            and "header" in manifest
            and "counts" in manifest
            and "state" not in manifest
        )
        if is_export_manifest:
            return False
        return (path / JOURNAL_FILENAME).exists() or (path / MANIFEST_FILENAME).exists()
    except OSError:
        return False


def chain_has_symlink(path: Path, stop: Path) -> bool:
    """Local equivalent of W29 ``_chain_has_symlink`` (``run_journal_recovery.py:888-896``)."""
    cur = path
    while True:
        if cur == stop:
            return False
        if cur.is_symlink():
            return True
        if cur.parent == cur:
            return False
        cur = cur.parent


def _path_escape_error() -> ValueError:
    return ValueError("refuse protected run/data root destination")


def _check_sibling_run_dirs(dest: Path, run_root: Path, data_root: Path) -> None:
    """Local equivalent of W29 ``_check_sibling_runs`` (``run_journal_recovery.py:915-924``)."""
    if not data_root.is_dir():
        return
    for child in data_root.iterdir():
        try:
            c_res = child.resolve()
        except OSError:
            continue
        if c_res == run_root or not is_run_source_dir(child):
            continue
        if dest == c_res or c_res in dest.parents:
            raise _path_escape_error()


def _check_abs_symlink_chain(raw_abs: Path, run_root: Path, data_root: Path) -> None:
    if raw_abs.is_relative_to(run_root) and chain_has_symlink(raw_abs, run_root):
        raise _path_escape_error()
    if raw_abs.is_relative_to(data_root) and chain_has_symlink(raw_abs, data_root):
        raise _path_escape_error()


def validate_export_file_dir(run_root: Path, target_parent: Path, data_root: Path) -> Path:
    """W29 cross-run and data-root containment for standalone file target directories.

    Mirrors W29 ``_check_custom_dest`` (``run_journal_recovery.py:926-948``) rules for
    symlinked destinations/chains, run source directories (own or sibling run root),
    run-source ancestors, sibling run folders and direct children of ``data_root``.
    Unlike a W29 bundle folder (which writes fixed ``run.json``/``journal.jsonl`` names),
    a standalone file keeps its user-chosen name, so an external ancestor directory of
    ``run_root`` (for example a shared parent folder) is allowed; ``run_root`` itself and
    ``data_root`` root themselves are always refused.
    """
    rr = run_root.resolve()
    dr = Path(data_root).resolve()
    raw_dest = Path(target_parent)
    if raw_dest.is_symlink() or raw_dest.is_junction():
        raise _path_escape_error()
    raw_abs = raw_dest.absolute()
    _check_abs_symlink_chain(raw_abs, rr, dr)
    try:
        dest = raw_dest.resolve()
    except OSError as exc:
        raise _path_escape_error() from exc
    if dest == rr or dest == dr:
        raise _path_escape_error()
    if is_run_source_dir(dest):
        raise _path_escape_error()
    for anc in dest.parents:
        if anc != rr and is_run_source_dir(anc):
            raise _path_escape_error()
    _check_sibling_run_dirs(dest, rr, dr)
    if dest.is_relative_to(dr) and not dest.is_relative_to(rr) and dest.parent == dr:
        raise _path_escape_error()
    return dest


def _validate_default_bundle_dir(run_root: Path) -> Path:
    raw = run_root / EXPORT_DIRNAME
    if raw.is_symlink() or raw.is_junction():
        raise _path_escape_error()
    dest = raw.resolve()
    if dest == run_root or not dest.is_relative_to(run_root):
        raise _path_escape_error()
    return dest


def validate_bundle_dest_dir(run_root: Path, dest_dir: Path | None, data_root: Path | None) -> Path:
    """Local non-mutating equivalent of W29 ``_validate_export_dest`` (lines 951-968)."""
    rr = run_root.resolve()
    dr = Path(data_root).resolve() if data_root is not None else rr.parent
    if data_root is not None and not rr.is_relative_to(dr):
        raise _path_escape_error()
    if dest_dir is None:
        return _validate_default_bundle_dir(rr)
    raw_dest = Path(dest_dir)
    if raw_dest.is_symlink() or raw_dest.is_junction():
        raise _path_escape_error()
    raw_abs = raw_dest.absolute()
    _check_abs_symlink_chain(raw_abs, rr, dr)
    try:
        dest = raw_dest.resolve()
    except OSError as exc:
        raise _path_escape_error() from exc
    if dest == rr or dest == dr or dest in rr.parents:
        raise _path_escape_error()
    if is_run_source_dir(dest):
        raise _path_escape_error()
    for anc in dest.parents:
        if anc != rr and is_run_source_dir(anc):
            raise _path_escape_error()
    _check_sibling_run_dirs(dest, rr, dr)
    if dest.is_relative_to(dr) and not dest.is_relative_to(rr) and dest.parent == dr:
        raise _path_escape_error()
    return dest
