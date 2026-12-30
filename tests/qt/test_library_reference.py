"""Qt tests for read-only reference protocols and bundled starter programs UX."""

from __future__ import annotations

import hashlib
import json
import os
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from PySide6.QtCore import QTimer, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QFileDialog, QInputDialog
from pytestqt.qtbot import QtBot

from protobench import lazy
from protobench.application.library_programs import LibraryProgramEntry
from protobench.application.protocol_editor import Draft, LibraryEntry, Row
from protobench.domain.formats.document import FormatError
from protobench.domain.formats.project import Projection
from protobench.domain.model.experiment import (
    ExperimentDocument,
    LogStep,
    ProtocolRef,
    Role,
    SendSpec,
    SendStep,
    StepKind,
)
from protobench.domain.model.experiment_preflight import BoundProtocol, preflight
from protobench.domain.validation import Level
from protobench.infrastructure.formats import ExperimentCodec
from protobench.infrastructure.protocol_editor import EditorFiles
from protobench.presentation import messages
from protobench.presentation.areas.programs import ProgramsArea
from protobench.presentation.areas.protocol_editor import ProtocolArea
from protobench.presentation.context import UiContext
from protobench_ui.presentation.protocol import library_browser as lb
from protobench.presentation.protocol.library_browser import ProgramLibraryDialog

pytestmark = pytest.mark.qt


@dataclass
class SyntheticBundle:
    root: Path
    files: EditorFiles
    proto_entries: tuple[LibraryEntry, ...]
    program_entries: tuple[LibraryProgramEntry, ...]
    proto_ids: dict[str, str]
    prog_ids: dict[str, str]

    def snapshot(self) -> dict[str, tuple[str, int]]:
        return {
            p.name: (hashlib.sha256(p.read_bytes()).hexdigest(), p.stat().st_mtime_ns)
            for p in sorted(self.root.iterdir())
            if p.is_file()
        }


def _protocol_manifest_item(
    files: EditorFiles, root: Path, pid: str, version: str
) -> dict[str, Any]:
    draft = (
        Draft.new(f"Synthetic {pid}", "0.1.0.0")
        .change(Row(), "protocol.id", pid)
        .change(Row(), "protocol.version", version)
        .add(Row("commands", "read"), "Read value")
    )
    doc = files.codec.validate(draft.tree())
    raw = files.codec.encode(doc)
    (root / f"{pid}.json").write_bytes(raw)
    return {
        "kind": "protocol",
        "id": pid,
        "version": version,
        "digest": doc.digest,
        "path": f"{pid}.json",
    }


def _program_manifest_item(
    root: Path, model: ExperimentDocument, key: str, version: str
) -> dict[str, Any]:
    codec = ExperimentCodec(lazy.load)
    raw = codec.encode(codec.from_model(model))
    filename = f"{key}.json"
    (root / filename).write_bytes(raw)
    return {
        "kind": "program",
        "id": key,
        "version": version,
        "digest": hashlib.sha256(raw).hexdigest(),
        "path": filename,
    }


def _starter_model(key: str, pid: str, version: str, filename: str) -> ExperimentDocument:
    return ExperimentDocument(
        id=key,
        name=f"Starter {key}",
        app_version="0.1.0.0",
        roles=(
            Role(
                "meter",
                ProtocolRef(id=pid, version=version, file=filename),
                response_timeout_ms=1000,
            ),
        ),
        program=(
            SendStep(id="s_read", send=SendSpec(role="meter", command="read")),
            LogStep(id="l_done", message="done"),
        ),
    )


@pytest.fixture
def bundle(tmp_path: Path, ui_ctx: UiContext) -> SyntheticBundle:
    root = tmp_path / "library"
    root.mkdir()
    files = EditorFiles(lazy.load, "0.1.0.0", root)
    p1 = _protocol_manifest_item(files, root, "proto_alpha", "2024-01-15")
    p2 = _protocol_manifest_item(files, root, "proto_beta", "2025-06-30")
    (root / "manifest.json").write_text(json.dumps({"entries": [p1, p2]}), encoding="utf-8")
    pr1 = _program_manifest_item(
        root,
        _starter_model("prog_one", "proto_alpha", "2024-01-15", "proto_alpha.json"),
        "prog_one",
        "1.0.0",
    )
    pr2 = _program_manifest_item(
        root,
        _starter_model("prog_two", "proto_beta", "2025-06-30", "proto_beta.json"),
        "prog_two",
        "2.0.0",
    )
    (root / "programs_manifest.json").write_text(
        json.dumps({"entries": [pr1, pr2]}), encoding="utf-8"
    )
    ui_ctx.protocol_files = lambda: files
    listed_p = files.entries()
    listed_pr = files.program_entries()
    return SyntheticBundle(
        root=root,
        files=files,
        proto_entries=listed_p,
        program_entries=listed_pr,
        proto_ids={"proto_alpha": "2024-01-15", "proto_beta": "2025-06-30"},
        prog_ids={"prog_one": "prog_one", "prog_two": "prog_two"},
    )


def _make_programs(qtbot: QtBot, ctx: UiContext) -> ProgramsArea:
    widget = ProgramsArea(ctx, codec=ExperimentCodec(lazy.load), files=ctx.experiment_files)
    qtbot.addWidget(widget)
    widget.show()
    return widget


def _click_widget(widget: Any) -> None:
    QTest.mouseClick(widget, Qt.MouseButton.LeftButton)


def _drive_modal_dialog(
    monkeypatch: pytest.MonkeyPatch, driver: Callable[[ProgramLibraryDialog], None]
) -> None:
    real_exec = ProgramLibraryDialog.exec

    def exec_with_driver(dialog: ProgramLibraryDialog) -> int:
        timer = QTimer(dialog)
        timer.setInterval(10)

        def tick() -> None:
            if not dialog.isVisible():
                return
            open_rect = dialog.open_copy_button.geometry()
            other_rect = dialog.create_copies_button.geometry()
            if not open_rect.intersects(other_rect):
                driver(dialog)

        timer.timeout.connect(tick)
        dialog.finished.connect(lambda _code: timer.stop())
        timer.start()
        try:
            return real_exec(dialog)
        finally:
            timer.stop()

    monkeypatch.setattr(ProgramLibraryDialog, "exec", exec_with_driver)


def _assert_no_error_issues(issues: list[Any]) -> None:
    errors = [i for i in issues if i.level == Level.ERROR]
    assert errors == [], [i.code for i in errors]


def _ref_of(area: ProtocolArea) -> LibraryEntry | None:
    return area.reference_entry


def _dirty_of(area: ProtocolArea) -> bool:
    return area.dirty


