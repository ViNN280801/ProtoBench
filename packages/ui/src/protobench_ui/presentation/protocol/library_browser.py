"""Bundled reference protocol and starter program browser helpers."""

from __future__ import annotations

import os
import re
import tempfile
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass
from functools import partial
from pathlib import Path, PurePosixPath
from typing import Any
from uuid import uuid4

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from protobench_ui.application.experiment_editor import ProgramCodecPort
from protobench_ui.application.library_programs import (
    LibraryProgramEntry,
    ProgramLibraryItem,
    retarget_program_protocol,
)
from protobench_ui.application.protocol_editor import (
    Draft,
    LibraryEntry,
    ProtocolFiles,
    Stored,
)
from protobench_storage.formats.document import Finding, FormatError
from protobench_storage.formats.project import Projection
from protobench_storage.experiment import ExperimentDocument, ProtocolRef
from protobench_storage.experiment_preflight import BoundProtocol, preflight
from protobench_frames.model.protocol import Protocol
from protobench_core.validation import Level
from protobench_ui.presentation import messages
from protobench_ui.presentation.connection.profile_tools import file_task
from protobench_ui.presentation.context import UiContext
from protobench_ui.presentation.protocol.files import request_value


def choose_reference_entry(
    ctx: UiContext, parent: QWidget, entries: Sequence[LibraryEntry]
) -> LibraryEntry | None:
    """Ask the user to pick one library entry label; None on cancel."""
    options = {f"{e.key} ({e.version})" if e.version else e.key: e for e in entries}
    choice = request_value(
        ctx, parent, "library.reference_title", "library.choose_reference", list(options)
    )
    return options.get(choice) if choice else None


def reference_banner_text(ctx: UiContext, entry: LibraryEntry) -> str:
    """Localized read-only banner text with short digest."""
    return ctx.t(
        "library.reference_banner",
        id=entry.key,
        version=entry.version,
        digest=entry.digest[:12],
    )


class ProgramLibraryDialog(QDialog):
    """Modal chooser for bundled starter programs with explicit copy actions."""

    def __init__(
        self,
        ctx: UiContext,
        entries: Sequence[LibraryProgramEntry],
        previews: Mapping[str, ProgramLibraryItem | None],
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.ctx = ctx
        self._entries = tuple(entries)
        self._previews = dict(previews)
        self.selected_action: str | None = None
        self.setObjectName("library_program_dialog")
        self._entry_label = QLabel(self)
        self._entry_label.setWordWrap(True)
        self.entry_combo = QComboBox(self)
        self.entry_combo.setObjectName("library_program_combo")
        self.entry_combo.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon
        )
        self.entry_combo.currentIndexChanged.connect(self._on_index_changed)
        form = QFormLayout()
        form.addRow(self._entry_label, self.entry_combo)
        self.preview_label = QLabel(self)
        self.preview_label.setObjectName("library_program_preview")
        self.preview_label.setWordWrap(True)
        self.preview_label.setTextFormat(Qt.TextFormat.PlainText)
        buttons = QHBoxLayout()
        self.open_copy_button = QPushButton(self)
        self.open_copy_button.setObjectName("library_open_program_copy")
        self.create_copies_button = QPushButton(self)
        self.create_copies_button.setObjectName("library_create_program_copies")
        self.cancel_button = QPushButton(self)
        self.cancel_button.setObjectName("library_cancel_programs")
        for button in (self.open_copy_button, self.create_copies_button, self.cancel_button):
            buttons.addWidget(button)
        layout = QVBoxLayout(self)
        layout.addLayout(form)
        layout.addWidget(self.preview_label, 1)
        layout.addLayout(buttons)
        self.open_copy_button.clicked.connect(lambda: self._accept_action("open"))
        self.create_copies_button.clicked.connect(lambda: self._accept_action("copy"))
        self.cancel_button.clicked.connect(self.reject)
        self._unsub_lang: Callable[[], None] | None = ctx.translator.subscribe(
            lambda _lang: self.retranslate()
        )
        self.retranslate()

    def selected_entry(self) -> LibraryProgramEntry:
        return self._entries[self.entry_combo.currentIndex()]

    def _on_index_changed(self, _index: int) -> None:
        self._update_preview()

    def _update_preview(self) -> None:
        item = self._previews.get(self.selected_entry().key)
        t = self.ctx.t
        if item is None:
            self.preview_label.setText(t("library.program_preview_unavailable"))
        else:
            self.preview_label.setText(
                t(
                    "library.program_preview",
                    name=item.model.name,
                    count=len(item.model.roles),
                    version=item.entry.version,
                )
            )

    def _accept_action(self, action: str) -> None:
        self.selected_action = action
        super().accept()

    def accept(self) -> None:
        if self.selected_action is None:
            self.selected_action = "open"
        super().accept()

    def reject(self) -> None:
        self.selected_action = None
        super().reject()

    def done(self, result: int) -> None:
        if self._unsub_lang is not None:
            self._unsub_lang()
            self._unsub_lang = None
        super().done(result)

    def retranslate(self) -> None:
        t = self.ctx.t
        index = max(0, self.entry_combo.currentIndex())
        self.entry_combo.blockSignals(True)
        self.entry_combo.clear()
        for entry in self._entries:
            self.entry_combo.addItem(
                t(
                    "library.program_item",
                    key=entry.key,
                    version=entry.version,
                    digest=entry.digest[:12],
                )
            )
        self.entry_combo.setCurrentIndex(min(index, len(self._entries) - 1))
        self.entry_combo.blockSignals(False)
        self.setWindowTitle(t("library.programs_title"))
        self.entry_combo.setAccessibleName(t("library.entry_label"))
        self._entry_label.setText(t("library.entry_label"))
        self._entry_label.setBuddy(self.entry_combo)
        for button, key in (
            (self.open_copy_button, "library.open_program_copy"),
            (self.create_copies_button, "library.create_my_copies"),
            (self.cancel_button, "common.cancel"),
        ):
            label = t(key)
            button.setText(label)
            button.setToolTip(label)
            button.setAccessibleName(label)
        self._update_preview()


