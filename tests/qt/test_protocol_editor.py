"""Protocol UI tests use the production composition root, history and codecs."""

from pathlib import Path

import pytest
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QFileDialog
from pytestqt.qtbot import QtBot

from protobench.application.protocol_editor import Row
from protobench.application.settings import app_keys as keys
from protobench.presentation.context import UiContext
from protobench.presentation.main_window import MainWindow
from protobench.presentation.areas.protocol_editor import ProtocolArea

pytestmark = pytest.mark.qt


@pytest.fixture
def area(qtbot: QtBot, ui_ctx: UiContext) -> ProtocolArea:
    widget = ProtocolArea(ui_ctx)
    qtbot.addWidget(widget)
    widget.show()
    return widget


def test_command_actions(area: ProtocolArea, qtbot: QtBot) -> None:
    assert area.model.rowCount() == 1
    area.add_group.click()
    group = area.row.key
    area.add_command.click()
    assert area.model.rowCount() == 3
    row = area.row
    assert area.draft.record(row)["group"] == group
    assert area.model.setData(area.model.index(2, 3), "12 34")
    qtbot.waitUntil(lambda: area.checked is not None)
    assert area.checked and area.checked.frame.wire == bytes.fromhex("12 34")
    area.copy_rows()
    area.paste_rows()
    copied = area.row
    assert copied != row
    area.move_row(-1)
    assert area.model.rows[2] == copied
    area.remove.click()
    assert area.model.rowCount() == 3
    area.history.stack.undo()
    assert area.model.rowCount() == 4
    area.filter.setText("no results")
    assert area.model.rows == [Row()]
    area.filter.clear()
    area.select(row)
    assert area.model.setData(area.model.index(3, 3), "GG")
    qtbot.waitUntil(lambda: bool(area.problems.count()))
    assert not area.save.isEnabled()


def test_file_actions(
    qtbot: QtBot, ui_ctx: UiContext, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    ui_ctx.settings.set(keys.CONFIRM_EXIT, False)
    dest = tmp_path / "demo.json"
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *a: (str(dest), ""))
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *a: (str(dest), ""))
    win = MainWindow(ui_ctx)
    qtbot.addWidget(win)
    win.show()
    win.actions_["view_protocol"].trigger()
    page = win.tab_for(win.sessions.sessions[0]).protocol
    page.add_command.click()
    qtbot.waitUntil(lambda: page.save.isEnabled())
    win.actions_["file_save"].trigger()
    assert dest.exists() and not page.dirty
    win.new_session()
    win.actions_["file_open_protocol"].trigger()
    second = win.tab_for(win.sessions.sessions[1]).protocol
    assert second.model.rowCount() == 2
    assert second.history.stack.count() == 1
    win.actions_["edit_undo"].trigger()
    assert second.model.rowCount() == 1
    win.actions_["edit_redo"].trigger()
    assert second.model.rowCount() == 2
    win.shutdown()


def test_shrink_and_restore_stage(area: ProtocolArea, qtbot: QtBot) -> None:
    area.ctx.translator.set_language("ru")
    area.retranslate()
    area.resize(1100, 640)
    qtbot.waitUntil(lambda: area.width() == 1100)
    area.resize(480, 320)
    assert area.width() == 480
    assert area.blocks.stage.currentIndex() == 3
    area.blocks.stage.setCurrentIndex(2)
    second = ProtocolArea(area.ctx)
    qtbot.addWidget(second)
    assert second.blocks.stage.currentIndex() == 2


def test_noncommand_extras_are_inert(area: ProtocolArea) -> None:
    area.change(Row(), "protocol.group", {})
    area.change(Row(), "group", "ghost")
    area.change(Row(), "overrides", 1)
    area.add_group.click()
    area.change(area.row, "params", True)
    area.change(area.row, "payload", 1)
    area.change(area.row, "group", "ghost")
    area.filter.setText("ghost")
    assert area.model.rows == [Row()]
    area.add_command.click()
    assert "group" not in area.draft.record(area.row)
    for row in (0, 1):
        for col in (2, 3, 4, 5, 9):
            assert not area.model.index(row, col).data()


def test_column_state_and_drag(area: ProtocolArea, qtbot: QtBot) -> None:
    from PySide6.QtCore import Qt

    table = area.table
    table.setColumnWidth(2, 217)
    table.horizontalHeader().moveSection(2, 6)
    table.column_menu().actions()[2].trigger()
    assert table.isColumnHidden(2)
    second = ProtocolArea(area.ctx)
    qtbot.addWidget(second)
    assert second.table.isColumnHidden(2)
    second.table.toggle(2, True)
    assert second.table.columnWidth(2) == 217
    assert second.table.horizontalHeader().visualIndex(2) == 6
    assert area.model.supportedDropActions() & Qt.DropAction.MoveAction


def test_inline_error_and_jump(area: ProtocolArea, qtbot: QtBot) -> None:
    area.add_command.click()
    row = area.row
    area.change(row, "code", "xx")
    qtbot.waitUntil(lambda: bool(area.problems.count()))
    assert area.details.inputs["request"].property("invalid")
    assert area.details.error.text()
    area.select(Row())
    qtbot.waitUntil(lambda: bool(area.problems.count()))
    area.problems.setCurrentRow(0)
    area.problems.itemActivated.emit(area.problems.item(0))
    assert area.row == row
    qtbot.waitUntil(lambda: bool(area.details.error.text()))
    area.history.stack.undo()
    qtbot.waitUntil(area.save.isEnabled)
    assert not area.details.error.text()


def test_preview_stage_trace_and_variant(area: ProtocolArea, qtbot: QtBot) -> None:
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QColor

    area.add("commands")
    row = area.row
    area.change(row, "code", "12")
    area.change(row, "payload", [{"id": "n", "kind": "field", "type": "u16", "value": 513}])
    area.change(
        Row(),
        "variants",
        [
            {"id": "s", "kinds": ["serial"], "overrides": {}},
            {"id": "u", "kinds": ["udp"], "overrides": {"settings": {"byte_order": "little"}}},
        ],
    )
    area.select(row)
    preview = area.blocks
    qtbot.waitUntil(area.save.isEnabled)
    assert not preview.model.payload
    preview.variant.setCurrentIndex(preview.variant.findData("s"))
    qtbot.waitUntil(lambda: preview.model.payload == bytes.fromhex("12 02 01"))
    preview.variant.setCurrentIndex(preview.variant.findData("u"))
    qtbot.waitUntil(lambda: preview.model.payload == bytes.fromhex("12 01 02"))
    first = preview.model.index(0, 0)
    assert first.data() == "12"
    assert isinstance(first.data(Qt.ItemDataRole.ForegroundRole), QColor)
    assert "Encoding" in first.data(Qt.ItemDataRole.ToolTipRole)
    preview.direction.setCurrentIndex(1)
    assert not preview.stage.isEnabled()
    preview.direction.setCurrentIndex(0)
    preview.stage.setCurrentIndex(0)
    assert not preview.model.traced
    area.change(row, "params", [{"id": "x", "type": "u8"}])
    qtbot.waitUntil(lambda: area.checked is not None)
    assert area.checked and area.checked.frame.issues
    assert area.save.isEnabled()


