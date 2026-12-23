"""Extra coverage: context menu, UX54 expansion, byte clicks and settings fallback."""

from __future__ import annotations

from typing import Any

import pytest
from PySide6.QtCore import QCoreApplication, QEvent, QPoint, QPointF, Qt
from PySide6.QtGui import QContextMenuEvent, QMouseEvent
from PySide6.QtWidgets import QLineEdit, QStyleOptionViewItem
from PySide6.QtTest import QTest
from pytestqt.qtbot import QtBot

from protobench.application.protocol_editor import Row
from protobench.application.settings import app_keys as keys
from protobench.presentation.areas.protocol_editor import ProtocolArea
from protobench.presentation.context import UiContext

from qt.test_frame_blocks import seed_area


@pytest.fixture
def area(qtbot: QtBot, ui_ctx: UiContext) -> ProtocolArea:
    widget = ProtocolArea(ui_ctx)
    qtbot.addWidget(widget)
    widget.resize(1100, 700)
    widget.show()
    return widget


def _option(rect: object = None) -> Any:
    opt: Any = QStyleOptionViewItem()
    if rect is not None:
        opt.rect = rect
    return opt


def test_long_block_expand_collapse_and_context_menu(
    area: ProtocolArea, qtbot: QtBot, monkeypatch: pytest.MonkeyPatch
) -> None:
    seed_area(area, qtbot)
    area.change(
        Row(),
        "defaults.layout.blocks",
        [{"id": "big", "kind": "const", "bytes": " ".join(f"{i:02X}" for i in range(40))}],
    )
    area.select(Row("commands", "b"))
    qtbot.waitUntil(lambda: area.save.isEnabled() and area.blocks.canvas.list_model.rowCount() == 1)
    canvas = area.blocks.canvas
    assert canvas.select_block("big")
    canvas._update_context_actions()
    assert canvas.context_expand.isEnabled()

    opt = _option(canvas.visualRect(canvas.list_model.index(0, 0)))
    small_h = canvas.delegate.sizeHint(opt, canvas.list_model.index(0, 0)).height()
    canvas.context_expand.trigger()
    assert "big" in canvas.expanded_blocks
    big_h = canvas.delegate.sizeHint(opt, canvas.list_model.index(0, 0)).height()
    assert big_h > small_h
    canvas.context_expand.trigger()
    assert "big" not in canvas.expanded_blocks

    seen: list[str] = []
    canvas.actionRequested.connect(seen.append)
    canvas.context_split.trigger()
    canvas.context_merge.trigger()
    canvas.context_remove.trigger()
    assert seen == ["split", "merge", "remove"]
    monkeypatch.setattr(canvas, "open_hex_editor", lambda: True)
    canvas.context_edit.trigger()

    calls: list[object] = []

    def fake_exec(*a: object) -> int:
        calls.append(a)
        return 0

    monkeypatch.setattr(canvas.context_menu, "exec", fake_exec)
    ev = QContextMenuEvent(QContextMenuEvent.Reason.Mouse, QPoint(20, 20), QPoint(100, 100))
    canvas.contextMenuEvent(ev)
    assert calls