def browse_program_library(
    ctx: UiContext, parent: QWidget, files: ProtocolFiles
) -> tuple[LibraryProgramEntry, str] | None:
    """Load bundled program entries and run the modal chooser, or None on cancel/empty."""
    entries = file_task(lambda: files.program_entries())
    if not entries:
        messages.inform(
            parent,
            ctx.t("library.programs_title"),
            ctx.t("library.no_programs"),
            ctx.t("common.close"),
        )
        return None
    previews: dict[str, ProgramLibraryItem | None] = {}
    for entry in entries:
        try:
            previews[entry.key] = file_task(partial(files.read_program_entry, entry))
        except FormatError:
            previews[entry.key] = None
    dialog = ProgramLibraryDialog(ctx, entries, previews, parent)
    try:
        dialog.exec()
        entry = dialog.selected_entry()
        action = dialog.selected_action
    finally:
        dialog.deleteLater()
    if action is None:
        return None
    return entry, action


def choose_program_save_path(
    ctx: UiContext, parent: QWidget, entry: LibraryProgramEntry, default_dir: str
) -> Path | None:
    """Ask for a single user program Save As destination; None on cancel."""
    base = default_dir or str(Path(ctx.settings_path).parent)
    chosen, _filter = QFileDialog.getSaveFileName(
        parent,
        ctx.t("library.save_as_title"),
        str(Path(base) / f"{entry.key}.json"),
        ctx.t("library.programs_file_filter"),
    )
    if not chosen:
        return None
    return Path(chosen).with_suffix(".json")


def confirm_overwrite(ctx: UiContext, parent: QWidget, path: Path) -> bool:
    """Confirm replacing an existing user destination file."""
    t = ctx.t
    return (
        messages.ask(
            parent,
            t("library.save_as_title"),
            t("library.overwrite", path=str(path)),
            [(t("common.ok"), "accept"), (t("common.cancel"), "reject")],
            default=1,
        )
        == 0
    )


