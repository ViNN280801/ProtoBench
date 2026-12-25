"""Bundled reference protocol and starter program browser helpers."""

from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
from functools import partial
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path, PurePosixPath
from typing import Any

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

from protobench.application.library_programs import (
    LibraryProgramEntry,
    ProgramLibraryItem,
    retarget_program_protocol,
)
from protobench.application.protocol_editor import (
    LibraryEntry,
    ProtocolFiles,
    Row,
    Stored,
)
from protobench.domain.formats.document import Finding, FormatError
from protobench.domain.formats.project import Projection
from protobench.domain.model.experiment import ExperimentDocument, ProtocolRef
from protobench.domain.model.experiment_preflight import BoundProtocol, preflight
from protobench.domain.model.protocol import Protocol
from protobench.domain.validation import Level
from protobench.presentation import messages
from protobench.presentation.connection.profile_tools import file_task
from protobench.presentation.context import UiContext
from protobench.presentation.protocol.files import request_value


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
        ctx.t("programs.file_filter"),
    )
    if not chosen:
        return None
    result = Path(chosen)
    return result if result.suffix else result.with_suffix(".json")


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


def _protocol_bytes(stored: Stored) -> bytes:
    tree = stored.draft.tree()
    raw = json.dumps(tree, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode(
        "utf-8"
    )
    digest = hashlib.sha256(raw).hexdigest()
    if stored.disk and digest != stored.disk:
        raise FormatError(Finding("formats.conflict"))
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
) -> None:
    bound = {
        role.id: BoundProtocol(proto_by_pid[role.protocol.id], role.protocol)
        for role in model.roles
        if role.protocol.id in proto_by_pid
    }
    if any(item.level == Level.ERROR for item in preflight(model, protocols=bound)):
        raise FormatError(Finding("formats.value"))


def _codec_or_raise(codec: Any) -> Any:
    if codec is None:
        raise FormatError(Finding("formats.io"))
    return codec


def materialize_program_copy(
    ctx: UiContext, codec: Any, entry: LibraryProgramEntry
) -> tuple[Path, tuple[Path, ...]]:
    """Write runnable bundled protocol bytes and program into user cache for opening."""
    _codec_or_raise(codec)
    files = ctx.protocol_files()
    item = file_task(partial(files.read_program_entry, entry))
    model = item.model
    by_key = {e.key: e for e in file_task(lambda: files.entries())}
    cache_dir = Path(ctx.settings_path).parent / "library_copies"
    _check_outside_library(files, cache_dir)
    proto_models: dict[str, Protocol] = {}
    proto_paths: list[Path] = []
    used_names: set[str] = set()
    for pid, ref in _role_refs(model).items():
        proto_entry = by_key.get(pid)
        if proto_entry is None:
            raise FormatError(Finding("formats.conflict"))
        stored = file_task(partial(files.read_entry, proto_entry))
        name = PurePosixPath(ref.file).name or PurePosixPath(proto_entry.relative).name
        if name in used_names or name in ("", ".", ".."):
            name = PurePosixPath(proto_entry.relative).name
        used_names.add(name)
        target = cache_dir / name
        atomic_write_bytes(target, _protocol_bytes(stored))
        proto_models[pid] = Projection().project(stored.draft.tree())
        proto_paths.append(target)
    _preflight_errors_free(model, proto_models)
    prog_name = PurePosixPath(entry.relative).name
    if prog_name in used_names:
        prog_name = f"{entry.key}_program.json"
    program_path = cache_dir / prog_name
    atomic_write_bytes(program_path, codec.encode(codec.from_model(model)))
    return program_path, tuple(proto_paths)


def _unique_protocol_path(
    directory: Path, stem: str, index: int, total: int, reserved: Path
) -> Path:
    name = f"{stem}_protocol.json" if total == 1 else f"{stem}_protocol_{index}.json"
    candidate = directory / name
    counter = 2
    while candidate.exists() or candidate == reserved:
        candidate = directory / f"{candidate.stem}_{counter}{candidate.suffix}"
        counter += 1
    return candidate


def save_program_copies(
    ctx: UiContext, codec: Any, entry: LibraryProgramEntry, program_path: Path
) -> tuple[Path, tuple[Path, ...]]:
    """Clone referenced protocols alongside ``program_path`` and retarget program copy."""
    _codec_or_raise(codec)
    files = ctx.protocol_files()
    _check_outside_library(files, program_path)
    _check_outside_library(files, program_path.parent)
    model = file_task(partial(files.read_program_entry, entry)).model
    refs = _role_refs(model)
    by_key = {e.key: e for e in file_task(lambda: files.entries())}
    directory = program_path.parent
    directory.mkdir(parents=True, exist_ok=True)
    stem = re.sub(r"[^A-Za-z0-9_-]+", "_", program_path.stem).strip("_")[:40] or "program"
    tree: dict[str, Any] = model.to_tree()
    proto_by_pid: dict[str, Protocol] = {}
    proto_paths: list[Path] = []
    total = len(refs)
    for index, (pid, _ref) in enumerate(refs.items(), 1):
        proto_entry = by_key.get(pid)
        if proto_entry is None:
            raise FormatError(Finding("formats.conflict"))
        clone = file_task(partial(files.copy, proto_entry))
        target = _unique_protocol_path(directory, stem, index, total, program_path)
        _check_outside_library(files, target)
        saved = file_task(partial(files.save, clone, target, None))
        info = clone.record(Row())["protocol"]
        version = info.get("version")
        tree = retarget_program_protocol(
            tree,
            from_protocol_id=pid,
            to_protocol_id=str(info["id"]),
            to_version=str(version) if version is not None else None,
            to_file=target.name,
        )
        proto_by_pid[str(info["id"])] = Projection().project(saved.draft.tree())
        proto_paths.append(target)
    doc = codec.validate(tree)
    retargeted = doc.experiment
    _preflight_errors_free(retargeted, proto_by_pid)
    atomic_write_bytes(program_path, codec.encode(doc))
    return program_path, tuple(proto_paths)