def test_delegate_data_editor_and_byte_click(area: ProtocolArea, qtbot: QtBot) -> None:
    seed_area(area, qtbot)
    area.change(
        Row(),
        "defaults.layout.blocks",
        [{"id": "big", "kind": "const", "bytes": " ".join(f"{i:02X}" for i in range(40))}],
    )
    area.select(Row("commands", "b"))
    qtbot.waitUntil(lambda: area.save.isEnabled() and area.blocks.canvas.list_model.rowCount() == 1)
    canvas = area.blocks.canvas
    canvas.select_block("big")
    model = canvas.list_model
    item_rect = canvas.visualRect(model.index(0, 0))
    opt = _option(item_rect)

    small_size = canvas.delegate.sizeHint(opt, model.index(0, 0))
    rects = canvas.delegate._token_rects(model.cells[0], item_rect)
    assert len([box for idx, box in rects if idx is not None and idx >= 0]) == 8
    canvas.expanded_blocks.add("big")
    assert canvas.delegate.sizeHint(opt, model.index(0, 0)).height() > small_size.height()
    canvas.expanded_blocks.discard("big")

    assert model.data(model.index(0, 0), Qt.ItemDataRole.ToolTipRole)
    assert model.data(model.index(0, 0)) == "big"
    assert model.data(model.index(-1, 0)) is None
    assert model.rowCount(model.index(0, 0)) == 0
    assert model.cell(99) is None
    assert model.flags(model.index(0, 0)) & Qt.ItemFlag.ItemIsDragEnabled
    assert model.supportedDropActions() == Qt.DropAction.MoveAction
    assert model.supportedDragActions() == Qt.DropAction.MoveAction
    assert model.mimeTypes() == ["application/x-protobench-block"]

    clicks: list[tuple[str, int]] = []
    canvas.delegate.byteClicked.connect(lambda b, p: clicks.append((b, p)))
    rects_after = canvas.delegate._token_rects(model.cells[0], item_rect)
    target_box = next(box for idx, box in rects_after if idx == 2)
    press = QMouseEvent(
        QEvent.Type.MouseButtonPress,
        QPointF(target_box.center()),
        Qt.MouseButton.LeftButton,
        Qt.MouseButton.LeftButton,
        Qt.KeyboardModifier.NoModifier,
    )
    assert canvas.delegate.editorEvent(press, model, opt, model.index(0, 0)) is False
    assert clicks and clicks[-1] == ("big", 2)

    editor = QLineEdit(canvas)
    canvas.delegate.setEditorData(editor, model.index(0, 0))
    assert editor.text().startswith("00")
    count = area.history.stack.index()
    canvas.delegate.setModelData(editor, model, model.index(0, 0))
    qtbot.waitUntil(lambda: area.save.isEnabled())
    assert area.history.stack.index() == count

    canvas.delegate.updateEditorGeometry(editor, opt, model.index(0, 0))
    assert editor.width() > 0
    assert canvas.open_hex_editor() is True
    editor2 = canvas.findChild(QLineEdit, "block_hex_editor")
    if editor2 is not None:
        QTest.keyClick(editor2, Qt.Key.Key_Escape)
    assert canvas._hex_key_char(Qt.Key.Key_7) == "7"
    assert canvas._hex_key_char(Qt.Key.Key_C) == "C"
    assert canvas._hex_key_char(Qt.Key.Key_Z) is None


def test_settings_invalid_fallback_in_area_widgets(qtbot: QtBot, ui_ctx: UiContext) -> None:
    store = ui_ctx.settings._store
    store.write(keys.PROTOCOL_BLOCK_SCOPE.name, "variant")
    store.write(keys.PROTOCOL_BLOCK_SPLIT.name, "not-an-int")
    first = ProtocolArea(ui_ctx)
    qtbot.addWidget(first)
    assert first.ctx.settings.get(keys.PROTOCOL_BLOCK_SCOPE) == "command"
    assert first.ctx.settings.get(keys.PROTOCOL_BLOCK_SPLIT) == 62

    ui_ctx.settings.set(keys.PROTOCOL_BLOCK_SCOPE, "protocol")
    ui_ctx.settings.set(keys.PROTOCOL_BLOCK_SPLIT, 40)
    second = ProtocolArea(ui_ctx)
    qtbot.addWidget(second)
    assert second.block_target == "protocol"
    assert second.ctx.settings.get(keys.PROTOCOL_BLOCK_SPLIT) == 40
    ui_ctx.settings.set(keys.PROTOCOL_BLOCK_SCOPE, "command")


def test_initial_block_sizes_timer_dropped_when_area_closed_early(ui_ctx: UiContext) -> None:
    from protobench.presentation.areas.protocol_editor import ProtocolArea

    for _ in range(5):
        fresh = ProtocolArea(ui_ctx)
        fresh.close()
        fresh.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    QCoreApplication.processEvents()