def test_dialogs_edit_and_reject(
    area: ProtocolArea, qtbot: QtBot, monkeypatch: pytest.MonkeyPatch
) -> None:
    from PySide6.QtWidgets import QPushButton
    from protobench.presentation.protocol.properties import Framing, Structured, Template

    def frame(dialog: Framing) -> int:
        dialog.prefix.setText("02")
        dialog.length.setCurrentText("1")
        dialog.algorithm.setCurrentText("XOR")
        dialog.suffix.setText("03")
        return 1

    def structured(dialog: Structured) -> int:
        dialog.text.setPlainText("{")
        dialog.accept()
        assert dialog.error.text()
        dialog.text.setPlainText('{"x":7}')
        dialog.accept()
        return dialog.result()

    def template(dialog: Template) -> int:
        dialog.input.setPlainText("{broken}")
        dialog.accept()
        assert dialog.error.text()
        dialog.input.setPlainText("{x:u8}")
        dialog.accept()
        return dialog.result()

    def click(key: str) -> None:
        button = area.details.fields[key]
        assert isinstance(button, QPushButton)
        button.click()

    monkeypatch.setattr(Framing, "exec", frame)
    monkeypatch.setattr(Structured, "exec", structured)
    monkeypatch.setattr(Template, "exec", template)
    click("framing")
    blocks = area.draft.record(Row())["defaults"]["layout"]["blocks"]
    assert Framing(area, area.ctx, blocks).ok.isEnabled()
    assert not Framing(
        area, area.ctx, [*blocks, {"id": "unused", "kind": "const", "bytes": "55"}]
    ).ok.isEnabled()
    area.add_command.click()
    row = area.row
    click("template")
    click("example")
    qtbot.waitUntil(lambda: area.save.isEnabled())
    assert area.blocks.model.payload == bytes.fromhex("02 00 01 07 06 03")
    area.history.stack.undo()
    assert "example" not in area.draft.record(row)
    area.history.stack.undo()
    assert "params" not in area.draft.record(row)
    dialog = Structured(area, area.ctx, "layout", blocks)
    dialog.text.clear()
    dialog.accept()
    assert dialog.value == []


def test_import_export_and_restore(
    area: ProtocolArea, qtbot: QtBot, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from protobench.presentation import messages

    alerts: list[str] = []

    def inform(*args: object, **kwargs: object) -> None:
        alerts.append(str(args[2]))

    monkeypatch.setattr(messages, "inform", inform)
    path = tmp_path / "demo.json"
    target = tmp_path / "other"
    monkeypatch.setattr(
        QFileDialog, "getSaveFileName", lambda *args: (str(target), area.ctx.t("editor.filter_ini"))
    )
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *args: (str(path), ""))
    monkeypatch.setattr(messages, "ask", lambda *args, **kwargs: 0)
    area.change(Row(), "x-note", True)
    area.ctx.protocol_files().save(area.draft, path, None)
    area.file_action("file_import_protocol")
    assert alerts and bool(area.dirty) and not area.workspace.saved[area.draft.identity].path
    qtbot.waitUntil(area.save.isEnabled)
    area.file_action("file_export_protocol")
    assert target.with_suffix(".ini").exists() and bool(area.dirty)
    area.file_action("file_open_protocol")
    assert not bool(area.dirty) and area.filename == path
    area.change(Row(), "protocol.name", "Latest")
    qtbot.waitUntil(area.save.isEnabled)
    area.file_action("file_save")
    assert len(list((tmp_path / "backups").glob("demo.json.*.bak"))) == 2
    assert not bool(area.dirty)
    area.history.stack.undo()
    qtbot.waitUntil(area.save.isEnabled)
    assert bool(area.dirty)
    area.history.stack.redo()
    assert not bool(area.dirty)
    reopened = ProtocolArea(area.ctx)
    qtbot.addWidget(reopened)
    reopened.restore(path)
    qtbot.waitUntil(lambda: reopened.draft.name == "Latest")
    path.write_text("{}")
    qtbot.waitUntil(area.save.isEnabled)
    area.file_action("file_save")
    assert path.read_text() == "{}" and alerts[-1].endswith(area.ctx.t("formats.conflict"))
    area.file_action("file_open_protocol")
    assert area.draft.name == "Latest"
    failed = ProtocolArea(area.ctx)
    qtbot.addWidget(failed)
    failed.restore(path)
    qtbot.waitUntil(lambda: failed.checked is not None and failed.problems.count() > 0)
    assert failed.problems.count()


def test_clipboard_private_source(
    area: ProtocolArea, qtbot: QtBot, monkeypatch: pytest.MonkeyPatch
) -> None:
    from protobench.presentation import messages

    area.change(Row(), "x-library", {"id": "demo"})
    area.add("commands")
    area.copy_rows()
    other = ProtocolArea(area.ctx)
    qtbot.addWidget(other)
    monkeypatch.setattr(messages, "ask", lambda *args, **kwargs: 1)
    other.paste_rows()
    assert not other.draft.items("commands")


def test_real_cell_edit_and_inheritance(area: ProtocolArea, qtbot: QtBot) -> None:
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QLineEdit

    area.add("groups")
    area.change(area.row, "overrides.settings.timing.retries", 2)
    group = area.row
    area.add("commands")
    row = area.row
    table = area.table
    table.edit(area.model.index(2, 1))
    line = table.findChild(QLineEdit)
    assert line
    line.selectAll()
    QTest.keyClicks(line, "Identify")
    QTest.keyClick(line, Qt.Key.Key_Return)
    qtbot.waitUntil(lambda: area.draft.record(row)["name"] == "Identify")
    details = area.details
    assert details.inputs["retries"].placeholderText().startswith("2")
    line = details.inputs["retries"]
    line.setFocus()
    QTest.keyClicks(line, "3")
    QTest.keyClick(line, Qt.Key.Key_Return)
    assert area.draft.record(row)["overrides"]["settings"]["timing"]["retries"] == 3
    assert details.overrides.count() == 1
    details.overrides.setCurrentRow(0)
    details.overrides.itemActivated.emit(details.overrides.item(0))
    assert "overrides" not in area.draft.record(row)
    details.group.setCurrentIndex(0)
    details.group.activated.emit(0)
    assert "group" not in area.draft.record(row)
    area.history.stack.undo()
    assert area.draft.record(row)["group"] == group.key


def test_bundled_copy_and_confirms(
    area: ProtocolArea, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, qtbot: QtBot
) -> None:
    import json
    from PySide6.QtWidgets import QInputDialog
    from protobench import lazy
    from protobench.infrastructure.protocol_editor import EditorFiles
    from protobench.presentation import messages

    root = tmp_path / "library"
    service = EditorFiles(lazy.load, area.ctx.version, root)
    area.ctx.protocol_files = lambda: service
    monkeypatch.setattr(messages, "inform", lambda *args, **kwargs: None)
    monkeypatch.setattr(messages, "ask", lambda *args, **kwargs: 1)
    area.file_action("library")
    assert not bool(area.dirty)
    root.mkdir()
    doc = service.codec.validate(area.draft.tree())
    target = root / "fixture.json"
    data = service.codec.encode(doc)
    target.write_bytes(data)
    entry = {
        "kind": "protocol",
        "id": doc.root.tree()["protocol"]["id"],
        "version": "",
        "digest": doc.digest,
        "path": "fixture.json",
    }
    (root / "manifest.json").write_text(json.dumps({"entries": [entry]}))
    monkeypatch.setattr(QInputDialog, "exec", lambda self: 0)
    area.file_action("library")
    assert not bool(area.dirty)
    monkeypatch.setattr(QInputDialog, "exec", lambda self: 1)
    area.file_action("library")
    assert bool(area.dirty) and "x-library" in area.draft.tree()
    qtbot.waitUntil(area.save.isEnabled)
    dest = tmp_path / "private.yaml"
    assert not area.workspace.write(area.draft, dest, True)
    assert not dest.exists()
    monkeypatch.setattr(messages, "ask", lambda *args, **kwargs: 0)
    assert area.workspace.write(area.draft, dest, False)
    assert area.workspace.write(area.draft, dest, True)
    area.new()
    monkeypatch.setattr(messages, "ask", lambda *args, **kwargs: 1)
    assert not area.workspace.write(area.draft, dest, True)
    assert "x-library" in service.read(dest).draft.tree()
    monkeypatch.setattr(messages, "ask", lambda *args, **kwargs: 0)
    assert area.workspace.write(area.draft, dest, True)
    assert target.read_bytes() == data


