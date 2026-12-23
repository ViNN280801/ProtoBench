"""Optimistic digest check and atomic replacement under the connection-file writer lock."""

from __future__ import annotations

import hashlib
import re
import time
from dataclasses import dataclass, replace
from pathlib import Path
from uuid import uuid4

from protobench.application.connection_profiles import ProfileConflict
from protobench.domain.formats.document import FormatError, fail
from protobench.domain.validation import issue
from protobench.infrastructure.connection_files import MAX_COPIES, directory_writer
from protobench.infrastructure.connection_tree import MAX_BYTES
from protobench.infrastructure.formats import Document, TreeCodec
from protobench.infrastructure.profile_ini import atomic_write, read_limited


def _format(path: Path) -> str:
    fmt = path.suffix.lower()[1:]
    return "yaml" if fmt == "yml" else fmt


def _digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _previous(path: Path, expected: str | None) -> bytes | None:
    if path.is_symlink() or path.is_junction():
        fail("", "formats.io")
    old = read_limited(path, MAX_BYTES) if path.exists() else None
    if (None if old is None else _digest(old)) != expected:
        fail("", "formats.conflict")
    return old


def _backup(path: Path, data: bytes) -> None:
    folder = path.parent / "backups"
    pattern = re.compile(re.escape(path.name) + r"\.[0-9]{20}-[a-f0-9]{32}\.bak")
    previous = sorted(
        (
            p
            for p in folder.iterdir()
            if pattern.fullmatch(p.name) and not p.is_symlink() and p.is_file()
        ),
        reverse=True,
    )
    atomic_write(folder / f"{path.name}.{time.time_ns():020d}-{uuid4().hex}.bak", data)
    for obsolete in previous[MAX_COPIES - 1 :]:
        obsolete.unlink()


@dataclass(frozen=True, slots=True)
class Files:
    codec: TreeCodec
    writer: str

    def _document(self, path: Path, data: bytes) -> Document:
        doc = self.codec.decode(data, _format(path), source=str(path))
        return replace(doc, disk_digest=_digest(data))

    def read(self, path: Path) -> Document:
        try:
            return self._document(path, read_limited(path, MAX_BYTES))
        except OSError as exc:
            raise FormatError(issue("formats.io"), source=str(path)) from exc

    def save(self, doc: Document, path: Path) -> Document:
        """Pass disk_digest=None for a new destination. Never clobber an unseen file."""
        try:
            tree = doc.root.tree()
            tree["app"]["version"] = self.writer
            stamped = self.codec.validate(tree, source=str(path))
            data = self.codec.encode(stamped, _format(path))
            result = self._document(path, data)
            if result.digest != stamped.digest:
                fail("", "formats.value")
            with directory_writer(path.parent):
                old = _previous(path, doc.disk_digest)
                _backup(path, old if old is not None else data)
                _previous(path, doc.disk_digest)
                atomic_write(path, data)
            return result
        except FormatError as exc:
            raise FormatError(exc.problem, exc.problem.line, str(path)) from exc
        except ProfileConflict as exc:
            raise FormatError(issue("formats.conflict"), source=str(path)) from exc
        except (OSError, ValueError) as exc:
            raise FormatError(issue("formats.io"), source=str(path)) from exc
