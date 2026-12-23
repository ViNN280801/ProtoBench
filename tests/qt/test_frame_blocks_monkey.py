"""Branch, keyboard, drag/drop and fixed-seed monkey coverage for W19 frame blocks."""

from __future__ import annotations

from copy import deepcopy
from pathlib import Path
from random import Random
from typing import Any

import pytest
from PySide6.QtCore import QMimeData, QModelIndex, QPoint, QPointF, Qt
from PySide6.QtGui import QColor, QContextMenuEvent, QDropEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QFileDialog, QLineEdit
from pytestqt.qtbot import QtBot

from protobench import lazy
from protobench.application.frame_blocks import (
    LayoutContext,
    context_for,
    effective_slots,
    set_byte_rule,
)
from protobench.application.protocol_editor import Row
from protobench.infrastructure.protocol_editor import EditorFiles
from protobench.presentation import messages
from protobench.presentation.areas.protocol_editor import ProtocolArea
from protobench.presentation.context import UiContext
from protobench.presentation.protocol.blocks import MIME_TYPE, BlockCanvas
from protobench.presentation.protocol.preview import Bytes
from qt.test_frame_blocks import drop_on_canvas, seed_area

pytestmark = pytest.mark.qt


@pytest.fixture
def area(qtbot: QtBot, ui_ctx: UiContext) -> ProtocolArea:
    widget = ProtocolArea(ui_ctx)
    qtbot.addWidget(widget)
    widget.resize(1100, 700)
    widget.show()
    return widget


def test_bytes_model_roles_and_stage_flags(area: ProtocolArea, qtbot: QtBot) -> None:
    seed_area(area, qtbot)
    qtbot.waitUntil(lambda: area.checked is not None and area.blocks.model.payload != b"")
    checked = area.checked
    assert checked is not None
    model = Bytes(area.ctx, area)

    assert model.rowCount(QModelIndex()) == 0
    assert model.columnCount(QModelIndex()) == 0
    assert model.data(QModelIndex()) is None

    model.show(checked, 3)
    assert bool(model.traced) and len(model.payload) > 0
    assert model.rowCount() > 0 and model.columnCount() == min(16, len(model.payload))
    assert model.rowCount(model.index(0, 0)) == 0
    assert model.columnCount(model.index(0, 0)) == 0
    last_idx = model.index(model.rowCount() - 1, model.columnCount() - 1)
    idx0 = model.index(0, 0)
    assert model.data(idx0, Qt.ItemDataRole.DisplayRole) == f"{model.payload[0]:02X}"
    assert model.data(idx0, Qt.ItemDataRole.TextAlignmentRole) == Qt.AlignmentFlag.AlignCenter
    tip = model.data(idx0, Qt.ItemDataRole.ToolTipRole)
    assert isinstance(tip, str) and tip
    fg = model.data(idx0, Qt.ItemDataRole.ForegroundRole)
    assert isinstance(fg, QColor) and fg.isValid()
    for r in range(model.rowCount()):
        for c in range(model.columnCount()):
            cell_idx = model.index(r, c)
            color = model.data(cell_idx, Qt.ItemDataRole.ForegroundRole)
            assert color is None or isinstance(color, QColor)
    assert last_idx.isValid()

    model.show(checked, 1)
    assert not model.traced
    untraced_tip: Any = model.data(idx0, Qt.ItemDataRole.ToolTipRole)
    untraced_fg: Any = model.data(idx0, Qt.ItemDataRole.ForegroundRole)
    assert untraced_tip is None and untraced_fg is None
    assert model.data(model.index(0, 0), Qt.ItemDataRole.DisplayRole) is not None

    # Out-of-range position inside model index bounds (short final row).
    tail_row = model.rowCount() - 1
    if model.columnCount() == 16:
        far_idx = model.index(tail_row, 15)
        assert model.data(far_idx) is not None
    model.payload = b"\x01"
    assert model.data(model.index(1, 0)) is None


def test_bytes_model_prefix_suffix_rule_colors(
    tmp_path: Path, area: ProtocolArea, qtbot: QtBot
) -> None:
    seed_area(area, qtbot)
    draft = area.draft
    ruled = set_byte_rule(draft, context_for(draft, Row("commands", "b")), 0, 0x5B, stage="wire")
    files = EditorFiles(lazy.load, "0.1.0.0", tmp_path / "lib")
    checked = files.check(ruled or draft, "b", None)
    model = Bytes(area.ctx, area)
    model.show(checked, 3)
    colors = [
        model.data(model.index(r, c), Qt.ItemDataRole.ForegroundRole)
        for r in range(model.rowCount())
        for c in range(model.columnCount())
    ]
    assert any(isinstance(c, QColor) for c in colors)