def test_create_profile_from_hint(area: ProtocolArea, monkeypatch: pytest.MonkeyPatch) -> None:
    from PySide6.QtWidgets import QInputDialog, QPushButton
    from protobench.presentation import messages
    from protobench.domain.devices import ChannelKind

    area.change(
        Row(), "channels", [{"id": "example", "kind": "serial", "settings": {"port": "COM7"}}]
    )

    def accept(dialog: QInputDialog) -> int:
        if not dialog.comboBoxItems():
            dialog.setTextValue("Fixture")
        return 1

    monkeypatch.setattr(QInputDialog, "exec", accept)
    monkeypatch.setattr(messages, "inform", lambda *args, **kwargs: None)
    button = area.details.fields["profile"]
    assert isinstance(button, QPushButton)
    button.click()
    entries, errors = area.ctx.connection_files.list_profiles()
    assert not errors and len(entries) == 1
    assert entries[0].profile.channel.kind == ChannelKind.SERIAL
    assert entries[0].profile.protocol is None
    area.history.stack.undo()
    assert not area.ctx.connection_files.list_profiles()[0]
    monkeypatch.setattr(QInputDialog, "exec", lambda self: 0)
    area.file_action("profile")
    assert not area.ctx.connection_files.list_profiles()[0]


def test_keyboard_drop_and_settings(area: ProtocolArea, qtbot: QtBot) -> None:
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QKeySequence

    area.add_command.click()
    first = area.row
    area.table.setFocus()
    QTest.keySequence(area.table, QKeySequence(QKeySequence.StandardKey.Copy))
    QTest.keySequence(area.table, QKeySequence(QKeySequence.StandardKey.Paste))
    assert len(area.draft.items("commands")) == 2
    area.table.moved.emit(2, 1)
    assert area.model.rows[2] == first
    area.history.stack.undo()
    assert area.model.rows[1] == first
    QTest.keyClick(area.table, Qt.Key.Key_Up)
    area.splitter.setSizes([260, 340])
    area.splitter.splitterMoved.emit(260, 1)
    assert 15 <= area.ctx.settings.get(keys.PROTOCOL_SPLIT) <= 85
    for setting in (("bad",), ("2:201",), ("0:20",) * 11):
        area.ctx.settings.set(keys.PROTOCOL_COLUMNS, setting)
        other = ProtocolArea(area.ctx)
        qtbot.addWidget(other)
        assert not other.table.isColumnHidden(1)


def test_issue_paging_and_live_translation(area: ProtocolArea, qtbot: QtBot) -> None:
    area.change(Row(), "x-notes", {f"x{k}": k for k in range(201)})
    area.change(
        Row(),
        "defaults.layout",
        area.draft.record(Row())["defaults"]["layout"] | {f"x{k}": k for k in range(201)},
    )
    qtbot.waitUntil(area.save.isEnabled)
    assert area.problems.count() == 200
    area.more.click()
    assert area.problems.count() == 2
    area.ctx.translator.set_language("ru")
    area.retranslate()
    assert area.add_command.text() == area.ctx.t("protocol.add_command")
    assert not area.ctx.translator.missing


def test_pending_field_participates_in_save(
    area: ProtocolArea, qtbot: QtBot, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    target = tmp_path / "demo.json"
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *args: (str(target), ""))
    area.add_command.click()
    qtbot.waitUntil(area.save.isEnabled)
    line = area.details.inputs["name"]
    line.setFocus()
    line.selectAll()
    QTest.keyClicks(line, "Just typed")
    area.file_action("file_save")
    assert area.ctx.protocol_files().read(target).draft.record(area.row)["name"] == "Just typed"


