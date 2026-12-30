"""Managed connection files and portable exports, with per-file rollback copies."""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Generator
from contextlib import contextmanager
import time
from pathlib import Path
from uuid import uuid4

from PySide6.QtCore import QLockFile

from protobench_storage.formats.files import MAX_COPIES as MAX_COPIES
from protobench_storage.locks import LockConflict, writer_guard

from protobench_ui.application.connection_profiles import (
    MAX_PHOTO_FILE_BYTES,
    ChannelDraft,
    ConnectionProfile,
    ProfileEntry,
)
from protobench_ui.application.devices.aliases import AliasRegistry, AliasError
from protobench_ui.application.connection_profiles import ImportIssue, ProfileConflict
from protobench_ui.infrastructure import connection_json as codec
from protobench_storage.connection_tree import MAX_BYTES, parse, render
from protobench_ui.infrastructure.profile_ini import atomic_write, read_limited

_MANAGED = re.compile(r"[a-f0-9]{32}\.json")


def _regular(path: Path, limit: int = MAX_BYTES) -> bytes:
    data = read_limited(path, limit)
    if len(data) > limit:
        raise ValueError("file size")
    return data


def _no_link(path: Path) -> None:
    if path.is_symlink() or path.is_junction():
        raise ValueError("link")


@contextmanager
def qt_directory_writer(folder: Path) -> Generator[None]:
    """Share exclusion with standalone storage and keep Qt stale-lock detection."""
    with writer_guard(folder) as lock_path:
        lock = QLockFile(str(lock_path))
        lock.setStaleLockTime(0)  # A live writer never expires during a long save.
        if not lock.tryLock(0):
            if lock.error() == QLockFile.LockError.LockFailedError:
                raise LockConflict("conflict")
            raise OSError("write lock")
        try:
            yield
        finally:
            lock.unlock()


@contextmanager
def directory_writer(folder: Path) -> Generator[None]:
    """Serialize the entire directory because names must be unique across files."""
    try:
        with qt_directory_writer(folder):
            yield
    except LockConflict as exc:
        raise ProfileConflict("conflict") from exc


def _next(text: str, pos: int) -> int:
    while pos < len(text) and text[pos] in " \t\n\r,:":
        pos += 1
    return pos


def _line(data: bytes, path: str) -> int:
    """Walk only the path to the rejected JSON member, once, on error."""
    text = data.decode("utf-8")
    cursor = _next(text, 0)
    marker = cursor
    decoder = json.JSONDecoder()
    for part in re.findall(r"[a-zA-Z0-9_-]+", path):
        is_object = text[cursor] == "{"
        pos = _next(text, cursor + 1)
        index = 0
        while text[pos] not in "]}":
            start = pos
            key: str = str(index)
            if is_object:
                key, pos = decoder.raw_decode(text, pos)
                pos = _next(text, pos)
            if key == part:
                marker = start
                cursor = pos
                break
            _, pos = decoder.raw_decode(text, pos)
            pos = _next(text, pos)
            index += 1
        else:
            break
    return text.count("\n", 0, marker) + 1


def _decode[T](path: Path, decoder: Callable[[bytes], T]) -> T:
    data = _regular(path)
    try:
        return decoder(data)
    except AliasError:
        raise
    except json.JSONDecodeError as exc:
        raise ImportIssue("$", exc.lineno) from exc
    except ValueError as exc:
        writer = exc.writer if isinstance(exc, ImportIssue) else ""
        field = str(exc) if str(exc).startswith("$.") else "$"
        try:
            line = _line(data, field)
        except (ValueError, IndexError, RecursionError):
            line = 1
        raise ImportIssue(field[:256], line, writer) from exc