def _action_of(dlg: ProgramLibraryDialog) -> str | None:
    return dlg.selected_action


def test_reference_button_read_only_locks(
    qtbot: QtBot,
    ui_ctx: UiContext,
    bundle: SyntheticBundle,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    area = ProtocolArea(ui_ctx)
    qtbot.addWidget(area)
    area.show()
    area.resize(960, 600)
    first = bundle.proto_entries[0]
    label = f"{first.key} ({first.version})"
    monkeypatch.setattr(lb, "request_value", lambda *a, **k: label)
    before_tree = area.draft.tree()
    snapshot = bundle.snapshot()

    _click_widget(area.buttons["library"])
    assert _ref_of(area) == first
    assert area.reference_banner.isVisible()
    text = area.reference_banner.text()
    assert first.key in text and first.version in text and first.digest[:12] in text
    assert area.reference_banner.toolTip() == first.digest
    assert area.create_copy_button.isVisible() and area.create_copy_button.isEnabled()
    assert not area.buttons["save"].isEnabled()
    assert _dirty_of(area) is False
    assert area.filename is None

    original = area.draft.tree()
    _click_widget(area.add_command)
    _click_widget(area.buttons["add_group"])
    area.change(Row(), "protocol.name", "Mutated")
    line = area.details.inputs["name"]
    assert line.isReadOnly()
    line.setFocus()
    QTest.keyClicks(line, "Typed change")
    area._block_add("const")
    area.file_action("file_save_as")
    assert area.draft.tree() == original
    assert area.draft.tree() != before_tree
    assert _dirty_of(area) is False
    assert area.save_now() is False
    assert area.save_dialog() is False
    assert area.save.isEnabled() is False
    assert snapshot == bundle.snapshot()

    def forbid_ask(*a: Any, **k: Any) -> int:
        raise AssertionError("unsaved prompt must not appear for clean reference")

    monkeypatch.setattr(messages, "ask", forbid_ask)
    area.new()
    assert _ref_of(area) is None
    assert area.reference_banner.isHidden()
    assert not area.create_copy_button.isVisible()
    assert area.create_copy_button.text() == ui_ctx.t("library.create_copy")


def test_reference_real_input_dialog_and_clone_save(
    qtbot: QtBot,
    ui_ctx: UiContext,
    bundle: SyntheticBundle,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    area = ProtocolArea(ui_ctx)
    qtbot.addWidget(area)
    area.show()
    first = bundle.proto_entries[1]
    label = f"{first.key} ({first.version})"
    monkeypatch.setattr(QInputDialog, "exec", lambda self: 1)
    monkeypatch.setattr(QInputDialog, "textValue", lambda self: label)
    snapshot = bundle.snapshot()

    _click_widget(area.buttons["library"])
    assert _ref_of(area) == first
    assert first.version in area.reference_banner.text()

    chosen_user = tmp_path / "user_copies"
    chosen_user.mkdir()
    dest = chosen_user / "my_copy.json"
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *a: (str(dest), ""))
    monkeypatch.setattr(messages, "ask", lambda *a, **k: 0)

    _click_widget(area.create_copy_button)
    assert _ref_of(area) is None
    assert area.reference_banner.isHidden()
    assert not area.create_copy_button.isEnabled()
    tree = area.draft.record(Row())
    origin = first
    assert tree["x-library"] == {
        "id": origin.key,
        "version": origin.version,
        "digest": origin.digest,
    }
    cloned_id = tree["protocol"]["id"]
    assert cloned_id != origin.key and len(cloned_id) == 32

    line = area.details.inputs["name"]
    line.setFocus()
    line.selectAll()
    QTest.keyClicks(line, "Edited user protocol")
    area.commit_pending()
    assert area.draft.record(Row())["protocol"]["name"] == "Edited user protocol"
    assert _dirty_of(area) is True

    qtbot.waitUntil(lambda: area.save.isEnabled())
    _click_widget(area.save)
    assert dest.is_file()
    loaded = bundle.files.read(dest)
    assert loaded.draft.record(Row())["protocol"]["id"] == cloned_id
    assert loaded.draft.record(Row())["x-library"]["version"] == origin.version
    assert _dirty_of(area) is False
    assert snapshot == bundle.snapshot()
    with pytest.raises(FormatError):
        bundle.files.save(area.draft, bundle.root / "evil.json", None)
    assert not (bundle.root / "evil.json").exists()


def test_reference_switch_language_cancel_navigation_and_errors(
    qtbot: QtBot,
    ui_ctx: UiContext,
    bundle: SyntheticBundle,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    area = ProtocolArea(ui_ctx)
    qtbot.addWidget(area)
    area.show()
    first, second = bundle.proto_entries
    monkeypatch.setattr(lb, "request_value", lambda *a, **k: f"{first.key} ({first.version})")
    assert area.open_reference_library() is True
    en_button = area.create_copy_button.text()

    ui_ctx.translator.set_language("ru")
    area.retranslate()
    assert area.create_copy_button.text() == ui_ctx.t("library.create_copy")
    assert area.create_copy_button.text() != en_button
    assert area.reference_banner.text() == lb.reference_banner_text(ui_ctx, first)
    assert area.save_now() is False
    ui_ctx.translator.set_language("en")
    area.retranslate()
    assert area.create_copy_button.text() == en_button

    monkeypatch.setattr(lb, "request_value", lambda *a, **k: "")
    assert area.open_reference_library() is False
    assert _ref_of(area) == first

    second_label = f"{second.key} ({second.version})"
    monkeypatch.setattr(lb, "request_value", lambda *a, **k: second_label)
    assert area.open_reference_library() is True
    assert _ref_of(area) == second
    assert second.version in area.reference_banner.text()

    saved_user = tmp_path / "plain_user.json"
    normal = Draft.new("Plain", "0.1.0.0")
    bundle.files.save(normal, saved_user, None)
    assert area.open_path(saved_user) is True
    assert _ref_of(area) is None
    assert area.reference_banner.isHidden()

    area.add("commands")
    assert _dirty_of(area) is True
    dirty_draft = area.draft
    monkeypatch.setattr(lb, "request_value", lambda *a, **k: f"{first.key} ({first.version})")
    monkeypatch.setattr(messages, "ask", lambda *a, **k: 1)
    assert area.open_reference_library() is False
    assert _ref_of(area) is None and area.draft is dirty_draft
    monkeypatch.setattr(messages, "ask", lambda *a, **k: 0)
    assert area.open_reference_library() is True
    assert _ref_of(area) == first

    informs: list[tuple[Any, ...]] = []
    monkeypatch.setattr(messages, "inform", lambda *a, **k: informs.append((a, k)))
    empty_files = EditorFiles(lazy.load, "0.1.0.0", tmp_path / "empty_lib")
    monkeypatch.setattr(ui_ctx, "protocol_files", lambda: empty_files)
    _click_widget(area.buttons["library"])
    assert len(informs) == 1
    assert informs[0][0][2] == ui_ctx.t("editor.no_library")

    monkeypatch.setattr(ui_ctx, "protocol_files", lambda: bundle.files)
    bad_entry = LibraryEntry("missing_proto", "1", "0" * 64, "missing.json")
    assert area.open_reference(bad_entry) is False
    assert len(informs) == 2 and informs[-1][1].get("error") is True

    area.shutdown()
    assert area.open_reference_library() is False
    assert area.open_reference(first) is False
    assert area.create_reference_copy() is False


def test_reference_chooser_no_protocols_and_dirty_cancel(
    qtbot: QtBot, ui_ctx: UiContext, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    area = ProtocolArea(ui_ctx)
    qtbot.addWidget(area)
    root = tmp_path / "empty_only"
    root.mkdir()
    (root / "manifest.json").write_text('{"entries": []}', encoding="utf-8")
    empty_files = EditorFiles(lazy.load, "0.1.0.0", root)
    monkeypatch.setattr(ui_ctx, "protocol_files", lambda: empty_files)
    seen: list[str] = []
    monkeypatch.setattr(messages, "inform", lambda parent, title, text, *a, **k: seen.append(text))
    area.show()
    _click_widget(area.buttons["library"])
    assert seen == [ui_ctx.t("editor.no_library")]


def test_programs_button_no_programs_and_dialog_cancel(
    qtbot: QtBot, ui_ctx: UiContext, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lib = tmp_path / "client_library"
    lib.mkdir()
    files = EditorFiles(lazy.load, "0.1.0.0", lib)
    monkeypatch.setattr(ui_ctx, "protocol_files", lambda: files)
    prog = _make_programs(qtbot, ui_ctx)
    infos: list[tuple[Any, dict[str, Any]]] = []
    monkeypatch.setattr(messages, "inform", lambda *a, **k: infos.append((a, k)))
    _click_widget(prog.library_programs_button)
    assert len(infos) == 1
    assert infos[0][0][2] == ui_ctx.t("library.no_programs")
    assert not infos[0][1].get("error")


def test_programs_dialog_real_buttons_language_and_cancel(
    qtbot: QtBot, ui_ctx: UiContext, bundle: SyntheticBundle, monkeypatch: pytest.MonkeyPatch
) -> None:
    prog = _make_programs(qtbot, ui_ctx)
    seen_states: list[str] = []

    def drive(dialog: ProgramLibraryDialog) -> None:
        assert dialog.windowTitle() == ui_ctx.t("library.programs_title")
        assert dialog.entry_combo.count() == 2
        assert "Starter prog_one" in dialog.preview_label.text()
        assert bundle.program_entries[0].digest[:12] in dialog.entry_combo.currentText()
        dialog.entry_combo.setCurrentIndex(1)
        assert dialog.selected_entry() == bundle.program_entries[1]
        assert "Starter prog_two" in dialog.preview_label.text()
        ui_ctx.translator.set_language("ru")
        assert dialog.create_copies_button.text() == ui_ctx.t("library.create_my_copies")
        seen_states.append(dialog.create_copies_button.text())
        ui_ctx.translator.set_language("en")
        seen_states.append(dialog.create_copies_button.text())
        _click_widget(dialog.cancel_button)

    _drive_modal_dialog(monkeypatch, drive)
    result = prog.open_library_programs()
    assert result is False
    assert len(seen_states) == 2 and seen_states[0] != seen_states[1]
    assert seen_states[1] == ui_ctx.t("library.create_my_copies")

    entries = bundle.program_entries
    dlg = ProgramLibraryDialog(ui_ctx, entries, {entries[0].key: None, entries[1].key: None}, None)
    assert dlg.preview_label.text() == ui_ctx.t("library.program_preview_unavailable")
    dlg.accept()
    assert _action_of(dlg) == "open"
    dlg.reject()
    assert _action_of(dlg) is None
    dlg.done(0)
    dlg.done(0)
    dlg.deleteLater()


def test_programs_flow_a_open_copy_runnable_and_library_untouched(
    qtbot: QtBot, ui_ctx: UiContext, bundle: SyntheticBundle, monkeypatch: pytest.MonkeyPatch
) -> None:
    prog = _make_programs(qtbot, ui_ctx)
    snapshot = bundle.snapshot()
    ctx_entry = bundle.program_entries[0]

    def drive(dialog: ProgramLibraryDialog) -> None:
        dialog.entry_combo.setCurrentIndex(0)
        assert dialog.open_copy_button.isEnabled()
        _click_widget(dialog.open_copy_button)

    _drive_modal_dialog(monkeypatch, drive)
    assert prog.open_library_programs() is True
    model = prog._editor.model
    assert model.id == ctx_entry.key
    path = prog._editor.path
    assert path is not None and path.is_file()
    cache_dir = Path(ui_ctx.settings_path).parent / "library_copies"
    assert path.parent != cache_dir and path.parent.parent == cache_dir
    assert path.parent.name.startswith("prog_one-")
    assert not path.is_relative_to(bundle.root)
    first_materialized_dir = path.parent

    role_proto = model.roles[0].protocol
    cached_proto_path = path.parent / role_proto.file
    assert cached_proto_path.is_file()
    cached_proto = bundle.files.read(cached_proto_path)
    proto_model = Projection().project(cached_proto.draft.tree())
    issues = preflight(model, protocols={"meter": BoundProtocol(proto_model, role_proto)})
    _assert_no_error_issues(issues)
    assert prog.save_to_path().ok is True
    assert snapshot == bundle.snapshot()

    # Second entry through chooser result also loads its own protocol in a fresh folder.
    chosen = bundle.program_entries[1]
    monkeypatch.setattr(lb, "browse_program_library", lambda *a: (chosen, "open"))
    assert prog.open_library_programs() is True
    assert prog._editor.model.id == chosen.key
    assert prog._editor.model.roles[0].protocol.id == "proto_beta"
    assert prog._editor.path is not None
    assert prog._editor.path.parent.parent == cache_dir
    assert prog._editor.path.parent != first_materialized_dir
    assert snapshot == bundle.snapshot()


def test_programs_flow_a_dirty_editor_cancel_keeps_user_program(
    qtbot: QtBot, ui_ctx: UiContext, bundle: SyntheticBundle, monkeypatch: pytest.MonkeyPatch
) -> None:
    prog = _make_programs(qtbot, ui_ctx)
    prog._editor.add_step(StepKind.LOG)
    assert prog._editor.document.modified is True
    dirty_model = prog._editor.model
    monkeypatch.setattr(messages, "ask", lambda *a, **k: 1)
    monkeypatch.setattr(
        lb, "browse_program_library", lambda *a: (bundle.program_entries[0], "open")
    )
    assert prog.open_library_programs() is False
    assert prog._editor.model is dirty_model
    assert prog._editor.document.modified is True


def test_programs_flow_b_user_copies_retargeted_and_provenance(
    qtbot: QtBot,
    ui_ctx: UiContext,
    bundle: SyntheticBundle,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    user_dir = tmp_path / "user_programs"
    user_dir.mkdir()
    target = user_dir / "chosen"
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *a: (str(target), ""))
    prog = _make_programs(qtbot, ui_ctx)
    snapshot = bundle.snapshot()

    def drive(dialog: ProgramLibraryDialog) -> None:
        dialog.entry_combo.setCurrentIndex(0)
        _click_widget(dialog.create_copies_button)

    _drive_modal_dialog(monkeypatch, drive)
    assert prog.open_library_programs() is True
    final_program = target.with_suffix(".json")
    assert final_program.is_file()
    assert not final_program.is_relative_to(bundle.root)

    model = prog._editor.model
    ref = model.roles[0].protocol
    orig_entry = bundle.proto_entries[0]
    assert ref.id != orig_entry.key
    assert ref.file and "/" not in ref.file and ".." not in ref.file
    cloned_proto_path = final_program.parent / ref.file
    assert cloned_proto_path.is_file()
    stored_proto = bundle.files.read(cloned_proto_path)
    assert stored_proto.draft.record(Row())["protocol"]["id"] == ref.id
    assert stored_proto.draft.record(Row())["x-library"] == {
        "id": orig_entry.key,
        "version": orig_entry.version,
        "digest": orig_entry.digest,
    }
    cloned_model = Projection().project(stored_proto.draft.tree())
    _assert_no_error_issues(preflight(model, protocols={"meter": BoundProtocol(cloned_model, ref)}))
    assert model.roles[0].protocol.file == cloned_proto_path.name
    assert snapshot == bundle.snapshot()

    # Save As cancel writes nothing and reports no error.
    other_dir = tmp_path / "cancel_dir"
    other_dir.mkdir()
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *a: ("", ""))
    monkeypatch.setattr(
        lb, "browse_program_library", lambda *a: (bundle.program_entries[0], "copy")
    )
    informs: list[Any] = []
    monkeypatch.setattr(messages, "inform", lambda *a, **k: informs.append(a))
    assert prog.open_library_programs() is False
    assert list(other_dir.iterdir()) == [] and informs == []

    # Overwrite confirmation decline and acceptance.
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *a: (str(final_program), ""))
    original_bytes = final_program.read_bytes()
    monkeypatch.setattr(messages, "ask", lambda *a, **k: 1)
    assert prog.open_library_programs() is False
    assert final_program.read_bytes() == original_bytes
    monkeypatch.setattr(messages, "ask", lambda *a, **k: 0)
    assert prog.open_library_programs() is True
    assert snapshot == bundle.snapshot()


def test_multi_protocol_clones_collision_and_error_paths(
    qtbot: QtBot,
    ui_ctx: UiContext,
    bundle: SyntheticBundle,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    codec = ExperimentCodec(lazy.load)
    multi_model = ExperimentDocument(
        id="prog_multi",
        name="Multi protocol program",
        app_version="0.1.0.0",
        roles=(
            Role(
                "alpha",
                ProtocolRef(id="proto_alpha", version="2024-01-15", file="proto_alpha.json"),
                response_timeout_ms=1000,
            ),
            Role(
                "beta",
                ProtocolRef(id="proto_beta", version="2025-06-30", file="proto_beta.json"),
                response_timeout_ms=1000,
            ),
        ),
        program=(LogStep(id="l1", message="ok"),),
    )
    item_dict = _program_manifest_item(bundle.root, multi_model, "prog_multi", "1.0.0")
    raw_entries = [
        json.loads(Path(bundle.root / "programs_manifest.json").read_text())["entries"][0],
        item_dict,
    ]
    (bundle.root / "programs_manifest.json").write_text(
        json.dumps({"entries": raw_entries}), encoding="utf-8"
    )
    entry = bundle.files.program_entries()[-1]

    user_dir = tmp_path / "multi_user"
    user_dir.mkdir()
    target = user_dir / "multi.json"
    prog_path, proto_paths = lb.save_program_copies(ui_ctx, codec, entry, target)
    assert prog_path.is_file() and len(proto_paths) == 2
    names = sorted(p.name for p in proto_paths)
    assert names == ["multi_protocol_1.json", "multi_protocol_2.json"]
    assert len({p.read_bytes() for p in proto_paths}) == 2

    # Candidate equal to reserved program target is skipped.
    reserved_target = user_dir / "alpha_protocol.json"
    _, reserved_protos = lb.save_program_copies(
        ui_ctx, codec, bundle.program_entries[0], reserved_target
    )
    assert len(reserved_protos) == 1
    assert reserved_protos[0].name != reserved_target.name
    assert reserved_target.name == "alpha_protocol.json" and reserved_protos[0] != reserved_target

    # Pre-existing collision file is never clobbered.
    collision_stem = target.stem
    blocker = user_dir / f"{collision_stem}_protocol_1.json"
    blocker.write_bytes(b"sentinel do not touch")
    target2 = user_dir / "second_multi.json"
    _, second_paths = lb.save_program_copies(ui_ctx, codec, entry, target2)
    assert blocker.read_bytes() == b"sentinel do not touch"
    assert all(p.read_bytes() != b"sentinel do not touch" for p in second_paths)

    # Library containment and missing protocol refusals.
    with pytest.raises(FormatError):
        lb.save_program_copies(ui_ctx, codec, entry, bundle.root / "inside.json")
    monkeypatch.setattr(ui_ctx, "settings_path", bundle.root / "settings.ini")
    with pytest.raises(FormatError):
        lb.materialize_program_copy(ui_ctx, codec, entry)
    with pytest.raises(FormatError):
        lb.materialize_program_copy(ui_ctx, None, entry)
    with pytest.raises(FormatError):
        lb.save_program_copies(ui_ctx, None, entry, user_dir / "nope.json")

    # Missing referenced bundled protocol entry -> FormatError.
    monkeypatch.setattr(bundle.files, "entries", lambda: ())
    with pytest.raises(FormatError):
        lb.save_program_copies(ui_ctx, codec, entry, user_dir / "missing.json")
    monkeypatch.delattr(bundle.files, "library")
    assert lb._library_root(bundle.files) is None

    # Atomic writer failure cleans temporary file.
    tmp_dir = tmp_path / "atomic_test"
    tmp_dir.mkdir()

    def boom(*a: Any) -> None:
        raise OSError("simulated replace failure")

    monkeypatch.setattr(os, "replace", boom)
    with pytest.raises(OSError):
        lb.atomic_write_bytes(tmp_dir / "out.json", b"{}")
    assert list(tmp_dir.iterdir()) == []


@pytest.mark.parametrize("services", ["editor_only", "no_files", "no_codec"])
@pytest.mark.parametrize("action", ["open", "copy"])
def test_program_library_declines_partial_services_without_writing(
    qtbot: QtBot,
    ui_ctx: UiContext,
    bundle: SyntheticBundle,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    services: str,
    action: str,
) -> None:
    class EditorOnlyCodec:
        def __init__(self) -> None:
            codec = ExperimentCodec(lazy.load)
            self.validate = codec.validate
            self.from_model = codec.from_model

    area = ProgramsArea(ui_ctx)
    qtbot.addWidget(area)
    if services == "editor_only":
        area.set_file_services(EditorOnlyCodec(), ui_ctx.experiment_files)
    elif services == "no_codec":
        area.set_file_services(None, ui_ctx.experiment_files)
    else:
        area.set_file_services(ExperimentCodec(lazy.load), None)
    target = tmp_path / "copies" / "program.json"
    monkeypatch.setattr(
        lb, "browse_program_library", lambda *a: (bundle.program_entries[0], action)
    )
    monkeypatch.setattr(lb, "choose_program_save_path", lambda *a: target)
    prompts: list[str] = []
    monkeypatch.setattr(messages, "inform", lambda *a, **k: prompts.append(a[2]))
    original = area.editor
    snapshot = bundle.snapshot()

    assert not area.open_library_programs()
    assert prompts == [ui_ctx.t("programs.file.no_services")]
    assert area.editor is original
    assert not target.parent.exists()
    assert bundle.snapshot() == snapshot


def test_programs_open_error_paths_inform_cleanly(
    qtbot: QtBot,
    ui_ctx: UiContext,
    bundle: SyntheticBundle,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    prog = _make_programs(qtbot, ui_ctx)
    monkeypatch.setattr(
        lb, "browse_program_library", lambda *a: (bundle.program_entries[0], "open")
    )
    informs: list[tuple[Any, ...]] = []
    monkeypatch.setattr(messages, "inform", lambda *a, **k: informs.append((a, k)))
    monkeypatch.setattr(ui_ctx, "experiment_codec_factory", None)
    no_codec_prog = ProgramsArea(ui_ctx)
    qtbot.addWidget(no_codec_prog)
    assert no_codec_prog.open_library_programs() is False

    # Missing referenced protocol triggers localized FormatError inform.
    monkeypatch.setattr(
        lb, "browse_program_library", lambda *a: (bundle.program_entries[0], "open")
    )
    monkeypatch.setattr(bundle.files, "entries", lambda: ())
    assert prog.open_library_programs() is False
    assert len(informs) >= 2


def test_reference_error_and_rollback_branches(
    qtbot: QtBot, ui_ctx: UiContext, bundle: SyntheticBundle, monkeypatch: pytest.MonkeyPatch
) -> None:
    from protobench.domain.formats.document import Finding

    area = ProtocolArea(ui_ctx)
    qtbot.addWidget(area)
    area.show()
    monkeypatch.setattr(messages, "inform", lambda *a, **k: None)
    first, second = bundle.proto_entries

    def raise_fmt() -> Any:
        raise FormatError(Finding("formats.io"))

    def raise_os() -> Any:
        raise OSError("io")

    original_entries = bundle.files.entries
    monkeypatch.setattr(bundle.files, "entries", raise_fmt)
    assert area.open_reference_library() is False
    monkeypatch.setattr(bundle.files, "entries", raise_os)
    assert area.open_reference_library() is False
    monkeypatch.setattr(bundle.files, "entries", original_entries)

    monkeypatch.setattr(lb, "request_value", lambda *a, **k: "")
    assert area.open_reference_library() is False

    assert area.open_reference(first) is True
    command_rows = [r for r in area.model.rows if r.section == "commands"]
    if command_rows:
        area.select(command_rows[0])
        area._selected()

    monkeypatch.setattr(bundle.files, "read_entry", lambda e: raise_os())
    assert area.open_reference(second) is False
    monkeypatch.setattr(bundle.files, "read_entry", lambda e: stored_for(bundle, e))

    assert _ref_of(area) == first
    monkeypatch.setattr(
        bundle.files,
        "copy",
        lambda e: (_ for _ in ()).throw(FormatError(Finding("formats.io"))),
    )
    assert area.create_reference_copy() is False
    monkeypatch.setattr(bundle.files, "copy", lambda e: raise_os())
    assert area.create_reference_copy() is False

    monkeypatch.setattr(area, "_push", lambda *a, **k: False)
    assert area.open_reference(second) is False
    assert _ref_of(area) == first
    assert area.create_reference_copy() is False
    assert _ref_of(area) == first
    monkeypatch.setattr(lb, "request_value", lambda *a, **k: f"{second.key} ({second.version})")
    assert area.open_reference_library() is False
    assert _ref_of(area) == first


def stored_for(bundle: SyntheticBundle, entry: LibraryEntry) -> Any:
    return EditorFiles.read_entry(bundle.files, entry)


def test_library_browser_remaining_branches(
    qtbot: QtBot,
    ui_ctx: UiContext,
    bundle: SyntheticBundle,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    from dataclasses import replace as dc_replace

    from protobench.application.library_programs import ProgramLibraryItem
    from protobench.domain.formats.document import Finding

    prog = _make_programs(qtbot, ui_ctx)
    monkeypatch.setattr(
        bundle.files,
        "read_program_entry",
        lambda e: (_ for _ in ()).throw(FormatError(Finding("formats.io"))),
    )
    monkeypatch.setattr(ProgramLibraryDialog, "exec", lambda self: 0)
    assert lb.browse_program_library(ui_ctx, prog, bundle.files) is None
    monkeypatch.undo()

    entries = bundle.program_entries
    dlg = ProgramLibraryDialog(ui_ctx, entries, {}, prog)
    dlg.accept()
    dlg.accept()
    assert _action_of(dlg) == "open"
    dlg.reject()

    stored = bundle.files.read_entry(bundle.proto_entries[0])
    baseline_raw = lb._protocol_bytes(stored, bundle.files)
    assert lb._protocol_bytes(dc_replace(stored, disk=""), bundle.files) == baseline_raw
    assert lb._protocol_bytes(dc_replace(stored, disk="0" * 64), bundle.files) == baseline_raw

    empty_id_model = ExperimentDocument(
        id="p_empty",
        name="Empty id",
        roles=(Role("r", ProtocolRef(id="", file="")),),
        program=(LogStep(id="l", message="x"),),
    )
    assert lb._role_refs(empty_id_model) == {}

    monkeypatch.delattr(bundle.files, "library")
    lb._check_outside_library(bundle.files, tmp_path / "any.json")
    monkeypatch.undo()

    def bad_resolve(self: Path) -> Path:
        raise OSError("resolve failed")

    with monkeypatch.context() as m:
        m.setattr(Path, "resolve", bad_resolve)
        with pytest.raises(FormatError):
            lb._check_outside_library(bundle.files, tmp_path / "any.json")

    # Incompatible command in preflight raises FormatError before writing.
    proto_stored = bundle.files.read_entry(bundle.proto_entries[0])
    proto_model = Projection().project(proto_stored.draft.tree())
    bad_model = ExperimentDocument(
        id="p_bad_cmd",
        name="Bad command",
        roles=(
            Role(
                "meter",
                ProtocolRef(id="proto_alpha", version="2024-01-15", file="proto_alpha.json"),
                response_timeout_ms=1000,
            ),
        ),
        program=(SendStep(id="s", send=SendSpec(role="meter", command="no_such_command")),),
    )
    with pytest.raises(FormatError):
        lb._preflight_errors_free(bad_model, {"proto_alpha": proto_model})

    # Colliding materialized protocol names and program filename in user cache.
    collide_model = ExperimentDocument(
        id="prog_one",
        name="Colliding refs",
        app_version="0.1.0.0",
        roles=(
            Role(
                "r1",
                ProtocolRef(id="proto_alpha", version="2024-01-15", file="prog_one.json"),
                response_timeout_ms=1000,
            ),
            Role(
                "r2",
                ProtocolRef(id="proto_beta", version="2025-06-30", file="prog_one.json"),
                response_timeout_ms=1000,
            ),
        ),
        program=(LogStep(id="l", message="x"),),
    )
    entry0 = bundle.program_entries[0]
    monkeypatch.setattr(
        bundle.files,
        "read_program_entry",
        lambda e: ProgramLibraryItem(entry=entry0, model=collide_model, digest=e.digest),
    )
    codec = ExperimentCodec(lazy.load)
    materialized = lb.materialize_program_copy(ui_ctx, codec, entry0)
    assert materialized.program_path.name == "prog_one_program.json"
    assert sorted(p.name for p in materialized.protocol_paths) == [
        "prog_one.json",
        "proto_beta.json",
    ]


def test_programs_flow_b_dirty_discard_cancel_and_os_error(
    qtbot: QtBot,
    ui_ctx: UiContext,
    bundle: SyntheticBundle,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    prog = _make_programs(qtbot, ui_ctx)
    prog._editor.add_step(StepKind.LOG)
    dirty_model = prog._editor.model
    fresh_target = tmp_path / "never_written.json"
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *a: (str(fresh_target), ""))
    monkeypatch.setattr(
        lb, "browse_program_library", lambda *a: (bundle.program_entries[0], "copy")
    )
    monkeypatch.setattr(messages, "ask", lambda *a, **k: 1)
    assert prog.open_library_programs() is False
    assert not fresh_target.exists() and prog._editor.model is dirty_model

    prog._editor.document.mark_saved()
    monkeypatch.setattr(
        lb, "browse_program_library", lambda *a: (bundle.program_entries[0], "open")
    )
    monkeypatch.setattr(
        lb, "materialize_program_copy", lambda *a: (_ for _ in ()).throw(ValueError("bad disk"))
    )
    informed: list[tuple[Any, ...]] = []
    monkeypatch.setattr(messages, "inform", lambda *a, **k: informed.append(a))
    assert prog.open_library_programs() is False
    assert len(informed) == 1 and informed[0][2] == ui_ctx.t("library.copy_error")


def _rewrite_programs(bundle: SyntheticBundle, models: list[ExperimentDocument]) -> None:
    items = [_program_manifest_item(bundle.root, model, model.id, "1.0.0") for model in models]
    (bundle.root / "programs_manifest.json").write_text(
        json.dumps({"entries": items}), encoding="utf-8"
    )


def _program_entry_by_key(bundle: SyntheticBundle, key: str) -> Any:
    return next(e for e in bundle.files.program_entries() if e.key == key)


def _snapshot_tree(root: Path) -> dict[str, bytes]:
    if not root.exists():
        return {}
    return {
        str(p.relative_to(root)): p.read_bytes() for p in sorted(root.rglob("*")) if p.is_file()
    }


def test_flow_a_cancel_writes_nothing_and_preserves_sentinel_and_dirty_model(
    qtbot: QtBot, ui_ctx: UiContext, bundle: SyntheticBundle, monkeypatch: pytest.MonkeyPatch
) -> None:
    cache_root = Path(ui_ctx.settings_path).parent / "library_copies"
    cache_root.mkdir(parents=True)
    sentinel_path = cache_root / "prog_one.json"
    sentinel_bytes = b'{"user":"saved work in cache"}'
    sentinel_path.write_bytes(sentinel_bytes)

    prog = _make_programs(qtbot, ui_ctx)
    prog._editor.add_step(StepKind.LOG)
    assert prog._editor.document.modified is True
    dirty_model = prog._editor.model

    asks: list[Any] = []

    def reject_ask(*args: Any, **kwargs: Any) -> int:
        asks.append(args)
        return 1

    monkeypatch.setattr(messages, "ask", reject_ask)
    monkeypatch.setattr(
        lb, "browse_program_library", lambda *a: (bundle.program_entries[0], "open")
    )
    assert prog.open_library_programs() is False
    assert len(asks) == 1
    assert sentinel_path.read_bytes() == sentinel_bytes
    assert sorted(p.name for p in cache_root.iterdir()) == ["prog_one.json"]
    assert prog._editor.model is dirty_model
    assert prog._editor.document.modified is True
    assert prog._editor.path is None

    # Guard refusal (e.g. dirty protocol editor) also writes nothing before prompting.
    prog._editor.document.mark_saved()
    monkeypatch.setattr(prog, "library_run_guard", lambda: False)
    monkeypatch.setattr(messages, "ask", lambda *a, **k: 0)
    before_tree = _snapshot_tree(cache_root)
    assert prog.open_library_programs() is False
    assert _snapshot_tree(cache_root) == before_tree


def test_flow_a_fresh_directories_and_pretty_protocol_digest(
    qtbot: QtBot, ui_ctx: UiContext, bundle: SyntheticBundle, monkeypatch: pytest.MonkeyPatch
) -> None:
    pretty_entry = bundle.proto_entries[0]
    original_doc = bundle.files.codec.validate(bundle.files.read_entry(pretty_entry).draft.tree())
    pretty_text = json.dumps(
        json.loads(bundle.files.codec.encode(original_doc).decode("utf-8")),
        indent=2,
        ensure_ascii=False,
    )
    pretty_raw = (pretty_text + "\n").encode("utf-8")
    (bundle.root / f"{pretty_entry.key}.json").write_bytes(pretty_raw)
    assert bundle.files.read_entry(pretty_entry).digest == original_doc.digest

    prog = _make_programs(qtbot, ui_ctx)
    monkeypatch.setattr(
        lb, "browse_program_library", lambda *a: (bundle.program_entries[0], "open")
    )
    monkeypatch.setattr(messages, "inform", lambda *a, **k: pytest.fail(f"unexpected inform: {a}"))
    assert prog.open_library_programs() is True
    first_path = prog._editor.path
    assert first_path is not None and first_path.is_file()
    cache_root = Path(ui_ctx.settings_path).parent / "library_copies"
    assert first_path.parent.parent == cache_root

    # Simulate user edits saved into the first materialized program; reopening never clobbers.
    sentinel = b'{"user_edited_materialization": true}'
    first_path.write_bytes(sentinel)
    monkeypatch.setattr(prog, "confirm_discard_changes", lambda *a, **k: True)
    assert prog.open_library_programs() is True
    second_path = prog._editor.path
    assert second_path is not None and second_path != first_path
    assert second_path.parent.parent == cache_root
    assert first_path.read_bytes() == sentinel


@pytest.mark.parametrize(
    ("raw_name", "expected_name"),
    [
        ("chosen.ini", "chosen.json"),
        ("chosen.yaml", "chosen.json"),
        ("chosen.yml", "chosen.json"),
        ("plain_name", "plain_name.json"),
        ("upper.JSON", "upper.json"),
    ],
)
def test_flow_b_json_filter_and_suffix_normalization(
    qtbot: QtBot,
    ui_ctx: UiContext,
    bundle: SyntheticBundle,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    raw_name: str,
    expected_name: str,
) -> None:
    user_dir = tmp_path / "save_as_user"
    user_dir.mkdir()
    filters: list[str] = []
    prog = _make_programs(qtbot, ui_ctx)

    def fake_save_as(*args: Any) -> tuple[str, str]:
        filters.append(str(args[3]))
        return str(user_dir / raw_name), ""

    monkeypatch.setattr(QFileDialog, "getSaveFileName", fake_save_as)
    entry = bundle.program_entries[0]

    direct = lb.choose_program_save_path(ui_ctx, prog, entry, str(user_dir))
    assert direct is not None and direct.name == expected_name
    assert filters[-1] == ui_ctx.t("library.programs_file_filter")
    assert "*.json" in filters[-1]
    assert "*.ini" not in filters[-1] and "*.yaml" not in filters[-1] and "*.yml" not in filters[-1]

    monkeypatch.setattr(lb, "browse_program_library", lambda *a: (entry, "copy"))
    _drive_modal_dialog(monkeypatch, lambda dialog: _click_widget(dialog.create_copies_button))
    assert prog.open_library_programs() is True

    expected_path = user_dir / expected_name
    assert expected_path.is_file()
    assert prog._editor.path == expected_path
    # Path.exists() also finds case aliases on case-insensitive filesystems.
    saved_names = {path.name for path in user_dir.iterdir()}
    assert expected_name in saved_names
    if raw_name != expected_name:
        assert raw_name not in saved_names
    assert ui_ctx.experiment_files is not None
    loaded_doc = ui_ctx.experiment_files.read(expected_path)
    assert [i for i in loaded_doc.issues if i.level == Level.ERROR] == []
    assert loaded_doc.experiment.roles[0].protocol.file.endswith(".json")
    assert list(user_dir.rglob("backups")) == []


def test_save_program_copies_rejects_non_json_suffix_before_any_write(
    ui_ctx: UiContext, bundle: SyntheticBundle, tmp_path: Path
) -> None:
    codec = ExperimentCodec(lazy.load)
    target_dir = tmp_path / "suffix_target"
    target_dir.mkdir()
    sentinel = target_dir / "keep.txt"
    sentinel.write_bytes(b"untouched")
    for bad_name in ("bad.ini", "bad.yaml", "bad.yml", "no_suffix"):
        with pytest.raises(ValueError):
            lb.save_program_copies(ui_ctx, codec, bundle.program_entries[0], target_dir / bad_name)
    assert sorted(p.name for p in target_dir.iterdir()) == ["keep.txt"]
    assert sentinel.read_bytes() == b"untouched"

    upper_path, _ = lb.save_program_copies(
        ui_ctx, codec, bundle.program_entries[0], target_dir / "ok.JSON"
    )
    assert upper_path.name == "ok.json" and upper_path.is_file()


def _multi_protocol_model() -> ExperimentDocument:
    return ExperimentDocument(
        id="prog_two_proto",
        name="Two protocol starter",
        app_version="0.1.0.0",
        roles=(
            Role(
                "r_a",
                ProtocolRef(id="proto_alpha", version="2024-01-15", file="proto_alpha.json"),
                response_timeout_ms=1000,
            ),
            Role(
                "r_b",
                ProtocolRef(id="proto_beta", version="2025-06-30", file="proto_beta.json"),
                response_timeout_ms=1000,
            ),
        ),
        program=(LogStep(id="l_done", message="done"),),
    )


def _failing_writer(
    real_write: Callable[[Path, bytes], None], counter: dict[str, int]
) -> Callable[[Path, bytes], None]:
    def failing_write(path: Path, data: bytes) -> None:
        counter["n"] += 1
        if counter["n"] == 2:
            raise OSError("simulated unwritable second staged file")
        real_write(path, data)

    return failing_write


def _failing_replace(
    real_replace: Callable[[Any, Any], None], counter: dict[str, int]
) -> Callable[[Any, Any], None]:
    def failing_replace(src: Any, dst: Any) -> None:
        src_p, dst_p = Path(src), Path(dst)
        if src_p.parent != dst_p.parent and src_p.parent.name.startswith(".lib-stage-"):
            counter["n"] += 1
            if counter["n"] == 2:
                raise OSError("simulated commit failure on second move")
        real_replace(src, dst)

    return failing_replace


def test_save_program_copies_atomic_unknown_ref_and_rollback(
    ui_ctx: UiContext,
    bundle: SyntheticBundle,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    codec = ExperimentCodec(lazy.load)
    unknown_model = ExperimentDocument(
        id="prog_unknown",
        name="Unknown second role ref",
        app_version="0.1.0.0",
        roles=(
            Role(
                "r1",
                ProtocolRef(id="proto_alpha", version="2024-01-15", file="proto_alpha.json"),
                response_timeout_ms=1000,
            ),
            Role(
                "r2",
                ProtocolRef(id="proto_missing", version="2024-01-15", file="proto_missing.json"),
                response_timeout_ms=1000,
            ),
        ),
        program=(LogStep(id="l_done", message="done"),),
    )
    _rewrite_programs(bundle, [unknown_model])
    unknown_entry = _program_entry_by_key(bundle, "prog_unknown")

    out_dir = tmp_path / "unknown_target"
    out_dir.mkdir()
    with pytest.raises(FormatError):
        lb.save_program_copies(ui_ctx, codec, unknown_entry, out_dir / "u.json")
    assert list(out_dir.iterdir()) == []

    absent_dir = tmp_path / "never_created_target"
    with pytest.raises(FormatError):
        lb.save_program_copies(ui_ctx, codec, unknown_entry, absent_dir / "u.json")
    assert not absent_dir.exists()

    multi_model = _multi_protocol_model()
    _rewrite_programs(bundle, [multi_model])
    multi_entry = _program_entry_by_key(bundle, "prog_two_proto")

    keep_bytes = b'{"prior_program": true}'
    real_write = lb._write_staged_bytes
    real_replace = os.replace

    for fail_mode in ("write", "commit"):
        work = tmp_path / f"atomic_{fail_mode}"
        work.mkdir()
        (work / "keep.txt").write_bytes(b"keep me")
        program_target = work / "u.json"
        program_target.write_bytes(keep_bytes)

        with monkeypatch.context() as m:
            if fail_mode == "write":
                m.setattr(
                    lb,
                    "_write_staged_bytes",
                    _failing_writer(real_write, {"n": 0}),
                )
            else:
                m.setattr(os, "replace", _failing_replace(real_replace, {"n": 0}))

            with pytest.raises(OSError):
                lb.save_program_copies(ui_ctx, codec, multi_entry, program_target)

        assert sorted(p.name for p in work.iterdir()) == ["keep.txt", "u.json"]
        assert (work / "keep.txt").read_bytes() == b"keep me"
        assert program_target.read_bytes() == keep_bytes


def test_save_program_copies_cloned_digest_pin_and_no_backups(
    ui_ctx: UiContext,
    bundle: SyntheticBundle,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    stale_digest = hashlib.sha256(b"old bundled digest").hexdigest()
    pinned_model = ExperimentDocument(
        id="prog_pinned",
        name="Digest pinned starter",
        app_version="0.1.0.0",
        roles=(
            Role(
                "meter",
                ProtocolRef(
                    id="proto_alpha",
                    version="2024-01-15",
                    digest=stale_digest,
                    file="proto_alpha.json",
                ),
                response_timeout_ms=1000,
            ),
        ),
        program=(SendStep(id="s_read", send=SendSpec(role="meter", command="read")),),
    )
    _rewrite_programs(bundle, [pinned_model])
    entry = _program_entry_by_key(bundle, "prog_pinned")
    codec = ExperimentCodec(lazy.load)

    user_dir = tmp_path / "pinned_user"
    program_path, proto_paths = lb.save_program_copies(ui_ctx, codec, entry, user_dir / "p.json")
    assert len(proto_paths) == 1
    assert list(user_dir.rglob("backups")) == []

    stored_clone = bundle.files.read(proto_paths[0])
    assert stored_clone.report == () or all(i.level != Level.ERROR for i in stored_clone.report)
    assert ui_ctx.experiment_files is not None
    model = ui_ctx.experiment_files.read(program_path).experiment
    ref = model.roles[0].protocol
    assert ref.id != "proto_alpha"
    assert ref.digest == stored_clone.digest and ref.digest != stale_digest
    assert ref.file == proto_paths[0].name

    cloned_proto = Projection().project(stored_clone.draft.tree())
    pin = ProtocolRef(id=ref.id, version=ref.version, digest=stored_clone.digest, file=ref.file)
    issues = preflight(model, protocols={"meter": BoundProtocol(cloned_proto, pin)})
    assert [i for i in issues if i.code.startswith("experiment.compat")] == []
    _assert_no_error_issues(issues)

    captured_refs: list[Any] = []
    real_bound = BoundProtocol

    def spy_bound(proto_model: Any, ref_arg: Any = None, *a: Any, **k: Any) -> Any:
        captured_refs.append(ref_arg)
        return real_bound(proto_model, ref_arg, *a, **k)

    monkeypatch.setattr(lb, "BoundProtocol", spy_bound)
    stale_role_model = ExperimentDocument(
        id=model.id,
        name=model.name,
        app_version=model.app_version,
        roles=(
            Role(
                "meter",
                ProtocolRef(id=ref.id, version=ref.version, digest=stale_digest, file=ref.file),
                response_timeout_ms=1000,
            ),
        ),
        program=model.program,
    )
    lb._preflight_errors_free(
        stale_role_model,
        {ref.id: cloned_proto},
        {ref.id: pin},
    )
    assert captured_refs == [pin]


def test_reference_copy_undo_cannot_revert_to_reference_baseline(
    qtbot: QtBot, ui_ctx: UiContext, bundle: SyntheticBundle
) -> None:
    area = ProtocolArea(ui_ctx)
    qtbot.addWidget(area)
    first = bundle.proto_entries[0]
    assert area.open_reference(first) is True
    assert area.create_reference_copy() is True

    tree = area.draft.record(Row())
    clone_id = tree["protocol"]["id"]
    assert clone_id != first.key and "x-library" in tree
    assert area.history.stack.count() == 0
    assert not area.history.stack.canUndo()

    area.change(Row(), "protocol.name", "Edited clone name")
    assert area.history.stack.count() == 1
    assert area.draft.name == "Edited clone name"

    area.history.stack.undo()
    after_undo = area.draft.record(Row())
    assert after_undo["protocol"]["id"] == clone_id
    assert after_undo["protocol"]["id"] != first.key
    assert "x-library" in after_undo
    assert area.draft.name == tree["protocol"]["name"]
