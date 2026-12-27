"""A run CSV and its manifest must agree after a cancelled or failed export."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from protobench.application.export_common import ExportCancelledError
from protobench.application.export_layouts import write_csv_rows


OLD_CSV = b"time,old\r\n0,1\r\n"
OLD_META = b'{"run_id":"r","count":1}\n'
NEW_META = '{"run_id":"r","count":2}\n'
EXTERNAL = b"another writer"


def _contents(root: Path) -> dict[str, bytes]:
    return {path.name: path.read_bytes() for path in root.iterdir()}


@pytest.mark.parametrize("csv_exists", (False, True))
@pytest.mark.parametrize("meta_exists", (False, True))
@pytest.mark.parametrize("failure", ("early", "late", "replace"))
def test_run_csv_failure_preserves_both_files(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    csv_exists: bool,
    meta_exists: bool,
    failure: str,
) -> None:
    csv = tmp_path / "reading.csv"
    meta = tmp_path / "run.json"
    if csv_exists:
        csv.write_bytes(OLD_CSV)
    if meta_exists:
        meta.write_bytes(OLD_META)
    before = _contents(tmp_path)
    replace = os.replace

    def replace_file(src: Path, dst: Path) -> None:
        if dst == csv and failure == "replace":
            raise OSError("CSV replace failed")
        replace(src, dst)

    def cancelled() -> bool:
        if failure == "early":
            return True
        return failure == "late" and meta.exists() and meta.read_text() == NEW_META

    monkeypatch.setattr(os, "replace", replace_file)
    with pytest.raises(OSError if failure == "replace" else ExportCancelledError):
        write_csv_rows(
            csv, ("new",), ((3,), (4,)), sidecar=(meta.name, NEW_META), cancel_check=cancelled
        )
    assert _contents(tmp_path) == before


@pytest.mark.parametrize("name", ("reading.csv", "run.json"))
@pytest.mark.parametrize("phase", ("staged", "published"))
@pytest.mark.parametrize("present", (False, True))
def test_run_csv_refuses_concurrent_changes(
    tmp_path: Path, name: str, phase: str, present: bool
) -> None:
    csv = tmp_path / "reading.csv"
    meta = tmp_path / "run.json"
    changed = tmp_path / name
    csv.write_bytes(OLD_CSV)
    meta.write_bytes(OLD_META)
    if not present:
        changed.unlink()
    before = _contents(tmp_path)

    def after_staging(done: int, total: int) -> None:
        if phase == "staged" and done == total:
            changed.write_bytes(EXTERNAL)

    def before_csv_replace() -> bool:
        if phase == "published" and meta.exists() and meta.read_text() == NEW_META:
            changed.write_bytes(EXTERNAL)
        return False

    with pytest.raises(ValueError):
        write_csv_rows(
            csv,
            ("new",),
            ((3,), (4,)),
            sidecar=(meta.name, NEW_META),
            cancel_check=before_csv_replace,
            progress=after_staging,
        )
    assert _contents(tmp_path) == before | {name: EXTERNAL}


def test_run_csv_rejects_same_target_for_both_files(tmp_path: Path) -> None:
    csv = tmp_path / "reading.csv"
    csv.write_bytes(OLD_CSV)
    with pytest.raises(ValueError):
        write_csv_rows(csv, ("new",), ((3,),), sidecar=(csv.name, NEW_META))
    assert _contents(tmp_path) == {csv.name: OLD_CSV}


@pytest.mark.parametrize("name", ("reading.csv", "run.json"))
def test_export_never_publishes_or_removes_replaced_temporary_file(
    tmp_path: Path, name: str
) -> None:
    csv = tmp_path / "reading.csv"
    meta = tmp_path / "run.json"
    csv.write_bytes(OLD_CSV)
    meta.write_bytes(OLD_META)
    replacement = tmp_path / "other"
    replacement.write_bytes(EXTERNAL)

    def replace_staged_file(done: int, total: int) -> None:
        if done == (257 if name == "reading.csv" else 256):
            (staged,) = tmp_path.glob(f".{name}.*.tmp")
            os.replace(replacement, staged)

    with pytest.raises(ValueError):
        write_csv_rows(
            csv,
            ("new",),
            ((n,) for n in range(257)),
            sidecar=(meta.name, NEW_META),
            progress=replace_staged_file,
        )
    assert csv.read_bytes() == OLD_CSV and meta.read_bytes() == OLD_META
    (other,) = tmp_path.glob("*.tmp")
    assert other.read_bytes() == EXTERNAL


def test_second_rename_failure_retains_the_original_manifest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    csv = tmp_path / "reading.csv"
    meta = tmp_path / "run.json"
    csv.write_bytes(OLD_CSV)
    meta.write_bytes(OLD_META)
    replace = os.replace

    def fail_after_first_replace(src: Path, dst: Path) -> None:
        if meta.read_bytes() == NEW_META.encode():
            raise OSError("storage unavailable")
        replace(src, dst)

    monkeypatch.setattr(os, "replace", fail_after_first_replace)
    with pytest.raises(OSError, match="storage unavailable"):
        write_csv_rows(csv, ("new",), ((3,),), sidecar=(meta.name, NEW_META))
    assert csv.read_bytes() == OLD_CSV
    (backup,) = tmp_path.glob("*.tmp")
    assert backup.read_bytes() == OLD_META