class ConnectionFiles:
    def __init__(self, root: Path, version: str) -> None:
        self.root = root
        self.version = version

    def encode_draft(self, draft: ChannelDraft) -> str:
        return render(codec.draft_tree(draft)).decode()

    def decode_draft(self, text: str) -> ChannelDraft:
        return codec.decode_draft(parse(text.encode()))

    def read(self, path: Path) -> tuple[ConnectionProfile, bool]:
        return _decode(path, codec.decode_profile)

    def read_aliases(self, path: Path) -> tuple[AliasRegistry, bool]:
        return _decode(path, codec.decode_aliases)

    def read_protocol(self, path: Path) -> bytes:
        return render(_decode(path, codec.protocol_tree))

    def read_photo(self, path: Path) -> bytes:
        return _regular(path, MAX_PHOTO_FILE_BYTES)

    def new_path(self) -> Path:
        return self.root / f"{uuid4().hex}.json"

    def list_profiles(self) -> tuple[list[ProfileEntry], int]:
        _no_link(self.root)
        entries: list[ProfileEntry] = []
        errors = 0
        if self.root.exists():
            for path in self.root.iterdir():
                if not _MANAGED.fullmatch(path.name):
                    continue
                try:
                    _no_link(path)
                    profile, migrated = self.read(path)
                    entries.append(ProfileEntry(path, profile, migrated, path.stat().st_mtime))
                except (ValueError, OSError):
                    errors += 1
        entries.sort(key=lambda e: e.profile.name.casefold())
        return entries, errors

    def copies(self, path: Path) -> list[Path]:
        folder = path.parent / "backups"
        _no_link(folder)
        if not folder.exists():
            return []
        pattern = re.compile(re.escape(path.name) + r"\.[0-9]{20}-[a-f0-9]{32}\.bak")
        return sorted(
            (
                item
                for item in folder.iterdir()
                if pattern.fullmatch(item.name) and not item.is_symlink() and item.is_file()
            ),
            reverse=True,
        )

    def _write(self, path: Path, old: bytes | None, new: bytes | None) -> None:
        if new is None and old is None:
            return
        previous = self.copies(path)
        backup = path.parent / "backups" / f"{path.name}.{time.time_ns():020d}-{uuid4().hex}.bak"
        payload = old if old is not None else new
        assert payload is not None
        atomic_write(backup, payload)
        for item in previous[MAX_COPIES - 1 :]:
            item.unlink()
        if new is None:
            path.unlink()
        else:
            atomic_write(path, new)

    def change(
        self, path: Path, before: ConnectionProfile | None, after: ConnectionProfile | None
    ) -> None:
        if path.parent != self.root or not _MANAGED.fullmatch(path.name):
            raise ValueError("profile path")
        _no_link(self.root)
        with directory_writer(self.root):
            self._change_locked(path, before, after)

    def _change_locked(
        self, path: Path, before: ConnectionProfile | None, after: ConnectionProfile | None
    ) -> None:
        _no_link(path)
        old = _regular(path) if path.exists() else None
        current = codec.decode_profile(old)[0] if old is not None else None
        if current != before:
            raise ProfileConflict("conflict")
        new = None
        if after is not None:
            new = codec.encode_profile(after, self.version)
            codec.decode_profile(new)
            if before is None or before.name != after.name:
                entries, _ = self.list_profiles()
                if any(
                    e.path != path and e.profile.name.casefold() == after.name.casefold()
                    for e in entries
                ):
                    raise ValueError("duplicate")
        self._write(path, old, new)

    def _export(self, path: Path, data: bytes) -> None:
        _no_link(path)
        if path.resolve().is_relative_to(self.root.resolve()):
            raise ValueError("managed destination")
        with directory_writer(path.parent):
            _no_link(path)
            self._write(path, _regular(path) if path.exists() else None, data)

    def export(self, path: Path, profile: ConnectionProfile) -> None:
        data = codec.encode_profile(profile, self.version)
        codec.decode_profile(data)
        self._export(path, data)

    def export_aliases(self, path: Path, registry: AliasRegistry) -> None:
        data = codec.encode_aliases(registry, self.version)
        codec.decode_aliases(data)
        self._export(path, data)