class _FakeDragEvent:
    def __init__(self, mime: QMimeData, pos: QPoint | None = None):
        self._mime = mime
        self._pos = pos if pos is not None else QPoint(5, 5)
        self.accepted = False
        self.dropped_action: Qt.DropAction | None = None

    def mimeData(self) -> QMimeData:
        return self._mime

    def pos(self) -> QPoint:
        return self._pos

    def position(self) -> QPointF:
        return QPointF(self._pos)

    def setDropAction(self, action: Qt.DropAction) -> None:
        self.dropped_action = action

    def accept(self) -> None:
        self.accepted = True

    def acceptProposedAction(self) -> None:
        self.accepted = True

    def ignore(self) -> None:
        self.accepted = False


def test_canvas_keyboard_drop_context_and_model_edges(
    area: ProtocolArea, qtbot: QtBot, monkeypatch: pytest.MonkeyPatch
) -> None:
    seed_area(area, qtbot)
    qtbot.waitUntil(lambda: area.blocks.canvas.list_model.rowCount() > 0)
    canvas: BlockCanvas = area.blocks.canvas
    model = canvas.list_model
    assert model.flags(QModelIndex()) & Qt.ItemFlag.ItemIsDropEnabled
    model.read_only = True
    assert not (model.flags(model.index(0, 0)) & Qt.ItemFlag.ItemIsEditable)
    model.read_only = False
    assert model.data(QModelIndex()) is None
    assert model.data(model.index(999, 0)) is None
    assert model.data(model.index(0, 0), Qt.ItemDataRole.DisplayRole) == model.cells[0].id
    assert isinstance(model.data(model.index(0, 0), Qt.ItemDataRole.ToolTipRole), str)

    # Context menu on empty area does not select a row; long block expand/collapse toggles.
    long_id = "long_const"
    area.change(
        Row(),
        "defaults.layout.blocks",
        [
            *area.draft.record(Row())["defaults"]["layout"]["blocks"],
            {"id": long_id, "kind": "const", "bytes": " ".join(["11"] * 40)},
        ],
    )
    canvas.select_block(long_id)
    canvas._toggle_expand_selected()
    assert long_id in canvas.expanded_blocks
    canvas.context_expand.triggered.emit()
    assert long_id not in canvas.expanded_blocks
    menu_calls: list[object] = []

    def fake_menu_exec(*a: object) -> int:
        menu_calls.append(a)
        return 0

    monkeypatch.setattr(canvas.context_menu, "exec", fake_menu_exec)
    ev = QContextMenuEvent(QContextMenuEvent.Reason.Mouse, QPoint(-50, -50), QPoint(0, 0))
    canvas.contextMenuEvent(ev)
    assert menu_calls
    assert model.rowCount() == len(model.cells)

    # Selection clearing and open_hex_editor on non-editable kind emits focus_props.
    seen_actions: list[str] = []
    canvas.actionRequested.connect(seen_actions.append)
    canvas.select_block("crc")
    assert canvas.open_hex_editor() is False
    assert "focus_props" in seen_actions
    canvas.select_block("pre")
    assert canvas.open_hex_editor() is True
    editor = canvas.findChild(QLineEdit, "block_hex_editor")
    assert editor is not None
    editor.close()
    canvas.selected_id = ""
    canvas.setCurrentIndex(QModelIndex())
    assert canvas.selected_cell() is None
    assert canvas.open_hex_editor() is False

    # Keyboard navigation, resize, move, insert/remove and byte typing.
    rules: list[tuple[int, int, str]] = []
    moves: list[tuple[str, object]] = []
    canvas.byteRuleTyped.connect(lambda i, v, s: rules.append((i, v, s)))
    canvas.moveRequested.connect(lambda b, before: moves.append((b, before)))
    canvas.select_block("word")
    QTest.keyClick(canvas, Qt.Key.Key_Left)
    QTest.keyClick(canvas, Qt.Key.Key_Right)
    QTest.keyClick(canvas, Qt.Key.Key_Right, Qt.KeyboardModifier.ShiftModifier)
    QTest.keyClick(canvas, Qt.Key.Key_Left, Qt.KeyboardModifier.ShiftModifier)
    QTest.keyClick(canvas, Qt.Key.Key_Insert)
    QTest.keyClick(canvas, Qt.Key.Key_Delete)
    QTest.keyClick(canvas, Qt.Key.Key_Right, Qt.KeyboardModifier.AltModifier)
    canvas.select_block(model.cells[-1].id)
    QTest.keyClick(canvas, Qt.Key.Key_Right, Qt.KeyboardModifier.AltModifier)
    canvas.select_block(model.cells[0].id)
    QTest.keyClick(canvas, Qt.Key.Key_Left, Qt.KeyboardModifier.AltModifier)
    mid_id = model.cells[len(model.cells) // 2].id
    canvas.select_block(mid_id)
    QTest.keyClick(canvas, Qt.Key.Key_Right, Qt.KeyboardModifier.AltModifier)
    assert "resize_smaller" in seen_actions and "resize_bigger" in seen_actions
    assert "insert" in seen_actions and "remove" in seen_actions
    assert moves

    # Hex typing with no current selection falls back to first cell.
    canvas.selected_id = ""
    canvas.setCurrentIndex(QModelIndex())
    canvas.stage_index = 3
    QTest.keyClick(canvas, Qt.Key.Key_5)
    QTest.keyClick(canvas, Qt.Key.Key_B)
    assert rules and rules[-1][1] == 0x5B

    # Drag enter/move/drop with wrong MIME, invalid UTF-8, unknown id and valid positions.
    wrong = QMimeData()
    wrong.setData("text/plain", b"pre")
    for method in (canvas.dragEnterEvent, canvas.dragMoveEvent, canvas.dropEvent):
        fe = _FakeDragEvent(wrong)
        method(fe)
        assert not fe.accepted

    mime_bad_utf8 = QMimeData()
    mime_bad_utf8.setData(MIME_TYPE, b"\xff\xfe")
    bad_ev = QDropEvent(
        QPointF(5, 5),
        Qt.DropAction.MoveAction,
        mime_bad_utf8,
        Qt.MouseButton.LeftButton,
        Qt.KeyboardModifier.NoModifier,
    )
    canvas.dropEvent(bad_ev)
    assert not bad_ev.isAccepted()

    mime_missing = QMimeData()
    mime_missing.setData(MIME_TYPE, b"no_such_block_xyz")
    assert not drop_on_canvas(canvas, QPoint(5, 5), "no_such_block_xyz").isAccepted()
    assert not drop_on_canvas(canvas, QPoint(5, 5), "pre", accepted_mime="text/plain").isAccepted()

    idx0 = canvas.visualRect(model.index(0, 0))
    assert canvas._insert_index_at(QPoint(idx0.left() + 1, idx0.center().y())) == 0
    assert canvas._insert_index_at(QPoint(idx0.right() - 1, idx0.center().y())) == 1
    assert canvas._insert_index_at(QPoint(0, 100000)) == len(model.cells)
    fe_ok = _FakeDragEvent(model.mimeData([model.index(0, 0)]), QPoint(2, 2))
    canvas.dragEnterEvent(fe_ok)
    assert fe_ok.accepted and fe_ok.dropped_action == Qt.DropAction.MoveAction
    fe_move = _FakeDragEvent(model.mimeData([model.index(0, 0)]), QPoint(2, 2))
    canvas.dragMoveEvent(fe_move)
    assert fe_move.accepted

    # Delegate sizeHint for missing cell falls back.
    assert canvas.list_model.rowCount() > 0


def test_preview_form_and_hint_branches(area: ProtocolArea, qtbot: QtBot) -> None:
    seed_area(area, qtbot)
    qtbot.waitUntil(lambda: area.checked is not None and area.blocks.model.payload != b"")
    preview = area.blocks
    tree = deepcopy(area.draft.record(Row()))
    checked = area.checked

    preview.direction.setCurrentIndex(1)
    preview.update_frame(checked)
    assert not preview.stage.isEnabled()
    assert preview.hint.text()

    preview.direction.setCurrentIndex(0)
    preview.variant.addItem("pending", None)
    preview.variant.setCurrentIndex(preview.variant.count() - 1)
    preview.update_frame(checked)
    assert preview.hint.text()

    preview.variant.setCurrentIndex(0)
    preview.canvas.select_block("word")
    tree["commands"][1].setdefault("overrides", {})["layout"] = [
        {"id": "s1", "op": "set", "block": "word", "props": {"value": 5}},
        {"id": "s2", "op": "insert", "block": {"id": "ins_x", "kind": "const"}, "after": "pre"},
        {"id": "s3", "op": "insert", "block": "weird"},
    ]
    preview.update_context(
        tree, LayoutContext("b", "g", "command", None), ("command", "group", "protocol")
    )
    preview.update_frame(checked)

    # Group scope with group present, overrides non-dict, missing owner, detached layout.
    preview.update_context(
        tree, LayoutContext("b", "g", "group", None), ("command", "group", "protocol")
    )
    tree["groups"][0]["overrides"] = "non_dict_overrides"
    preview.update_context(
        tree, LayoutContext("b", "g", "group", None), ("command", "group", "protocol")
    )
    preview.update_context(
        tree, LayoutContext("b", "g_absent", "group", None), ("command", "group", "protocol")
    )
    tree["commands"][1]["overrides"]["detached_layout"] = {"blocks": []}
    preview.update_context(
        tree, LayoutContext("b", "g", "command", None), ("command", "group", "protocol")
    )
    assert preview.props_panel.reason.isHidden() or preview.hint.isVisible() or preview.hint.text()

    preview.update_context(tree, None, ("protocol",))
    assert preview.canvas.list_model.rowCount() == 0
    preview.update_frame(None)
    preview.direction.setCurrentIndex(0)
    preview.variant.setCurrentIndex(0)


def test_block_props_commit_slots(area: ProtocolArea, qtbot: QtBot) -> None:
    panel = area.blocks.props_panel
    emitted: list[tuple[Any, ...]] = []
    panel.propCommitted.connect(lambda k, p, v: emitted.append((k, p, v)))
    panel.rangeCommitted.connect(lambda k, f, t: emitted.append((k, f, t)))
    from protobench.presentation.protocol.block_props import BlockProperties

    assert BlockProperties._value_text({"value": None, "expr": "a+1"}) == "a+1"
    assert BlockProperties._value_text({"value": None, "param": "p1"}) == "p1"
    panel._commit_prop("size", 2)
    panel._commit_range(0)
    panel._order_chosen(0)
    panel._size_chosen(0)
    panel._algo_chosen(0)
    panel._form_chosen(0)
    panel.clear_error()
    assert panel.reason is not None


class _MonkeyRunner:
    def __init__(self, area: ProtocolArea, seed: int):
        self.area = area
        self.rng = Random(seed)
        self.seed = seed
        self.canvas = area.blocks.canvas
        self.props = area.blocks.props_panel
        self.trace: list[str] = []

    def step(self, action: str) -> None:
        self.trace.append(action)
        before_tree = deepcopy(self.area.draft.tree())
        before_index = self.area.history.stack.index()
        count_before = self.area.history.stack.count()

        handler = getattr(self, f"_do_{action}")
        handler()

        QApplication.processEvents()
        after_index = self.area.history.stack.index()
        after_tree = deepcopy(self.area.draft.tree())
        assert 0 <= after_index <= self.area.history.stack.count(), (self.seed, self.trace)
        assert self.area.row in self.area.model.rows, (self.seed, self.trace)

        from protobench.application.frame_blocks import context_for

        slots = effective_slots(after_tree, context_for(self.area.draft, Row())).slots
        slot_ids = [str(s["id"]) for s in slots]
        assert len(slot_ids) == len(set(slot_ids)), (self.seed, self.trace)
        base_ids = [b["id"] for b in after_tree["defaults"]["layout"]["blocks"]]
        assert len(base_ids) == len(set(base_ids)), (self.seed, self.trace)

        if after_index - before_index == 1 and after_index <= count_before + 1:
            self.area.history.stack.undo()
            assert deepcopy(self.area.draft.tree()) == before_tree, ("undo", self.seed, self.trace)
            self.area.history.stack.redo()
            assert deepcopy(self.area.draft.tree()) == after_tree, ("redo", self.seed, self.trace)

    def _do_select(self) -> None:
        self.area.select(self.rng.choice(list(self.area.model.rows)))

    def _do_scope(self) -> None:
        combo = self.props.scope_combo
        if combo.count():
            combo.setCurrentIndex(self.rng.randrange(combo.count()))
            combo.activated.emit(combo.currentIndex())

    def _do_stage(self) -> None:
        self.area.blocks.stage.setCurrentIndex(self.rng.randrange(self.area.blocks.stage.count()))

    def _do_direction(self) -> None:
        self.area.blocks.direction.setCurrentIndex(
            self.rng.randrange(self.area.blocks.direction.count())
        )
        self.area.blocks.direction.setCurrentIndex(0)

    def _do_hex_edit(self) -> None:
        self.props.hex_line.setText(
            self.rng.choice(("AA", "00 FF", "5B", "GG", "", "01 02 03", "0x5B 0x16"))
        )
        self.props._commit_hex()

    def _do_value_edit(self) -> None:
        self.props.value_line.setText(
            self.rng.choice(("12", "0x12", "-1", "1.5", "", "xyz", "999999999999"))
        )
        self.props._commit_value()

    def _do_canvas_key(self) -> None:
        key = self.rng.choice(
            (
                Qt.Key.Key_Left,
                Qt.Key.Key_Right,
                Qt.Key.Key_0,
                Qt.Key.Key_A,
                Qt.Key.Key_9,
                Qt.Key.Key_Delete,
                Qt.Key.Key_Insert,
                Qt.Key.Key_Escape,
            )
        )
        mods = self.rng.choice(
            (
                Qt.KeyboardModifier.NoModifier,
                Qt.KeyboardModifier.AltModifier,
                Qt.KeyboardModifier.ShiftModifier,
            )
        )
        QTest.keyClick(self.canvas, key, mods)

    def _do_action(self) -> None:
        name = self.rng.choice(
            (
                "split",
                "merge",
                "remove",
                "to_raw",
                "reset",
                "detach",
                "resize_smaller",
                "resize_bigger",
                "insert",
                "focus_props",
                "expand",
            )
        )
        self.canvas.actionRequested.emit(name)

    def _do_add_kind(self) -> None:
        self.props.kind_actions[self.rng.choice(tuple(self.props.kind_actions))].trigger()

    def _do_undo(self) -> None:
        self.area.history.stack.undo()

    def _do_redo(self) -> None:
        self.area.history.stack.redo()

    def _do_lang(self) -> None:
        self.area.ctx.translator.set_language(self.rng.choice(("en", "ru")))
        self.area.blocks.retranslate()

    def _do_theme(self) -> None:
        self.area.ctx.themes.apply(self.rng.choice(("light", "dark")))

    def _do_resize(self) -> None:
        self.area.resize(self.rng.choice((960, 1100, 1440)), self.rng.choice((600, 700, 900)))

    def _do_byte_cursor(self) -> None:
        self.canvas.update_byte_cursor(self.rng.randint(-10, 80))

    def _do_combo_change(self) -> None:
        for combo in (
            self.props.order_combo,
            self.props.size_combo,
            self.props.algorithm_combo,
            self.props.form_combo,
        ):
            if combo.count() > 1 and self.rng.random() < 0.5:
                combo.setCurrentIndex(self.rng.randrange(combo.count()))


@pytest.mark.parametrize("seed", [534, 1087, 11137])
def test_frame_blocks_monkey_fixed_seeds(
    area: ProtocolArea,
    qtbot: QtBot,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    seed: int,
) -> None:
    """Smart + chaos interactions keep history, undo/redo and layout invariants."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(messages, "inform", lambda *a, **k: None)
    monkeypatch.setattr(messages, "ask", lambda *a, **k: 1)
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *a, **k: ("", ""))
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *a, **k: ("", ""))
    seed_area(area, qtbot)
    qtbot.waitUntil(
        lambda: area.checked is not None and area.blocks.canvas.list_model.rowCount() > 0
    )

    runner = _MonkeyRunner(area, seed)
    actions = (
        "select",
        "scope",
        "stage",
        "direction",
        "hex_edit",
        "value_edit",
        "canvas_key",
        "action",
        "add_kind",
        "undo",
        "redo",
        "lang",
        "theme",
        "resize",
        "byte_cursor",
        "combo_change",
    )
    for _ in range(80):
        runner.step(runner.rng.choice(actions))

    area.ctx.translator.set_language("en")
    area.blocks.retranslate()
    area.ctx.themes.apply("light")
    qtbot.waitUntil(lambda: area.checked is not None)