def atomic_write_bytes(path: Path, data: bytes) -> None:
    """Atomically write bytes via a temporary file in the destination directory."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(dir=path.parent, prefix=".lib-", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
        os.replace(temporary, path)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise


@dataclass(frozen=True, slots=True)
class MaterializedProtocol:
    protocol_id: str
    path: Path


@dataclass(frozen=True, slots=True)
class MaterializedProgram:
    program_path: Path
    protocols: tuple[MaterializedProtocol, ...]

    @property
    def protocol_paths(self) -> tuple[Path, ...]:
        return tuple(item.path for item in self.protocols)


def _protocol_codec(files: ProtocolFiles) -> Any:
    return _codec_or_raise(getattr(files, "codec", None))


def _protocol_bytes(stored: Stored, files: ProtocolFiles) -> bytes:
    codec = _protocol_codec(files)
    doc = codec.validate(stored.draft.tree())
    if doc.digest != stored.digest:
        raise FormatError(Finding("formats.conflict"))
    raw: bytes = codec.encode(doc, "json")
    return raw


def _role_refs(model: ExperimentDocument) -> dict[str, ProtocolRef]:
    refs: dict[str, ProtocolRef] = {}
    for role in model.roles:
        if role.protocol.id and role.protocol.id not in refs:
            refs[role.protocol.id] = role.protocol
    return refs


def _library_root(files: ProtocolFiles) -> Path | None:
    root: object = getattr(files, "library", None)
    return root if isinstance(root, Path) else None


def _check_outside_library(files: ProtocolFiles, path: Path) -> None:
    root = _library_root(files)
    if root is not None:
        try:
            if path.resolve().is_relative_to(root.resolve()):
                raise FormatError(Finding("formats.io"))
        except (OSError, RuntimeError) as exc:
            raise FormatError(Finding("formats.io")) from exc


def _preflight_errors_free(
    model: ExperimentDocument,
    proto_by_pid: Mapping[str, Protocol],
    pins_by_pid: Mapping[str, ProtocolRef] | None = None,
) -> None:
    bound: dict[str, BoundProtocol] = {}
    for role in model.roles:
        proto = proto_by_pid.get(role.protocol.id)
        if proto is None:
            continue
        pin = pins_by_pid.get(role.protocol.id) if pins_by_pid is not None else role.protocol
        bound[role.id] = BoundProtocol(proto, pin)
    if any(item.level == Level.ERROR for item in preflight(model, protocols=bound)):
        raise FormatError(Finding("formats.value"))


def _codec_or_raise[T](codec: T | None) -> T:
    if codec is None:
        raise FormatError(Finding("formats.io"))
    return codec


def _remove_empty_dirs(directories: Iterable[Path]) -> None:
    for directory in directories:
        try:
            directory.rmdir()
        except OSError:
            pass


def _unlink_quietly(path: Path) -> None:
    try:
        path.unlink(missing_ok=True)
    except OSError:
        pass


def _prepare_directories(directory: Path) -> list[Path]:
    missing: list[Path] = []
    cursor = directory
    while not cursor.exists():
        missing.append(cursor)
        if cursor.parent == cursor:
            break
        cursor = cursor.parent
    try:
        directory.mkdir(parents=True, exist_ok=True)
    except BaseException:
        _remove_empty_dirs(missing)
        raise
    return missing


def _write_staged_bytes(path: Path, data: bytes) -> None:
    with path.open("wb") as handle:
        handle.write(data)
        handle.flush()
        os.fsync(handle.fileno())


def _verify_program_round_trip(codec: ProgramCodecPort, raw: bytes, digest: str) -> None:
    decoded = codec.decode(raw, "json")
    issues: tuple[Finding, ...] = decoded.issues
    if decoded.digest != digest or any(f.level == Level.ERROR for f in issues):
        raise FormatError(Finding("formats.value"))


def _clone_protocol_output(
    files: ProtocolFiles, clone: Draft, target: Path
) -> tuple[bytes, ProtocolRef, Protocol, str | None]:
    codec = _protocol_codec(files)
    tree = clone.tree()
    writer = getattr(getattr(files, "files", None), "writer", None)
    if isinstance(writer, str) and writer and isinstance(tree.get("app"), dict):
        tree["app"]["version"] = writer
    doc = codec.validate(tree, source=str(target))
    checked = files.check(Draft(doc.root.tree()), "", None)
    errors = [item for item in checked.issues if item.level == Level.ERROR]
    if errors:
        raise FormatError(errors[0], source=str(target))
    raw = codec.encode(doc, "json")
    decoded = codec.decode(raw, "json", source=str(target))
    findings: tuple[Finding, ...] = decoded.issues
    if any(f.level == Level.ERROR for f in findings) or decoded.digest != doc.digest:
        raise FormatError(Finding("formats.value"), source=str(target))
    info = decoded.root.tree()["protocol"]
    raw_version = info.get("version")
    version = str(raw_version) if raw_version is not None else ""
    ref = ProtocolRef(
        id=str(info["id"]),
        version=version,
        digest=decoded.digest,
        file=target.name,
    )
    model = Projection().project(decoded.root.tree())
    return raw, ref, model, (str(raw_version) if raw_version is not None else None)


def materialize_program_copy(
    ctx: UiContext, codec: ProgramCodecPort | None, entry: LibraryProgramEntry
) -> MaterializedProgram:
    """Write verified bundled protocols and program into a fresh user-cache folder."""
    program_codec = _codec_or_raise(codec)
    files = ctx.protocol_files()
    item = file_task(partial(files.read_program_entry, entry))
    model = item.model
    refs = _role_refs(model)
    by_key = {e.key: e for e in file_task(lambda: files.entries())}
    for pid in refs:
        if pid not in by_key:
            raise FormatError(Finding("formats.conflict"))

    cache_dir = Path(ctx.settings_path).parent / "library_copies"
    _check_outside_library(files, cache_dir)
    proto_models: dict[str, Protocol] = {}
    proto_outputs: list[tuple[str, str, bytes]] = []
    used_names: set[str] = set()
    for pid, ref in refs.items():
        proto_entry = by_key[pid]
        stored = file_task(partial(files.read_entry, proto_entry))
        name = PurePosixPath(ref.file).name or PurePosixPath(proto_entry.relative).name
        if name in used_names or name in ("", ".", ".."):
            name = PurePosixPath(proto_entry.relative).name
        used_names.add(name)
        proto_models[pid] = Projection().project(stored.draft.tree())
        proto_outputs.append((pid, name, _protocol_bytes(stored, files)))
    _preflight_errors_free(model, proto_models)

    prog_name = PurePosixPath(entry.relative).name
    if prog_name in used_names:
        prog_name = f"{entry.key}_program.json"
    prog_doc = program_codec.from_model(model)
    program_bytes = program_codec.encode(prog_doc)
    _verify_program_round_trip(program_codec, program_bytes, prog_doc.digest)

    slug = re.sub(r"[^A-Za-z0-9_-]+", "_", entry.key).strip("_")[:40] or "program"
    created_root_dirs = _prepare_directories(cache_dir)
    run_dir = cache_dir / f"{slug}-{uuid4().hex[:12]}"
    written: list[Path] = []
    try:
        run_dir.mkdir()
        for _pid, name, data in proto_outputs:
            target = run_dir / name
            _check_outside_library(files, target)
            _write_staged_bytes(target, data)
            written.append(target)
        program_path = run_dir / prog_name
        _write_staged_bytes(program_path, program_bytes)
        written.append(program_path)
    except BaseException:
        for path in reversed(written):
            _unlink_quietly(path)
        _remove_empty_dirs([run_dir, *created_root_dirs])
        raise
    protocols = tuple(
        MaterializedProtocol(pid, run_dir / name) for pid, name, _data in proto_outputs
    )
    return MaterializedProgram(program_path=program_path, protocols=protocols)


def discard_materialized_program(materialized: MaterializedProgram) -> None:
    """Remove only files created by this materialization and its fresh folder."""
    _unlink_quietly(materialized.program_path)
    for item in materialized.protocols:
        _unlink_quietly(item.path)
    _remove_empty_dirs([materialized.program_path.parent])


def _unique_protocol_path(
    directory: Path,
    stem: str,
    index: int,
    total: int,
    reserved: Path,
    used: Collection[Path] = frozenset(),
) -> Path:
    name = f"{stem}_protocol.json" if total == 1 else f"{stem}_protocol_{index}.json"
    candidate = directory / name
    counter = 2
    while candidate.exists() or candidate == reserved or candidate in used:
        candidate = directory / f"{candidate.stem}_{counter}{candidate.suffix}"
        counter += 1
    return candidate


class _StagedSetCommit:
    """Stage protocol clones and program in a temp dir, then commit with full rollback."""

    def __init__(self, directory: Path, program_path: Path) -> None:
        self.directory = directory
        self.program_path = program_path
        self.old_program = program_path.read_bytes() if program_path.exists() else None
        self.created_dirs: list[Path] = []
        self.staging: Path | None = None
        self.staged_pairs: list[tuple[Path, Path]] = []
        self.program_staged: Path | None = None
        self.moved_protocols: list[Path] = []
        self.program_moved = False

    def run(
        self,
        protocol_outputs: Sequence[tuple[Path, bytes]],
        program_bytes: bytes,
    ) -> None:
        for target, _data in protocol_outputs:
            if target.exists() or target.is_symlink():
                raise FormatError(Finding("formats.conflict"))
        if self.program_path.is_symlink():
            raise FormatError(Finding("formats.io"))
        try:
            self._write_stage(protocol_outputs, program_bytes)
            for target, _data in protocol_outputs:
                if target.exists() or target.is_symlink():
                    raise FormatError(Finding("formats.conflict"))
            self._move_all()
        except BaseException:
            self.rollback()
            raise

    def _write_stage(
        self, protocol_outputs: Sequence[tuple[Path, bytes]], program_bytes: bytes
    ) -> None:
        self.created_dirs = _prepare_directories(self.directory)
        staging = Path(tempfile.mkdtemp(dir=self.directory, prefix=".lib-stage-"))
        self.staging = staging
        for index, (target, data) in enumerate(protocol_outputs):
            staged = staging / f"{index:04d}.json"
            _write_staged_bytes(staged, data)
            self.staged_pairs.append((staged, target))
        self.program_staged = staging / f"{len(self.staged_pairs):04d}.json"
        _write_staged_bytes(self.program_staged, program_bytes)

    def _move_all(self) -> None:
        for staged, target in self.staged_pairs:
            os.replace(staged, target)
            self.moved_protocols.append(target)
        if self.staging is None or self.program_staged is None:
            raise FormatError(Finding("formats.io"))
        os.replace(self.program_staged, self.program_path)
        self.program_moved = True
        self.staging.rmdir()
        self.staging = None

    def rollback(self) -> None:
        if self.program_moved:
            self._restore_program()
        for target in reversed(self.moved_protocols):
            _unlink_quietly(target)
        staging = self.staging
        if staging is not None and staging.exists():
            for child in staging.iterdir():
                _unlink_quietly(child)
            _remove_empty_dirs([staging])
        _remove_empty_dirs(self.created_dirs)

    def _restore_program(self) -> None:
        if self.old_program is None:
            _unlink_quietly(self.program_path)
            return
        try:
            atomic_write_bytes(self.program_path, self.old_program)
        except OSError:
            pass


def save_program_copies(
    ctx: UiContext, codec: ProgramCodecPort | None, entry: LibraryProgramEntry, program_path: Path
) -> tuple[Path, tuple[Path, ...]]:
    """Clone referenced protocols and retargeted program atomically as one JSON set."""
    program_codec = _codec_or_raise(codec)
    if program_path.suffix.lower() != ".json":
        raise ValueError("target program path must have a .json suffix")
    program_path = program_path.with_suffix(".json")
    files = ctx.protocol_files()
    _check_outside_library(files, program_path)
    _check_outside_library(files, program_path.parent)
    model = file_task(partial(files.read_program_entry, entry)).model
    refs = _role_refs(model)
    by_key = {e.key: e for e in file_task(lambda: files.entries())}
    for pid in refs:
        if pid not in by_key:
            raise FormatError(Finding("formats.conflict"))

    directory = program_path.parent
    stem = re.sub(r"[^A-Za-z0-9_-]+", "_", program_path.stem).strip("_")[:40] or "program"
    tree: dict[str, Any] = model.to_tree()
    proto_by_id: dict[str, Protocol] = {}
    pins_by_id: dict[str, ProtocolRef] = {}
    protocol_outputs: list[tuple[Path, bytes]] = []
    proto_paths: list[Path] = []
    used_paths: set[Path] = {program_path}
    total = len(refs)
    for index, (pid, _ref) in enumerate(refs.items(), 1):
        proto_entry = by_key[pid]
        clone = file_task(partial(files.copy, proto_entry))
        target = _unique_protocol_path(directory, stem, index, total, program_path, used_paths)
        used_paths.add(target)
        _check_outside_library(files, target)
        raw, pin, proto_model, raw_version = _clone_protocol_output(files, clone, target)
        tree = retarget_program_protocol(
            tree,
            from_protocol_id=pid,
            to_protocol_id=pin.id,
            to_version=raw_version,
            to_file=target.name,
            to_digest=pin.digest,
        )
        proto_by_id[pin.id] = proto_model
        pins_by_id[pin.id] = pin
        protocol_outputs.append((target, raw))
        proto_paths.append(target)

    doc = program_codec.validate(tree)
    _preflight_errors_free(doc.experiment, proto_by_id, pins_by_id)
    program_bytes = program_codec.encode(doc)
    _verify_program_round_trip(program_codec, program_bytes, doc.digest)

    _StagedSetCommit(directory, program_path).run(protocol_outputs, program_bytes)
    return program_path, tuple(proto_paths)