@pytest.mark.parametrize("seed", [534, 1087, 11137])
def test_editor_unexpected_actions(
    area: ProtocolArea, seed: int, tmp_path: Path, qtbot: QtBot, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Check isolation and selection invariants after each reproducible interaction."""
    from random import Random
    from protobench.presentation import messages

    monkeypatch.chdir(tmp_path)
    source = tmp_path / "source.json"
    monkeypatch.setattr(messages, "inform", lambda *args, **kwargs: None)
    monkeypatch.setattr(messages, "ask", lambda *args, **kwargs: 1)
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *args: (str(source), ""))
    data = b"{}"
    source.write_bytes(data)
    rng = Random(seed)
    trace: list[str] = []
    actions = (
        "add_command",
        "add_group",
        "remove",
        "copy",
        "paste",
        "up",
        "down",
        "undo",
        "redo",
        "new",
        "edit",
        "pick",
        "filter",
        "page",
        "disk",
        "open",
    )
    for _ in range(120):
        action = rng.choice(actions)
        trace.append(action)
        if action in area.buttons:
            area.buttons[action].click()
        elif action == "disk":
            data = rng.choice((b"{}", b"", b"\xff", b"{"))
            source.write_bytes(data)
        elif action == "page":
            area.props.setCurrentIndex(rng.randrange(3))
        elif action == "pick":
            area.select(rng.choice(area.model.rows))
        elif action == "filter":
            area.filter.setText(rng.choice(("", "*", "1", "0")))
        elif action == "edit":
            idx = area.table.currentIndex()
            area.model.setData(
                area.model.index(idx.row(), rng.choice((1, 3, 6, 7, 10))),
                rng.choice(("", "01", "-1", "X" * 300, "12", "../..")),
            )
        elif action == "undo":
            area.history.stack.undo()
        elif action == "redo":
            area.history.stack.redo()
        assert area.row in area.model.rows, trace
        assert len(set(area.model.rows)) == len(area.model.rows), trace
        assert source.read_bytes() == data, trace
    qtbot.waitUntil(lambda: area.checked is not None)
    assert not list((tmp_path / "backups").glob("*.bak"))


def test_session_dirty_cancel_and_path_resume(
    ui_ctx: UiContext, qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from protobench.presentation import messages

    target = tmp_path / "resume.json"
    ui_ctx.settings.set(keys.CONFIRM_EXIT, False)
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *args: (str(target), ""))
    monkeypatch.setattr(messages, "ask", lambda *args, **kwargs: 1)
    first = MainWindow(ui_ctx)
    qtbot.addWidget(first)
    first.show()
    first.actions_["view_protocol"].trigger()
    page = first.tab_for(first.sessions.sessions[0]).protocol
    page.add_command.click()
    first.close_current_session()
    assert first.tab_for(first.sessions.sessions[0]).protocol is page
    qtbot.waitUntil(page.save.isEnabled)
    first.actions_["file_save_as"].trigger()
    assert ui_ctx.settings.get(keys.PROTOCOL_PATHS[0]) == str(target)
    first.shutdown()
    second = MainWindow(ui_ctx)
    qtbot.addWidget(second)
    second.show()
    resumed = second.tab_for(second.sessions.sessions[0]).protocol
    assert resumed.filename == target
    qtbot.waitUntil(lambda: resumed.model.rowCount() == 2)
    resumed.new()
    assert not second.close()
    monkeypatch.setattr(messages, "ask", lambda *args, **kwargs: 0)
    assert second.close()


@pytest.mark.parametrize(
    ("column", "value"),
    [(10, "x" * 40000), (10, ""), (3, None), (3, "AB " * 14000 + "AB")],
    ids=["long", "empty", "absent", "hex"],
)
def test_noop_delegate(area: ProtocolArea, qtbot: QtBot, column: int, value: str | None) -> None:
    from PySide6.QtWidgets import QLineEdit
    from PySide6.QtCore import Qt

    if value is None:
        area.change(Row(), "defaults.layout.blocks", [{"kind": "payload", "id": "data"}])
    area.add("commands")
    area.change(area.row, "code" if column == 3 else "description", value)
    qtbot.waitUntil(area.save.isEnabled)
    before, count = area.draft.tree(), area.history.stack.count()
    for enter in (True, False):
        area.table.setFocus()
        idx = area.model.index(1, column)
        area.table.setCurrentIndex(idx)
        area.table.edit(idx)
        line = area.table.focusWidget()
        assert isinstance(line, QLineEdit)
        assert len(line.text()) == len(value or "")
        if enter:
            QTest.keyClick(line, Qt.Key.Key_Return)
        else:
            area.filter.setFocus()
        qtbot.waitUntil(lambda: not isinstance(area.table.focusWidget(), QLineEdit))
        assert area.draft.tree() == before
        assert area.history.stack.count() == count


@pytest.mark.parametrize("space", ["\u00a0", "\u2028", "\u2029", "\ufdd0", "\ufdd1"])
def test_structured_exact_text(area: ProtocolArea, space: str) -> None:
    from protobench.presentation.protocol.properties import Structured, Template

    area.add("commands")
    area.change(area.row, "code", "")
    row = area.row
    area.change(Row(), "protocol.encoding", "utf-8")
    value = [{"id": "k", "kind": "const", "bytes": "12", "x-meta": {"x-name": "a" + space + "b"}}]
    dialog = Structured(area, area.ctx, "payload", value)
    dialog.text.setPlainText(dialog.text.toPlainText().replace("12", "34"))
    dialog.accept()
    assert dialog.result() == 1
    assert dialog.value == [value[0] | {"bytes": "34"}]
    if space == "\u00a0":
        dialog.text.setPlainText(
            '[{"id":"k","kind":"const","bytes":"12","x-meta":{"x-name":"a\u00a0b"}}]'
        )
        dialog.accept()
        assert dialog.value == value
        template = Template(area, area.ctx, area.draft, row)
        template.kind.setCurrentIndex(1)
        template.input.setPlainText("a\u00a0b")
        template.accept()
        assert (
            area.ctx.protocol_files().check(template.draft, row.key, None).frame.wire
            == b"a\xc2\xa0b"
        )


def test_custom_layout_bytes_extra(area: ProtocolArea, monkeypatch: pytest.MonkeyPatch) -> None:
    from protobench.presentation.protocol.properties import Framing
    from PySide6.QtWidgets import QPushButton

    layout = [
        {"kind": "field", "type": "u8", "value": 3, "id": "prefix", "bytes": 42},
        *area.draft.tree()["defaults"]["layout"]["blocks"],
    ]
    area.change(Row(), "defaults.layout.blocks", layout)
    seen: list[bool] = []

    def inspect(dialog: Framing) -> int:
        seen.append(not dialog.ok.isEnabled())
        return 0

    monkeypatch.setattr(Framing, "exec", inspect)
    button = area.details.fields["framing"]
    assert isinstance(button, QPushButton)
    button.click()
    assert seen == [True] and area.draft.tree()["defaults"]["layout"]["blocks"] == layout


def test_baselines_bounded(
    area: ProtocolArea, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import gc

    path = tmp_path / "open.json"
    area.ctx.protocol_files().save(area.draft, path, None)
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *a: (str(path), ""))
    for _ in range(12):
        area.file_action("file_open_protocol")
        assert area.filename == path
        area.history.stack.undo()
    gc.collect()
    assert area.history.stack.count() == 1 and len(area.workspace.saved) == 2
    area.history.stack.redo()
    assert area.filename == path and not area.dirty


def test_export_undo_and_stamp(
    area: ProtocolArea, tmp_path: Path, qtbot: QtBot, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "same.json"
    files = area.ctx.protocol_files()
    area.change(Row(), "app.version", "5.4.3.2")
    area.change(Row(), "protocol.name", "First")
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *a: (str(path), ""))
    qtbot.waitUntil(area.save.isEnabled)
    area.file_action("file_save")
    area.change(Row(), "protocol.name", "Second")
    qtbot.waitUntil(area.save.isEnabled)
    area.file_action("file_export_protocol")
    assert files.read(path).draft.name == "Second"
    area.history.stack.undo()
    qtbot.waitUntil(area.save.isEnabled)
    assert area.draft.name == "First" and bool(area.dirty)
    area.history.stack.redo()
    qtbot.waitUntil(area.save.isEnabled)
    assert not bool(area.dirty)
    area.change(Row(), "protocol.name", "First")
    area.change(Row(), "protocol.name", "Second")
    qtbot.waitUntil(area.save.isEnabled)
    assert not area.dirty


def test_pending_bad_rule(
    area: ProtocolArea, tmp_path: Path, qtbot: QtBot, monkeypatch: pytest.MonkeyPatch
) -> None:
    from protobench.presentation import messages

    path = tmp_path / "blocked.json"
    monkeypatch.setattr(messages, "inform", lambda *a, **k: None)
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *a: (str(path), ""))
    area.add("commands")
    row = area.row
    area.change(row, "code", "00 01")
    area.change(Row(), "defaults.rules", [{"id": "x", "op": "set", "index": 1, "value": "11"}])
    area.select(row)
    qtbot.waitUntil(area.save.isEnabled)
    line = area.details.inputs["request"]
    line.setFocus()
    line.selectAll()
    QTest.keyClicks(line, "00")
    area.file_action("file_export_protocol")
    assert not path.exists()
    area.select(Row())
    qtbot.waitUntil(lambda: area.checked is not None)
    assert area.model.marks[row] == "!" and not area.save.isEnabled()


def test_real_drop(area: ProtocolArea) -> None:
    from PySide6.QtCore import Qt, QMimeData
    from PySide6.QtGui import QDropEvent
    from PySide6.QtWidgets import QWidget

    table = area.table

    class Drop(QDropEvent):
        def source(self) -> QWidget:
            return table

    area.add("commands")
    first = area.row
    area.add("commands")
    second = area.row
    area.add("commands")
    third = area.row
    area.select(first)
    point = table.visualRect(area.model.index(2, 1)).bottomLeft()
    mime = QMimeData()
    event = Drop(
        point,
        Qt.DropAction.MoveAction,
        mime,
        Qt.MouseButton.LeftButton,
        Qt.KeyboardModifier.NoModifier,
    )
    table.dropEvent(event)
    assert area.model.rows == [Row(), second, first, third]
    area.history.stack.undo()
    assert area.model.rows == [Row(), first, second, third]


@pytest.mark.parametrize("key", ["file_open_protocol", "file_import_protocol", "library", "new"])
def test_replacement_cancel_then_discard(
    key: str, area: ProtocolArea, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from protobench.presentation import messages

    path = tmp_path / "replace.json"
    files = area.ctx.protocol_files()
    stored = files.save(area.draft, path, None)
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *a: (str(path), ""))
    monkeypatch.setattr(area.workspace, "library", lambda: stored.draft)
    area.add("commands")
    area.change(area.row, "name", "Lost")
    draft = area.draft
    action = area.new if key == "new" else lambda: area.file_action(key)
    monkeypatch.setattr(messages, "ask", lambda *a, **k: 1)
    action()
    assert area.draft is draft
    monkeypatch.setattr(messages, "ask", lambda *a, **k: 0)
    action()
    assert area.draft is not draft
    area.history.stack.undo()
    assert area.draft is draft and area.dirty


@pytest.mark.parametrize("general", [True, False])
def test_explicit_exit_recovery(
    general: bool, ui_ctx: UiContext, qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from protobench.presentation import messages

    ui_ctx.settings.set(keys.CONFIRM_EXIT, general)
    ui_ctx.discovery = None
    ui_ctx.channel_sessions = None
    first = MainWindow(ui_ctx)
    qtbot.addWidget(first)
    first.show()
    area = first.tab_for(first.sessions.sessions[0]).protocol
    src = tmp_path / "example.json"
    ui_ctx.protocol_files().save(area.draft, src, None)
    area.add("commands")
    row = area.row
    area.change(row, "code", "not valid")
    area.change(row, "name", "Only in draft")
    first.new_session()
    imported = first.tab_for(first.sessions.sessions[1]).protocol
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *a: (str(src), ""))
    imported.file_action("file_import_protocol")
    imported.change(Row(), "protocol.name", "Imported")

    def ask(parent: object, title: str, *args: object, **kwargs: object) -> int:
        return 3 if title == ui_ctx.t("editor.unsaved") else 0

    monkeypatch.setattr(messages, "ask", ask)
    try:
        assert first.close()
    finally:
        first.shutdown()
    profile = tmp_path / "profile.ini"
    ui_ctx.profiles.export(profile)
    assert b"Only in draft" not in profile.read_bytes()
    assert b"Only in draft" not in ui_ctx.settings_path.read_bytes()
    second = MainWindow(ui_ctx)
    qtbot.addWidget(second)
    second.show()
    try:
        a, b = (second.tab_for(s).protocol for s in second.sessions.sessions)
        qtbot.waitUntil(
            lambda: a.draft.tree() == area.draft.tree() and b.draft.name == "Imported", timeout=3000
        )
        assert a.dirty and b.dirty and not a.filename and not b.filename
        qtbot.waitUntil(lambda: a.problems.count() > 0)
        assert not a.save.isEnabled()
        monkeypatch.setattr(messages, "ask", lambda *a, **k: 0)
        assert second.close()
        assert not list(ui_ctx.settings_path.parent.glob("drafts/*.json"))
    finally:
        second.shutdown()


def test_lazy_start_yaml(tmp_path: Path, ui_ctx: UiContext) -> None:
    import os
    import sys
    import subprocess
    from support import source_pythonpath
    from protobench.application.protocol_editor import Draft

    path = tmp_path / "saved.yaml"
    ui_ctx.protocol_files().save(Draft.new("After paint", ui_ctx.version), path, None)
    script = """
from pathlib import Path
import sys
from PySide6.QtWidgets import QApplication
from PySide6.QtTest import QTest
from protobench.app import build
from protobench.application.settings import app_keys as keys
from protobench.presentation.main_window import MainWindow

app=QApplication([])
ctx=build(app,Path("settings.ini"))
ctx.discovery=ctx.channel_sessions=None
ctx.settings.set(keys.SESSION_NAMES,("Saved",))
ctx.settings.set(keys.PROTOCOL_PATHS[0],str(Path("saved.yaml").absolute()))
window=MainWindow(ctx)
area=window.tab_for(window.sessions.sessions[0]).protocol
seen=[]
window.first_painted.connect(lambda:seen.append("yaml" in sys.modules))
assert "yaml" not in sys.modules
window.show()
for _ in range(250):
    QTest.qWait(20)
    if area.draft.name=="After paint": break
assert seen==[False] and area.draft.name=="After paint"
window.shutdown()
"""
    env = os.environ.copy()
    env["PYTHONPATH"] = source_pythonpath()
    subprocess.run([sys.executable, "-c", script], env=env, cwd=tmp_path, check=True, timeout=20)


def test_variant_reset(
    area: ProtocolArea, qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from protobench.application.protocol_editor import Draft

    row = Row("commands", "read")
    draft = (
        Draft.new("A", area.ctx.version)
        .add(row, "Read")
        .change(row, "payload", [{"id": "v", "kind": "field", "type": "u16", "value": 1}])
    )
    draft = draft.change(
        Row(),
        "variants",
        [
            {"id": "A", "kinds": ["serial"], "overrides": {"settings": {"byte_order": "little"}}},
            {"id": "B", "kinds": ["udp"], "overrides": {"settings": {"byte_order": "big"}}},
        ],
    )
    combo = area.blocks.variant
    for i in range(2):
        path = tmp_path / f"v{i}.json"
        area.ctx.protocol_files().save(draft, path, None)
        monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *a, p=path: (str(p), ""))
        area.file_action("file_open_protocol")
        area.select(row)
        qtbot.waitUntil(area.save.isEnabled)
        assert combo.currentData() is None and not area.blocks.model.payload
        assert area.blocks.hint.text() != area.ctx.t("blocks.empty")
        for key, data in [("A", "00 01 00"), ("B", "00 00 01")]:
            combo.setCurrentIndex(combo.findData(key))
            qtbot.waitUntil(area.save.isEnabled)
            assert area.blocks.model.payload == bytes.fromhex(data)
            assert key in area.details.inputs["byte_order"].placeholderText()


@pytest.mark.parametrize("action", ["replace", "close"])
def test_pending_restore_is_obsolete(
    action: str, ui_ctx: UiContext, tmp_path: Path, qtbot: QtBot, monkeypatch: pytest.MonkeyPatch
) -> None:
    from threading import Event
    from protobench.application.protocol_editor import Draft
    from protobench.presentation import messages

    files = ui_ctx.protocol_files()
    path = tmp_path / "before.json"
    files.save(Draft.new("Stale", ui_ctx.version), path, None)
    ui_ctx.settings.set(keys.SESSION_NAMES, ("Saved", "Other"))
    ui_ctx.settings.set(keys.PROTOCOL_PATHS[0], str(path))
    ui_ctx.discovery = None
    ui_ctx.channel_sessions = None
    stored = files.read(path)
    started, release, done = Event(), Event(), Event()

    def read(path: Path) -> object:
        started.set()
        release.wait(3)
        done.set()
        return stored

    monkeypatch.setattr(files, "read", read)
    monkeypatch.setattr(messages, "ask", lambda *a, **k: 0)
    ui_ctx.protocol_files = lambda: files
    win = MainWindow(ui_ctx)
    qtbot.addWidget(win)
    area = win.tab_for(win.sessions.sessions[0]).protocol
    try:
        assert not started.is_set()
        win.show()
        qtbot.waitUntil(started.is_set)
        win.save_window_state()
        assert ui_ctx.settings.get(keys.PROTOCOL_PATHS[0]) == str(path)
        if action == "replace":
            area.new()
        else:
            win.close_session(0)
        release.set()
        qtbot.waitUntil(done.is_set)
        qtbot.wait(60)
        assert ui_ctx.settings.get(keys.PROTOCOL_PATHS[0]) == ""
        if action == "replace":
            assert area.draft.name != "Stale" and not area.filename
    finally:
        release.set()
        win.shutdown()


def test_save_on_replacement_and_cancel_picker(
    area: ProtocolArea, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from protobench.presentation import messages

    path = tmp_path / "previous.json"
    monkeypatch.setattr(messages, "ask", lambda *a, **k: 2)
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *a: ("", ""))
    area.add("commands")
    previous = area.draft
    area.new()
    assert area.draft is previous
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *a: (str(path), ""))
    area.new()
    assert area.draft is not previous
    assert area.ctx.protocol_files().read(path).draft.tree() == previous.tree()
    area.history.stack.undo()
    assert area.filename == path and not area.dirty


def test_quit_before_paint_keeps_associations(
    ui_ctx: UiContext, tmp_path: Path, qtbot: QtBot
) -> None:
    ui_ctx.settings.set(keys.SESSION_NAMES, ("Saved",))
    path = tmp_path / "saved.yaml"
    ui_ctx.settings.set(keys.PROTOCOL_PATHS[0], str(path))
    ui_ctx.discovery = None
    ui_ctx.channel_sessions = None
    win = MainWindow(ui_ctx)
    qtbot.addWidget(win)
    win.shutdown()
    assert ui_ctx.settings.get(keys.PROTOCOL_PATHS[0]) == str(path)


def test_recovered_path_retains_conflict_check(
    ui_ctx: UiContext, qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from protobench.presentation import messages

    ui_ctx.discovery = None
    ui_ctx.channel_sessions = None
    ui_ctx.settings.set(keys.CONFIRM_EXIT, False)
    first = MainWindow(ui_ctx)
    qtbot.addWidget(first)
    area = first.tab_for(first.sessions.sessions[0]).protocol
    path = tmp_path / "existing.json"
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *a: (str(path), ""))
    monkeypatch.setattr(messages, "ask", lambda *a, **k: 3)
    monkeypatch.setattr(messages, "inform", lambda *a, **k: None)
    area.add("commands")
    assert area.save_now()
    area.change(Row(), "protocol.name", "Pending")
    assert first.close()
    files = ui_ctx.protocol_files()
    disk = files.read(path)
    files.save(disk.draft.change(Row(), "protocol.name", "External"), path, disk.disk)
    second = MainWindow(ui_ctx)
    qtbot.addWidget(second)
    second.show()
    restored = second.tab_for(second.sessions.sessions[0]).protocol
    try:
        qtbot.waitUntil(lambda: restored.draft.name == "Pending")
        assert restored.filename == path and restored.dirty
        assert not restored.save_now()
        assert files.read(path).draft.name == "External"
        path = tmp_path / "other.json"
        qtbot.waitUntil(restored.save.isEnabled)
        restored.file_action("file_save_as")
        assert files.read(path).draft.name == "Pending"
        assert not ui_ctx.settings.get(keys.PROTOCOL_DRAFTS[0])
        assert not list(ui_ctx.settings_path.parent.glob("drafts/*.json"))
    finally:
        second.shutdown()


def test_dirty_exit_failure_stays_open(
    ui_ctx: UiContext, qtbot: QtBot, monkeypatch: pytest.MonkeyPatch
) -> None:
    from protobench.presentation import messages

    ui_ctx.discovery = None
    ui_ctx.channel_sessions = None
    ui_ctx.settings.set(keys.CONFIRM_EXIT, False)
    win = MainWindow(ui_ctx)
    qtbot.addWidget(win)
    page = win.tab_for(win.sessions.sessions[0]).protocol
    page.add("commands")
    monkeypatch.setattr(messages, "ask", lambda *a, **k: 3)
    monkeypatch.setattr(messages, "inform", lambda *a, **k: None)
    with monkeypatch.context() as stubs:
        stubs.setattr(win, "flush_settings", lambda: False)
        assert not win.close()
        assert not page.recovery
        assert not ui_ctx.settings.get(keys.PROTOCOL_DRAFTS[0])
        assert not list(ui_ctx.settings_path.parent.glob("drafts/*.json"))
    ui_ctx.settings.set(keys.RESTORE_SESSIONS, False)
    assert not win.close()
    assert page.dirty
    monkeypatch.setattr(messages, "ask", lambda *a, **k: 0)
    assert win.close()


def test_bad_rule_disables_main_actions(
    ui_ctx: UiContext, qtbot: QtBot, monkeypatch: pytest.MonkeyPatch
) -> None:
    from protobench.presentation import messages

    monkeypatch.setattr(messages, "ask", lambda *a, **k: 0)
    ui_ctx.discovery = None
    ui_ctx.channel_sessions = None
    win = MainWindow(ui_ctx)
    qtbot.addWidget(win)
    win.show()
    page = win.tab_for(win.sessions.sessions[0]).protocol
    page.add("commands")
    row = page.row
    page.change(Row(), "defaults.rules", [{"id": "bad", "op": "set", "index": 5, "value": "01"}])
    for target in (row, Row()):
        page.select(target)
        qtbot.waitUntil(lambda: page.checked is not None)
        for name in ("file_export_protocol", "file_save", "file_save_as"):
            assert not win.actions_[name].isEnabled()
            assert win.actions_[name].toolTip() == page.save.toolTip()
    win.shutdown()


def test_unselected_variant_width(area: ProtocolArea, qtbot: QtBot) -> None:
    area.resize(480, 320)
    area.change(Row(), "variants", [{"id": "demo", "kinds": ["serial"], "overrides": {}}])
    combo = area.blocks.variant
    for lang in ("ru", "en"):
        area.ctx.translator.set_language(lang)
        area.retranslate()
        qtbot.waitUntil(combo.isVisible)
        assert area.width() == 480
        assert (
            combo.width()
            >= combo.fontMetrics().horizontalAdvance(combo.currentText())
            + combo.fontMetrics().height()
        )


def test_eviction_and_cross_tab_conflict(
    area: ProtocolArea, qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import gc
    from protobench.presentation import messages

    path = tmp_path / "stale.json"
    files = area.ctx.protocol_files()
    files.save(area.draft, path, None)
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *a: (str(path), ""))
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *a: (str(path), ""))
    alerts: list[str] = []

    def report(*args: object, **kwargs: object) -> None:
        alerts.append(str(args[2]))

    monkeypatch.setattr(messages, "inform", report)
    other = ProtocolArea(area.ctx)
    qtbot.addWidget(other)
    other.file_action("file_open_protocol")
    area.history.stack.setUndoLimit(2)
    for _ in range(8):
        area.file_action("file_open_protocol")
    gc.collect()
    assert len(area.workspace.saved) == 3
    area.change(Row(), "protocol.name", "Exported")
    qtbot.waitUntil(area.save.isEnabled)
    area.file_action("file_export_protocol")
    other.change(Row(), "protocol.name", "Different")
    assert not other.save_now()
    assert alerts[-1].endswith(area.ctx.t("formats.conflict"))
    assert files.read(path).draft.name == "Exported"


def _startup(ctx: UiContext, qtbot: QtBot, *, show: bool = True) -> tuple[MainWindow, ProtocolArea]:
    ctx.discovery = None
    ctx.channel_sessions = None
    ctx.settings.set(keys.CONFIRM_EXIT, False)
    win = MainWindow(ctx)
    qtbot.addWidget(win)
    area = win.tab_for(win.sessions.sessions[0]).protocol
    if show:
        win.show()
        qtbot.waitUntil(lambda: not area.pending and area.checked is not None)
    return win, area


@pytest.fixture
def kept(ui_ctx: UiContext, qtbot: QtBot, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    from protobench.presentation import messages

    path = tmp_path / "disk.json"
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *a: (str(path), ""))
    monkeypatch.setattr(messages, "ask", lambda *a, **k: 3)
    win, area = _startup(ui_ctx, qtbot)
    area.change(Row(), "protocol.name", "On disk")
    assert area.save_now()
    area.change(Row(), "protocol.name", "Private pending")
    assert win.close()
    return path


def test_retire_only_successfully_restored_clean_draft(
    kept: Path, ui_ctx: UiContext, qtbot: QtBot, monkeypatch: pytest.MonkeyPatch
) -> None:
    from protobench.presentation import messages
    from PySide6.QtCore import Qt

    token = ui_ctx.settings.get(keys.PROTOCOL_DRAFTS[0])
    assert token
    (snapshot,) = ui_ctx.settings_path.parent.glob("drafts/*.json")
    win, area = _startup(ui_ctx, qtbot, show=False)
    assert area.pending and win.close()
    assert ui_ctx.settings.get(keys.PROTOCOL_DRAFTS[0]) == token
    raw = snapshot.read_bytes()
    snapshot.write_bytes(b"{}")
    win, area = _startup(ui_ctx, qtbot)
    assert area.problems.count() and win.close()
    assert ui_ctx.settings.get(keys.PROTOCOL_DRAFTS[0]) == token
    assert ui_ctx.settings.get(keys.PROTOCOL_PATHS[0]) == str(kept)
    snapshot.write_bytes(raw)
    win, area = _startup(ui_ctx, qtbot)
    assert area.dirty and area.draft.name == "Private pending"
    win.tab_for(win.sessions.sessions[0]).work.setCurrentWidget(area)
    line = area.details.inputs["name"]
    line.setFocus()
    line.selectAll()
    QTest.keyClicks(line, "On disk")
    QTest.keyClick(line, Qt.Key.Key_Return)
    qtbot.waitUntil(lambda: not area.dirty)
    from unittest.mock import Mock

    ask = Mock(return_value=1)
    monkeypatch.setattr(messages, "ask", ask)
    assert win.close()
    ask.assert_not_called()
    assert not ui_ctx.settings.get(keys.PROTOCOL_DRAFTS[0])
    assert not snapshot.exists()
    win, area = _startup(ui_ctx, qtbot)
    assert area.draft.name == "On disk" and area.filename == kept and not area.dirty
    assert win.close()


def _deny_cleanup(self: object, token: str) -> None:
    raise PermissionError


@pytest.mark.parametrize("action", ["new", "discard", "save", "keep", "clean", "tab"])
def test_cleanup_failure_keeps_retry(
    action: str, kept: Path, ui_ctx: UiContext, qtbot: QtBot, monkeypatch: pytest.MonkeyPatch
) -> None:
    from protobench.presentation import messages
    from protobench.infrastructure.protocol_editor import EditorFiles

    win, area = _startup(ui_ctx, qtbot)
    token = area.recovery
    assert token and area.draft.name == "Private pending"
    name = "On disk" if action == "clean" else "Latest"
    area.change(Row(), "protocol.name", name)
    qtbot.waitUntil(lambda: area.checked is not None)
    old = area.draft
    errors: list[str] = []
    monkeypatch.setattr(messages, "inform", lambda *a, **k: errors.append(a[2]))
    monkeypatch.setattr(messages, "ask", lambda *a, **k: 3 if action == "keep" else 0)
    root = ui_ctx.settings_path.parent / "drafts"
    try:
        with monkeypatch.context() as stubs:
            stubs.setattr(EditorFiles, "forget", _deny_cleanup)
            if action == "new":
                area.new()
            elif action == "save":
                assert not area.save_now()
                assert not area.dirty and ui_ctx.protocol_files().read(kept).draft.name == name
            elif action == "tab":
                win.close_current_session()
                assert win.tab_for(win.sessions.sessions[0]).protocol is area
            else:
                assert not win.close()
            assert errors == [ui_ctx.t("editor.cleanup_error")]
            assert area.draft is old and win.isVisible()
            assert len(list(root.glob("*.json"))) == (2 if action == "keep" else 1)
            if action == "keep":
                assert (
                    area.recovery != token
                    and ui_ctx.protocol_files().recover(area.recovery).draft.name == name
                )
            assert token in (area.recovery, ui_ctx.settings.get(keys.PROTOCOL_CLEANUP[0]))
        if action == "new":
            area.new()
            assert area.draft is not old
        elif action == "tab":
            win.close_current_session()
            assert win.tab_for(win.sessions.sessions[0]).protocol is not area
        elif action == "save":
            assert area.save_now()
        assert win.close()
        assert not ui_ctx.settings.get(keys.PROTOCOL_CLEANUP[0])
        assert len(list(root.glob("*.json"))) == int(action == "keep")
        if action == "keep":
            win, area = _startup(ui_ctx, qtbot)
            assert area.draft.name == name
            monkeypatch.setattr(messages, "ask", lambda *a, **k: 0)
            assert win.close()
            assert not list(root.glob("*.json"))
    finally:
        win.shutdown()


@pytest.mark.parametrize("failure", ["stage", "flush"])
def test_cleanup_after_partial_keep(
    failure: str, kept: Path, ui_ctx: UiContext, qtbot: QtBot, monkeypatch: pytest.MonkeyPatch
) -> None:
    from protobench.presentation import messages
    from protobench.infrastructure.protocol_editor import EditorFiles

    monkeypatch.setattr(messages, "inform", lambda *a, **k: None)
    win, first = _startup(ui_ctx, qtbot)
    token = first.recovery
    win.new_session()
    second = win.tab_for(win.sessions.sessions[1]).protocol
    second.add("commands")
    root = ui_ctx.settings_path.parent / "drafts"

    def refuse() -> str:
        raise OSError

    try:
        with monkeypatch.context() as stubs:
            stubs.setattr(EditorFiles, "forget", _deny_cleanup)
            if failure == "stage":
                stubs.setattr(second, "keep_draft", refuse)
            else:
                stubs.setattr(win, "flush_settings", lambda: False)
            assert not win.close()
            assert first.recovery == token and not second.recovery
            assert first.dirty and second.dirty
            assert len(list(root.glob("*.json"))) == (2 if failure == "stage" else 3)
        monkeypatch.setattr(messages, "ask", lambda *a, **k: 0)
        assert win.close()
        assert not list(root.glob("*.json"))
    finally:
        win.shutdown()


def test_parameterized_bad_rule_disables_save(ui_ctx: UiContext, qtbot: QtBot) -> None:
    win, area = _startup(ui_ctx, qtbot)
    try:
        area.add("commands")
        row = area.row
        area.change(row, "code", "00")
        area.change(row, "params", [{"id": "v", "type": "u8"}])
        area.change(row, "payload", [{"id": "n", "kind": "field", "type": "u8", "param": "v"}])
        area.change(Row(), "defaults.rules", [{"id": "x", "op": "set", "index": 9, "value": "11"}])
        qtbot.waitUntil(lambda: area.checked is not None)
        for name in ("file_export_protocol", "file_save", "file_save_as"):
            assert not win.actions_[name].isEnabled()
    finally:
        win.shutdown()


def test_cleanup_settings_cannot_delete_active_draft(
    kept: Path, ui_ctx: UiContext, qtbot: QtBot, monkeypatch: pytest.MonkeyPatch
) -> None:
    from protobench.presentation import messages

    token = ui_ctx.settings.get(keys.PROTOCOL_DRAFTS[0])
    ui_ctx.settings.set(keys.PROTOCOL_CLEANUP[0], token)
    win, area = _startup(ui_ctx, qtbot)
    try:
        monkeypatch.setattr(messages, "ask", lambda *a, **k: 1)
        assert not win.close()
        assert ui_ctx.protocol_files().recover(area.recovery).draft.name == "Private pending"
        assert not ui_ctx.settings.get(keys.PROTOCOL_CLEANUP[0])
        assert not ui_ctx.settings.check_text(keys.PROTOCOL_CLEANUP[0].name, "not-a-token")
    finally:
        win.shutdown()


def test_cleanup_after_restarting_committed_keep(
    kept: Path, ui_ctx: UiContext, qtbot: QtBot, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from protobench.presentation import messages
    from protobench.infrastructure.protocol_editor import EditorFiles

    win, area = _startup(ui_ctx, qtbot)
    original = area.recovery
    area.change(Row(), "protocol.name", "New version")
    monkeypatch.setattr(messages, "inform", lambda *a, **k: None)
    with monkeypatch.context() as stub:
        stub.setattr(EditorFiles, "forget", _deny_cleanup)
        assert not win.close()
        win.shutdown()
    assert ui_ctx.settings.get(keys.PROTOCOL_CLEANUP[0]) == original
    profile = tmp_path / "profile.ini"
    ui_ctx.profiles.export(profile)
    assert original.encode() not in profile.read_bytes()
    win, area = _startup(ui_ctx, qtbot)
    assert area.draft.name == "New version" and area.filename == kept
    monkeypatch.setattr(messages, "ask", lambda *a, **k: 0)
    assert win.close()
    assert not list(ui_ctx.settings_path.parent.glob("drafts/*.json"))


def _failed_start(
    ctx: UiContext, qtbot: QtBot, monkeypatch: pytest.MonkeyPatch
) -> tuple[MainWindow, ProtocolArea]:
    from protobench.infrastructure.protocol_editor import EditorFiles
    from protobench.presentation import messages

    monkeypatch.setattr(messages, "inform", lambda *a, **k: None)
    with monkeypatch.context() as transient:
        transient.setattr(EditorFiles, "recover", _deny_cleanup)
        win, area = _startup(ctx, qtbot)
    win.actions_["view_protocol"].trigger()
    assert area.problems.count() and not area.filename
    assert ctx.protocol_files().recover(area.recovery).draft.name == "Private pending"
    return win, area


@pytest.mark.parametrize("action", ["undo", "file_save", "file_save_as", "quit_save", "discard"])
def test_unresolved_placeholder_preserves_restart(
    action: str, kept: Path, ui_ctx: UiContext, qtbot: QtBot, monkeypatch: pytest.MonkeyPatch
) -> None:
    from protobench.presentation import messages

    token = ui_ctx.settings.get(keys.PROTOCOL_DRAFTS[0])
    (snapshot,) = ui_ctx.settings_path.parent.glob("drafts/*.json")
    source, draft = kept.read_bytes(), snapshot.read_bytes()
    target = kept.with_name("different.json")
    win, area = _failed_start(ui_ctx, qtbot, monkeypatch)
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *a: (str(target), ""))
    monkeypatch.setattr(messages, "ask", lambda *a, **k: 2 if action == "quit_save" else 0)
    try:
        area.add_command.click()
        qtbot.waitUntil(area.save.isEnabled)
        assert area.dirty
        if action == "undo":
            win.actions_["edit_undo"].trigger()
            qtbot.waitUntil(area.save.isEnabled)
            assert not area.dirty
        elif action.startswith("file_"):
            win.actions_[action].trigger()
            assert area.filename == target and not area.dirty
        assert win.close()
        assert kept.read_bytes() == source and snapshot.read_bytes() == draft
        assert ui_ctx.settings.get(keys.PROTOCOL_DRAFTS[0]) == token
        assert ui_ctx.settings.get(keys.PROTOCOL_PATHS[0]) == str(kept)
        assert not ui_ctx.settings.get(keys.PROTOCOL_CLEANUP[0])
        assert area.problems.count()
        if action not in ("undo", "discard"):
            assert len(ui_ctx.protocol_files().read(target).draft.items("commands")) == 1
        win, area = _startup(ui_ctx, qtbot)
        assert area.draft.name == "Private pending" and area.filename == kept and area.dirty
        assert area.save_now()
        assert not snapshot.exists() and win.close()
    finally:
        win.shutdown()


def test_unresolved_placeholder_refuses_overwrite_and_keep(
    kept: Path, ui_ctx: UiContext, qtbot: QtBot, monkeypatch: pytest.MonkeyPatch
) -> None:
    from protobench.presentation import messages
    from unittest.mock import Mock

    (snapshot,) = ui_ctx.settings_path.parent.glob("drafts/*.json")
    source, draft = kept.read_bytes(), snapshot.read_bytes()
    win, area = _failed_start(ui_ctx, qtbot, monkeypatch)
    token = area.recovery
    try:
        area.add_command.click()
        qtbot.waitUntil(area.save.isEnabled)
        monkeypatch.setattr(messages, "ask", lambda *a, **k: 0)
        for target in (kept, snapshot):
            monkeypatch.setattr(
                QFileDialog, "getSaveFileName", lambda *a, dest=target: (str(dest), "")
            )
            win.actions_["file_save_as"].trigger()
            win.actions_["file_export_protocol"].trigger()
            assert kept.read_bytes() == source and snapshot.read_bytes() == draft
            assert not area.filename and area.dirty
        ask = Mock(return_value=3)
        monkeypatch.setattr(messages, "ask", ask)
        assert not win.close()
        assert len(ask.call_args.args[3]) == 3
        assert area.recovery == token and area.session_path == kept
        assert list(snapshot.parent.glob("*.json")) == [snapshot] and snapshot.read_bytes() == draft
    finally:
        win.shutdown()


@pytest.mark.parametrize("action", ["new", "tab", "disable_restore"])
def test_unresolved_only_explicit_discard(
    action: str, kept: Path, ui_ctx: UiContext, qtbot: QtBot, monkeypatch: pytest.MonkeyPatch
) -> None:
    from protobench.presentation import messages
    from protobench.infrastructure.protocol_editor import EditorFiles
    from unittest.mock import Mock

    (snapshot,) = ui_ctx.settings_path.parent.glob("drafts/*.json")
    win, area = _failed_start(ui_ctx, qtbot, monkeypatch)
    token = area.recovery
    before = area.draft
    if action == "disable_restore":
        ui_ctx.settings.set(keys.RESTORE_SESSIONS, False)
    run = {"new": area.new, "tab": win.close_current_session, "disable_restore": win.close}[action]
    ask = Mock(return_value=1)
    monkeypatch.setattr(messages, "ask", ask)
    try:
        run()
        assert ask.call_count == 1 and str(kept) in ask.call_args.args[2]
        assert ask.call_args.kwargs["default"] == 1
        assert [role for _, role in ask.call_args.args[3]] == ["destructive", "reject"]
        assert ask.call_args.args[3][0][0] != ui_ctx.t("editor.discard")
        if action != "new":
            assert win.sessions.sessions[0].name in ask.call_args.args[2]
        assert area.recovery == token and area.draft is before and snapshot.exists()
        ask.return_value = 0
        with monkeypatch.context() as blocked:
            blocked.setattr(EditorFiles, "forget", _deny_cleanup)
            run()
            assert area.recovery == token and area.session_path == kept and snapshot.exists()
            assert win.isVisible() and area.draft is before
        run()
        assert not snapshot.exists() and not ui_ctx.settings.get(keys.PROTOCOL_DRAFTS[0])
        if action == "new":
            assert area.draft is not before and not area.problems.count()
        elif action == "tab":
            assert win.tab_for(win.sessions.sessions[0]).protocol is not area
        else:
            assert not win.isVisible()
    finally:
        win.shutdown()


def test_pending_recovery_ignores_placeholder_actions(
    kept: Path, ui_ctx: UiContext, qtbot: QtBot, monkeypatch: pytest.MonkeyPatch
) -> None:
    from threading import Event
    from protobench.presentation import messages

    (snapshot,) = ui_ctx.settings_path.parent.glob("drafts/*.json")
    source, draft = kept.read_bytes(), snapshot.read_bytes()
    files = ui_ctx.protocol_files()
    recover = files.recover
    started, release = Event(), Event()

    def delayed(token: str) -> object:
        started.set()
        assert release.wait(10)
        return recover(token)

    monkeypatch.setattr(files, "recover", delayed)
    ui_ctx.protocol_files = lambda: files
    monkeypatch.setattr(messages, "ask", lambda *a, **k: 0)
    monkeypatch.setattr(messages, "inform", lambda *a, **k: None)
    win, area = _startup(ui_ctx, qtbot, show=False)
    token = area.recovery
    try:
        win.show()
        qtbot.waitUntil(started.is_set)
        area.add("commands")
        assert not area.save_now()
        area.file_action("file_save_as")
        area.restore(kept)
        with pytest.raises(ValueError):
            area.keep_draft()
        assert not area.discard_recovery()
        area.new()
        win.close_current_session()
        win.save_window_state()
        assert win.tab_for(win.sessions.sessions[0]).protocol is area
        assert area.pending and area.recovery == token and area.session_path == kept
        assert not area.dirty and snapshot.read_bytes() == draft and kept.read_bytes() == source
        release.set()
        qtbot.waitUntil(lambda: not area.pending and area.checked is not None)
        assert area.draft.name == "Private pending" and area.filename == kept
        assert area.save_now() and not snapshot.exists()
    finally:
        release.set()
        win.shutdown()


def test_unresolved_move_and_keep_another_session(
    kept: Path, ui_ctx: UiContext, qtbot: QtBot, monkeypatch: pytest.MonkeyPatch
) -> None:
    from protobench.presentation import messages
    from unittest.mock import Mock

    (snapshot,) = ui_ctx.settings_path.parent.glob("drafts/*.json")
    data = snapshot.read_bytes()
    win, area = _failed_start(ui_ctx, qtbot, monkeypatch)
    token = area.recovery
    target = kept.with_name("separate.json")
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *a: (str(target), ""))
    try:
        area.add_command.click()
        qtbot.waitUntil(area.save.isEnabled)
        ask = Mock(side_effect=[2, 1])
        monkeypatch.setattr(messages, "ask", ask)
        win.close_current_session()
        assert ask.call_count == 2 and str(kept) in ask.call_args.args[2]
        assert area.filename == target and not area.dirty and area.session_path == kept
        assert win.tab_for(win.sessions.sessions[0]).protocol is area
        win.new_session()
        other = win.tab_for(win.sessions.sessions[1]).protocol
        other.change(Row(), "protocol.name", "Another draft")
        win.tabs.tabBar().moveTab(0, 1)
        monkeypatch.setattr(messages, "ask", lambda *a, **k: 3)
        assert win.close()
        assert snapshot.read_bytes() == data
        assert ui_ctx.settings.get(keys.PROTOCOL_DRAFTS[1]) == token
        assert ui_ctx.settings.get(keys.PROTOCOL_PATHS[1]) == str(kept)
        win, other = _startup(ui_ctx, qtbot)
        area = win.tab_for(win.sessions.sessions[1]).protocol
        qtbot.waitUntil(lambda: not area.pending and area.checked is not None)
        assert area.draft.name == "Private pending" and area.filename == kept
        assert other.draft.name == "Another draft" and not other.filename
        monkeypatch.setattr(messages, "ask", lambda *a, **k: 0)
        assert win.close()
        assert not list(snapshot.parent.glob("*.json"))
    finally:
        win.shutdown()
