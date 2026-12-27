"""Interactive block canvas, properties panel and W18 integration tests."""

from __future__ import annotations

import os
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest
from PySide6.QtCore import QMimeData, QPoint, QPointF, Qt
from PySide6.QtGui import QColor, QDropEvent
from PySide6.QtWidgets import QApplication, QLineEdit
from PySide6.QtTest import QTest
from pytestqt.qtbot import QtBot

from protobench.application.protocol_editor import Row
from protobench.application.settings import app_keys as keys
from protobench.application.themes import THEME_ORDER, contrast
from protobench.presentation.areas.protocol_editor import ProtocolArea
from protobench.presentation.context import UiContext
from protobench.presentation.protocol.blocks import MIME_TYPE, BlockCanvas

pytestmark = pytest.mark.qt


@pytest.fixture
def area(qtbot: QtBot, ui_ctx: UiContext) -> ProtocolArea:
    widget = ProtocolArea(ui_ctx)
    qtbot.addWidget(widget)
    widget.resize(1100, 700)
    widget.show()
    return widget


def seed_area(area: ProtocolArea, qtbot: QtBot) -> None:
    blocks = [
        {"id": "pre", "kind": "const", "bytes": "02"},
        {"id": "code", "kind": "code"},
        {
            "id": "crc",
            "kind": "checksum",
            "algorithm": "SUM8",
            "range": {"from": "code", "to": "code"},
        },
        {"id": "word", "kind": "field", "type": "u16", "value": 4660},
        {"id": "data", "kind": "payload"},
        {"id": "tail", "kind": "const", "bytes": "03 04"},
    ]
    area.change(Row(), "groups", [{"id": "g", "name": "Group"}])
    commands = [
        {
            "id": "a",
            "name": "Command A",
            "code": "10",
            "group": "g",
            "payload": [{"id": "pa", "kind": "const", "bytes": "AA BB"}],
        },
        {
            "id": "b",
            "name": "Command B",
            "code": "11",
            "group": "g",
            "payload": [{"id": "pb", "kind": "field", "type": "u8", "value": 7}],
        },
    ]
    area.change(Row(), "defaults.layout.blocks", blocks)
    area.change(Row(), "commands", commands)
    area.select(Row("commands", "b"))
    qtbot.waitUntil(lambda: area.save.isEnabled() and area.blocks.canvas.list_model.rowCount() > 0)
    area.blocks.canvas.select_block("crc")
    area.blocks.props_panel.repaint()


def drop_on_canvas(
    canvas: BlockCanvas, pos: QPoint, block_id: str, accepted_mime: str = MIME_TYPE
) -> QDropEvent:
    mime = QMimeData()
    mime.setData(accepted_mime, block_id.encode("utf-8"))
    event = QDropEvent(
        QPointF(pos),
        Qt.DropAction.MoveAction,
        mime,
        Qt.MouseButton.LeftButton,
        Qt.KeyboardModifier.NoModifier,
    )
    canvas.dropEvent(event)
    return event


def active_editor(canvas: BlockCanvas) -> QLineEdit:
    editor = canvas.findChild(QLineEdit, "block_hex_editor")
    assert isinstance(editor, QLineEdit)
    return editor


def wire_now(area: ProtocolArea) -> bytes:
    assert area.checked is not None
    return area.checked.frame.wire


def test_canvas_selection_provenance_and_hex_commit(area: ProtocolArea, qtbot: QtBot) -> None:
    seed_area(area, qtbot)
    canvas = area.blocks.canvas
    assert canvas.select_block("pre")
    panel = area.blocks.props_panel
    qtbot.waitUntil(lambda: panel.hex_line.isVisible())
    assert panel.hex_line.text() == "02"
    assert panel.scope_combo.currentData() == "command"
    count = area.history.stack.index()

    panel.hex_line.setText("aa")
    QTest.keyClick(panel.hex_line, Qt.Key.Key_Return)
    qtbot.waitUntil(lambda: area.history.stack.index() == count + 1)
    cell_pre = next(c for c in canvas.list_model.cells if c.id == "pre")
    assert cell_pre.overridden and "bytes" in cell_pre.overridden_props
    assert cell_pre.inherited
    qtbot.waitUntil(lambda: wire_now(area).startswith(b"\xaa"))
    assert area.blocks.hex_line.text() == area.blocks.model.payload.hex(" ").upper()

    area.history.stack.undo()
    qtbot.waitUntil(lambda: area.history.stack.index() == count)
    cell_pre = next(c for c in canvas.list_model.cells if c.id == "pre")
    assert not cell_pre.overridden
    qtbot.waitUntil(
        lambda: next(c for c in canvas.list_model.cells if c.id == "pre").data == b"\x02"
    )


def test_s8_canvas_drag_split_byte_and_step_undo(area: ProtocolArea, qtbot: QtBot) -> None:
    seed_area(area, qtbot)
    assert area.blocks.props_panel.scope_combo.currentData() == "command"
    initial_tree = area.draft.tree()
    initial_wire = wire_now(area)
    base_index = area.history.stack.index()
    canvas = area.blocks.canvas

    # Real drop event moves crc after the payload block (before tail).
    tail_row = next(i for i, c in enumerate(canvas.list_model.cells) if c.id == "tail")
    target_rect = canvas.visualRect(canvas.list_model.index(tail_row, 0))
    event = drop_on_canvas(canvas, target_rect.center(), "crc")
    assert event.isAccepted()
    assert area.history.stack.index() == base_index + 1
    slot_ids = [c["id"] for c in area.draft.tree()["defaults"]["layout"]["blocks"]]
    b_overrides = area.draft.record(Row("commands", "b")).get("overrides", {})
    assert b_overrides.get("layout")[-1]["op"] == "move"
    assert slot_ids == ["pre", "code", "crc", "word", "data", "tail"]
    assert area.blocks.props_panel.scope_combo.currentData() == "command"

    qtbot.waitUntil(area.save.isEnabled)
    qtbot.waitUntil(
        lambda: (
            [c.id for c in canvas.list_model.cells].index("crc")
            > [c.id for c in canvas.list_model.cells].index("pb")
        )
    )

    # Convert typed 2-byte field to raw and split into two blocks.
    assert canvas.select_block("word")
    qtbot.waitUntil(lambda: area.blocks.props_panel.to_raw_btn.isEnabled())
    area.blocks.props_panel.to_raw_btn.click()
    assert area.history.stack.index() == base_index + 2
    qtbot.waitUntil(lambda: area.blocks.props_panel.split_btn.isEnabled())
    area.blocks.props_panel.split_btn.click()
    assert area.history.stack.index() == base_index + 3
    ids_now = [c.id for c in canvas.list_model.cells]
    assert "word" in ids_now and len([i for i in ids_now if i.startswith("word")]) == 2

    # Type 5B on byte 0 of the frame.
    canvas.setFocus()
    assert canvas.select_block("pre")
    area.blocks.canvas.byte_cursor = 0
    area.blocks.canvas.update_byte_cursor(0)
    QTest.keyClick(canvas, Qt.Key.Key_5)
    assert area.history.stack.index() == base_index + 3
    QTest.keyClick(canvas, Qt.Key.Key_B)
    assert area.history.stack.index() == base_index + 4
    qtbot.waitUntil(lambda: area.save.isEnabled() and wire_now(area).startswith(b"\x5b"))

    # Blocks, hex preview and engine wire bytes agree.
    view_wire = b"".join(c.wire for c in canvas.list_model.cells if c.enabled)
    assert view_wire == wire_now(area)
    assert area.blocks.model.payload == wire_now(area)
    assert bytes.fromhex(area.blocks.hex_line.text()) == wire_now(area)

    # Command A is unaffected by B's byte rule.
    area.select(Row("commands", "a"))
    qtbot.waitUntil(
        lambda: (
            area.save.isEnabled()
            and bool(area.blocks.model.payload)
            and area.blocks.model.payload[0] != 0x5B
        )
    )
    assert area.blocks.model.payload[0] == 0x02
    area.select(Row("commands", "b"))
    qtbot.waitUntil(
        lambda: (
            area.save.isEnabled() and area.checked is not None and area.checked.resolved is not None
        )
    )

    # Step-by-step undo restores exact initial tree and bytes, redo reapplies all four steps.
    for step in range(4):
        area.history.stack.undo()
        assert area.history.stack.index() == base_index + 3 - step
    assert area.draft.tree() == initial_tree
    area.select(Row("commands", "b"))
    qtbot.waitUntil(lambda: area.save.isEnabled() and area.blocks.model.payload == initial_wire)
    for _ in range(4):
        area.history.stack.redo()
    area.select(Row("commands", "b"))
    qtbot.waitUntil(lambda: area.save.isEnabled() and wire_now(area).startswith(b"\x5b"))
    assert area.draft.tree() != initial_tree


def test_inline_hex_editor_and_decoded_value_sync(area: ProtocolArea, qtbot: QtBot) -> None:
    seed_area(area, qtbot)
    canvas = area.blocks.canvas
    assert canvas.select_block("word")
    canvas.setFocus()
    QTest.keyClick(canvas, Qt.Key.Key_F2)
    editor = active_editor(canvas)
    assert editor.text() == "12 34"
    editor.setText("beef")
    QTest.keyClick(editor, Qt.Key.Key_Return)
    qtbot.waitUntil(
        lambda: (
            area.save.isEnabled()
            and any(c.id == "word" and c.data == b"\xbe\xef" for c in canvas.list_model.cells)
        )
    )
    word_cell = next(c for c in canvas.list_model.cells if c.id == "word")
    assert word_cell.data == bytes.fromhex("BE EF")
    assert area.blocks.props_panel.value_line.text() == "48879"

    area.blocks.props_panel.value_line.setText("255")
    QTest.keyClick(area.blocks.props_panel.value_line, Qt.Key.Key_Return)
    qtbot.waitUntil(
        lambda: any(c.id == "word" and c.data == b"\x00\xff" for c in canvas.list_model.cells)
    )
    before_count = area.history.stack.count()
    area.blocks.props_panel.value_line.setText("70000")
    area.blocks.props_panel.value_line.editingFinished.emit()
    qtbot.waitUntil(lambda: bool(area.blocks.props_panel.reason.text()))
    assert area.history.stack.count() == before_count


def test_actions_keyboard_reasons_and_noop(area: ProtocolArea, qtbot: QtBot) -> None:
    seed_area(area, qtbot)
    canvas = area.blocks.canvas
    panel = area.blocks.props_panel

    assert canvas.select_block("word")
    assert not panel.split_btn.isEnabled()
    assert panel.reason.text()
    assert not panel.merge_btn.isEnabled()
    assert panel.merge_btn.toolTip()

    # Insert key adds a block after selection (one undo step).
    count = area.history.stack.count()
    canvas.setFocus()
    QTest.keyClick(canvas, Qt.Key.Key_Insert)
    assert area.history.stack.count() == count + 1
    assert canvas.list_model.rowCount() > 6

    # Move keyboard shortcut Alt+Right moves selected block one step right.
    selected = canvas.selected_id
    before_order = [c.id for c in canvas.list_model.cells]
    QTest.keyClick(canvas, Qt.Key.Key_Right, Qt.KeyboardModifier.AltModifier)
    qtbot.waitUntil(lambda: [c.id for c in canvas.list_model.cells] != before_order)
    assert area.history.stack.count() == count + 2
    QTest.keyClick(canvas, Qt.Key.Key_Left, Qt.KeyboardModifier.AltModifier)
    assert area.history.stack.count() == count + 3
    assert selected

    # Half typed byte plus Esc adds no rule and no undo entry.
    QTest.keyClick(canvas, Qt.Key.Key_5)
    QTest.keyClick(canvas, Qt.Key.Key_Escape)
    assert area.history.stack.count() == count + 3
    assert canvas.byte_buffer == ""

    # Ctrl+Shift+D splits selected const/raw block and Ctrl+Shift+M merges back.
    assert canvas.select_block("tail")
    QTest.keyClick(
        canvas,
        Qt.Key.Key_D,
        Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.ShiftModifier,
    )
    qtbot.waitUntil(lambda: canvas.list_model.rowCount() > len(before_order))
    QTest.keyClick(
        canvas,
        Qt.Key.Key_M,
        Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.ShiftModifier,
    )
    qtbot.waitUntil(lambda: area.save.isEnabled())

    # Delete removes selected block once.
    count = area.history.stack.count()
    assert canvas.select_block("tail")
    QTest.keyClick(canvas, Qt.Key.Key_Delete)
    assert area.history.stack.count() == count + 1
    area.history.stack.undo()
    assert canvas.select_block("tail")


def test_scope_switch_reset_detach_and_settings(
    area: ProtocolArea, qtbot: QtBot, ui_ctx: UiContext
) -> None:
    seed_area(area, qtbot)
    panel = area.blocks.props_panel
    assert panel.scope_combo.currentData() == "command"

    assert area.blocks.canvas.select_block("pre")
    edited = panel.hex_line
    edited.setText("5A")
    edited.editingFinished.emit()
    qtbot.waitUntil(lambda: area.blocks.canvas.list_model.cells[0].overridden)
    assert panel.reset_btn.isEnabled()
    panel.reset_btn.click()
    qtbot.waitUntil(lambda: not area.blocks.canvas.list_model.cells[0].overridden)

    # Switch edit scope to protocol; subsequent edit touches base layout directly.
    idx = panel.scope_combo.findData("protocol")
    assert idx >= 0
    panel.scope_combo.setCurrentIndex(idx)
    panel.scope_combo.activated.emit(idx)
    assert ui_ctx.settings.get(keys.PROTOCOL_BLOCK_SCOPE) == "protocol"
    assert panel.scope_combo.currentData() == "protocol"

    assert area.blocks.canvas.select_block("tail")
    panel.hex_line.setText("FE")
    panel.hex_line.editingFinished.emit()
    base_tail = area.draft.tree()["defaults"]["layout"]["blocks"][-1]["bytes"]
    assert base_tail == "FE"
    assert area.blocks.canvas.list_model.cells[-1].scope == "protocol"

    # Detach only applies below protocol; switch to group and detach.
    idx_group = panel.scope_combo.findData("group")
    assert idx_group >= 0
    panel.scope_combo.setCurrentIndex(idx_group)
    panel.scope_combo.activated.emit(idx_group)
    if panel.detach_btn.isEnabled():
        panel.detach_btn.click()
        group_over = area.draft.record(Row("groups", "g"))["overrides"]
        assert "detached_layout" in group_over

    # Persist vertical splitter share and invalid fallback via facade.
    area.body_splitter.setSizes([400, 300])
    area.body_splitter.splitterMoved.emit(400, 300)
    stored = ui_ctx.settings.get(keys.PROTOCOL_BLOCK_SPLIT)
    assert 15 <= stored <= 90

    settings_area = ProtocolArea(ui_ctx)
    qtbot.addWidget(settings_area)
    assert settings_area.blocks.props_panel.scope_combo.currentData() in (
        "command",
        "group",
        "protocol",
    )


def test_mime_plain_values_and_hostile_drops(area: ProtocolArea, qtbot: QtBot) -> None:
    seed_area(area, qtbot)
    canvas = area.blocks.canvas
    model = canvas.list_model
    mime = model.mimeData([model.index(0, 0)])
    raw = mime.data(MIME_TYPE).data()
    assert isinstance(raw, bytes) and raw.decode("utf-8") in [c.id for c in model.cells]
    assert b"PyObject" not in raw and b"@Variant" not in raw

    count = area.history.stack.count()
    rejected = drop_on_canvas(canvas, QPoint(5, 5), "crc", accepted_mime="text/plain")
    assert not rejected.isAccepted()
    unknown = drop_on_canvas(canvas, QPoint(5, 5), "no_such_block")
    assert area.history.stack.count() == count
    assert unknown is not None


def test_retranslation_and_response_read_only(area: ProtocolArea, qtbot: QtBot) -> None:
    seed_area(area, qtbot)
    area.blocks.props_panel.hex_line.setText("11")
    area.blocks.props_panel.hex_line.editingFinished.emit()
    qtbot.waitUntil(lambda: area.history.stack.canUndo())
    area.history.retranslate()
    en_tip = area.blocks.canvas.toolTip()
    area.ctx.translator.set_language("ru")
    area.retranslate()
    area.history.retranslate()
    assert area.blocks.canvas.toolTip() != en_tip
    assert area.blocks.hex_line.accessibleName() == area.ctx.t("blocks.hex_label")
    assert area.blocks.props_panel.kind_actions["const"].text()
    assert area.blocks.props_panel.add_btn.toolTip()
    area.ctx.translator.set_language("en")
    area.retranslate()
    assert area.blocks.canvas.toolTip() == en_tip

    area.blocks.direction.setCurrentIndex(1)
    assert not area.blocks.stage.isEnabled()
    assert area.blocks.props_panel.isHidden() or not area.blocks.props_panel.isVisible()
    area.blocks.direction.setCurrentIndex(0)
    assert area.blocks.stage.isEnabled()


def test_theme_tokens_contrast_all_themes(area: ProtocolArea, qtbot: QtBot) -> None:
    seed_area(area, qtbot)
    area.blocks.canvas.select_block("word")
    for theme_id in THEME_ORDER:
        area.ctx.themes.apply(theme_id)
        QApplication.processEvents()
        colors = area.ctx.themes.theme.colors
        assert contrast(colors["text"], colors["base"]) >= 4.5
        assert contrast(colors["muted_text"], colors["base"]) >= 4.5
        assert contrast(colors["accent"], colors["base"]) >= 3.0
        assert contrast(colors["ctl"], colors["base"]) >= 3.0
        image = area.blocks.canvas.grab()
        assert not image.isNull()
        for token in ("text", "base"):
            assert QColor(colors[token]).isValid()
    area.ctx.themes.apply("light")


SCALE_PROBE = textwrap.dedent(
    """
    import json, sys, tempfile
    from pathlib import Path
    from PySide6.QtCore import QRect
    from PySide6.QtWidgets import QApplication
    sys.path.insert(0, str(Path.cwd() / "src"))
    sys.path.insert(0, str(Path.cwd() / "tests"))
    from protobench.app import build
    from protobench.application.protocol_editor import Row
    from protobench.application.settings import app_keys as keys
    from protobench.presentation.main_window import MainWindow, MIN_SIZE
    from qt.layout_probe import clipped_widgets
    from qt.offscreen import configure_offscreen_font

    configure_offscreen_font()
    app = QApplication(sys.argv[:1])
    lang, theme, scale_tag, out_dir = sys.argv[1:5]
    with tempfile.TemporaryDirectory() as scratch:
        ctx = build(app, Path(scratch) / "s.ini")
        ctx.settings.set(keys.CONFIRM_EXIT, False)
        ctx.translator.set_language(lang)
        ctx.themes.apply(theme)
        win = MainWindow(ctx)
        tab = win.tabs.currentWidget()
        tab.set_connection_panel_visible(False)
        tab.work.setCurrentWidget(tab.protocol)
        area = tab.protocol
        area.change(Row(), "defaults.layout.blocks", [
            {"id": "pre", "kind": "const", "bytes": "02"},
            {"id": "code", "kind": "code"},
            {
                "id": "crc",
                "kind": "checksum",
                "algorithm": "SUM8",
                "range": {"from": "code", "to": "code"},
            },
            {"id": "word", "kind": "field", "type": "u16", "value": 4660},
            {"id": "data", "kind": "payload"},
            {"id": "tail", "kind": "const", "bytes": "03 04"},
        ])
        area.change(Row(), "commands", [
            {"id": "a", "name": "Command A", "code": "10"},
            {
                "id": "b",
                "name": "Command B",
                "code": "11",
                "payload": [{"id": "pb", "kind": "field", "type": "u8", "value": 7}],
            },
        ])
        area.select(Row("commands", "b"))
        win.resize(MIN_SIZE)
        win.show()
        for _ in range(30):
            app.processEvents()
        import time
        end = time.monotonic() + 2.0
        while time.monotonic() < end and area.blocks.canvas.list_model.rowCount() == 0:
            app.processEvents()
        area.blocks.canvas.select_block("crc")
        for _ in range(10):
            app.processEvents()
        small_clipped = clipped_widgets(win)
        canvas_hscroll = area.blocks.canvas.horizontalScrollBar().isVisible()
        min_area = [area.width(), area.height()]
        win.resize(1440, 900)
        for _ in range(12):
            app.processEvents()
        large_clipped = clipped_widgets(win)
        Path(out_dir).mkdir(parents=True, exist_ok=True)
        large_shot = Path(out_dir) / (lang + "-" + theme + "-" + scale_tag + "-large.png")
        win.grab().save(str(large_shot))
        win.resize(MIN_SIZE)
        for _ in range(10):
            app.processEvents()
        shot = Path(out_dir) / (lang + "-" + theme + "-" + scale_tag + ".png")
        win.grab().save(str(shot))
        sys.stdout.write("REPORT " + json.dumps({
            "ratio": win.devicePixelRatioF(),
            "min_size": [win.width(), win.height()],
            "min_area": min_area,
            "small_clipped": small_clipped,
            "large_clipped": large_clipped,
            "hscroll": canvas_hscroll,
            "shot": str(shot),
        }) + "\\n")
        win._closing_confirmed = True
        win.close()
    """
)


@pytest.mark.parametrize("scale", [1, 2])
@pytest.mark.parametrize("language", ["en", "ru"])
@pytest.mark.parametrize("theme", ["light", "dark"])
def test_adaptive_min_and_large_windows_screenshots(
    scale: int, language: str, theme: str, tmp_path: Path
) -> None:
    import json

    out_dir = Path.cwd() / "build" / "w19-shots"
    env = {
        **os.environ,
        "QT_QPA_PLATFORM": "offscreen",
        "QT_SCALE_FACTOR": str(scale),
        "PYTHONPATH": os.pathsep.join(
            [str(Path.cwd() / "tests"), os.environ.get("PYTHONPATH", "")]
        ),
    }
    result = subprocess.run(
        [sys.executable, "-c", SCALE_PROBE, language, theme, f"s{scale}", str(out_dir)],
        cwd=Path.cwd(),
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    line = next(ln for ln in result.stdout.splitlines() if ln.startswith("REPORT "))
    report = json.loads(line.removeprefix("REPORT "))
    assert report["ratio"] == float(scale)
    assert report["min_size"] == [960, 600]
    assert report["small_clipped"] == [], report["small_clipped"]
    assert report["large_clipped"] == [], report["large_clipped"]
    assert report["hscroll"] is False
    assert Path(report["shot"]).exists()


def _visible_hex_editors(canvas: BlockCanvas) -> list[QLineEdit]:
    return [w for w in canvas.findChildren(QLineEdit, "block_hex_editor") if w.isVisible()]


def _open_block_editor(area: ProtocolArea, qtbot: QtBot, block_id: str) -> QLineEdit:
    canvas = area.blocks.canvas
    assert canvas.select_block(block_id)
    canvas.setFocus()
    before = set(canvas.findChildren(QLineEdit, "block_hex_editor"))
    assert canvas.open_hex_editor() is True
    qtbot.waitUntil(
        lambda: (
            any(
                e.isVisible()
                for e in canvas.findChildren(QLineEdit, "block_hex_editor")
                if e not in before
            )
            or bool(_visible_hex_editors(canvas))
        ),
        timeout=2000,
    )
    fresh = [
        e
        for e in canvas.findChildren(QLineEdit, "block_hex_editor")
        if e not in before and e.isVisible()
    ]
    editors = fresh or _visible_hex_editors(canvas)
    assert editors
    editor = editors[-1]
    editor.setFocus()
    return editor


def _settle(area: ProtocolArea, qtbot: QtBot) -> None:
    qtbot.waitUntil(
        lambda: area._checking is None and not area.poll.isActive(),
        timeout=5000,
    )
    qtbot.wait(30)


def test_rev1_inline_shortcuts_commit_and_escape_safe(area: ProtocolArea, qtbot: QtBot) -> None:
    import shiboken6

    seed_area(area, qtbot)
    canvas = area.blocks.canvas
    ed = _open_block_editor(area, qtbot, "word")
    assert ed.text() == "12 34"
    order0 = [c.id for c in canvas.list_model.cells]
    count0 = area.history.stack.index()
    rows0 = canvas.list_model.rowCount()

    for key, mods in (
        (Qt.Key.Key_Insert, Qt.KeyboardModifier.NoModifier),
        (Qt.Key.Key_Left, Qt.KeyboardModifier.AltModifier),
        (Qt.Key.Key_Right, Qt.KeyboardModifier.AltModifier),
        (Qt.Key.Key_Left, Qt.KeyboardModifier.ShiftModifier),
        (Qt.Key.Key_Right, Qt.KeyboardModifier.ShiftModifier),
        (Qt.Key.Key_D, Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.ShiftModifier),
        (Qt.Key.Key_M, Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.ShiftModifier),
    ):
        assert shiboken6.isValid(ed)
        ed.setFocus()
        QTest.keyClick(ed, key, mods)
        qtbot.wait(10)
        assert shiboken6.isValid(ed) and ed.isVisible()
        assert [c.id for c in canvas.list_model.cells] == order0
        assert area.history.stack.index() == count0
        assert canvas.list_model.rowCount() == rows0

    ed.selectAll()
    QTest.keyClick(ed, Qt.Key.Key_Delete)
    assert ed.text() == ""
    assert canvas.list_model.rowCount() == rows0
    assert area.history.stack.index() == count0

    QTest.keyClicks(ed, "BEEF")
    QTest.keyClick(ed, Qt.Key.Key_Return)
    qtbot.waitUntil(lambda: area.history.stack.index() == count0 + 1, timeout=3000)
    qtbot.waitUntil(lambda: area.save.isEnabled(), timeout=3000)
    word_cell = next(c for c in canvas.list_model.cells if c.id == "word")
    assert word_cell.logical == bytes.fromhex("BE EF")

    ed2 = _open_block_editor(area, qtbot, "word")
    ed2.setText("1234")
    QTest.keyClick(ed2, Qt.Key.Key_Escape)
    qtbot.waitUntil(lambda: not shiboken6.isValid(ed2) or not ed2.isVisible(), timeout=2000)
    assert area.history.stack.index() == count0 + 1
    assert next(c for c in canvas.list_model.cells if c.id == "word").logical == bytes.fromhex(
        "BE EF"
    )


def test_rev1_wire_stage_unchanged_hex_and_to_raw_preserve_wire(
    area: ProtocolArea, qtbot: QtBot
) -> None:
    seed_area(area, qtbot)
    blocks = [
        dict(b, bytes="7E")
        if b["id"] == "pre"
        else dict(b, value=0x7E12)
        if b["id"] == "word"
        else b
        for b in area.draft.record(Row())["defaults"]["layout"]["blocks"]
    ]
    area.change(Row(), "defaults.layout.blocks", blocks)
    area.change(Row(), "defaults.escaping", {"enabled": True, "preset": "hdlc"})
    area.select(Row("commands", "b"))
    area.blocks.stage.setCurrentIndex(3)
    _settle(area, qtbot)
    qtbot.waitUntil(lambda: area.save.isEnabled(), timeout=5000)

    canvas = area.blocks.canvas
    panel = area.blocks.props_panel
    assert area.checked is not None
    wire0 = area.checked.frame.wire
    assert "7d 5e" in wire0.hex(" ")
    idx0 = area.history.stack.index()

    ed = _open_block_editor(area, qtbot, "pre")
    assert ed.text() == "7E"
    QTest.keyClick(ed, Qt.Key.Key_Return)
    qtbot.wait(50)
    _settle(area, qtbot)
    assert area.history.stack.index() == idx0
    assert area.checked is not None and area.checked.frame.wire == wire0
    assert area.save.isEnabled()
    base_pre = next(
        b for b in area.draft.record(Row())["defaults"]["layout"]["blocks"] if b["id"] == "pre"
    )
    assert base_pre["bytes"] == "7E"

    pre_hex0 = next(c.logical for c in canvas.list_model.cells if c.id == "pre")
    assert panel.hex_line.text() != "FF 12"
    checked_w = area.checked
    assert checked_w is not None
    word_origins = [i for i, o in enumerate(checked_w.frame.origins) if o.block == "word"]
    first_word_wire = word_origins[0]
    area.change(
        Row(),
        "defaults.rules",
        [{"id": "wset", "op": "set", "stage": "wire", "index": first_word_wire, "value": "FF"}],
    )
    _settle(area, qtbot)
    qtbot.waitUntil(lambda: area.save.isEnabled(), timeout=5000)
    canvas.select_block("word")
    area.blocks.refresh()
    assert panel.hex_line.text() == "7E 12"
    assert panel.value_line.text() == str(0x7E12)
    wire_before_hex = wire_now(area)
    h_before_hex = area.history.stack.index()
    panel.hex_line.setFocus()
    panel.hex_line.editingFinished.emit()
    _settle(area, qtbot)
    assert area.history.stack.index() == h_before_hex
    assert wire_now(area) == wire_before_hex
    assert pre_hex0 == bytes.fromhex("7E")

    area.change(
        Row(),
        "defaults.rules",
        [
            {
                "id": "wi",
                "op": "insert",
                "stage": "wire",
                "index": first_word_wire + 1,
                "bytes": "99",
            }
        ],
    )
    _settle(area, qtbot)
    qtbot.waitUntil(lambda: area.save.isEnabled(), timeout=5000)
    assert canvas.select_block("word")
    area.blocks.refresh()
    wire_before_raw = wire_now(area)
    count_before_raw = area.history.stack.index()
    assert panel.to_raw_btn.isEnabled()
    panel.to_raw_btn.click()
    qtbot.waitUntil(lambda: area.history.stack.index() == count_before_raw + 1, timeout=3000)
    _settle(area, qtbot)
    assert wire_now(area) == wire_before_raw
    assert area.save.isEnabled()
    assert area.checked is not None and area.checked.frame.issues == ()


def test_rev1_reset_buttons_split_merge_and_pure_insert(area: ProtocolArea, qtbot: QtBot) -> None:
    seed_area(area, qtbot)
    canvas = area.blocks.canvas
    panel = area.blocks.props_panel
    inherited_wire = wire_now(area)

    canvas.select_block("word")
    panel.to_raw_btn.click()
    qtbot.waitUntil(
        lambda: (
            any(c.id == "word" and c.kind == "raw" for c in canvas.list_model.cells)
            and area.save.isEnabled()
        ),
        timeout=3000,
    )
    canvas.select_block("word")
    panel.split_btn.click()
    qtbot.waitUntil(lambda: canvas.list_model.rowCount() >= 7, timeout=3000)
    _settle(area, qtbot)
    right_id = next(
        c.id
        for c in canvas.list_model.cells
        if c.id not in ("pre", "code", "crc", "word", "data", "tail")
    )
    split_index = area.history.stack.index()

    assert canvas.select_block("word")
    assert panel.reset_btn.isEnabled()
    panel.reset_btn.click()
    qtbot.waitUntil(
        lambda: area.checked is not None and area.checked.frame.wire == inherited_wire, timeout=5000
    )
    assert area.history.stack.index() == split_index + 1
    assert right_id not in [c.id for c in canvas.list_model.cells]

    area.history.stack.undo()
    qtbot.waitUntil(lambda: area.history.stack.index() == split_index, timeout=2000)
    qtbot.waitUntil(lambda: right_id in [c.id for c in canvas.list_model.cells], timeout=3000)
    _settle(area, qtbot)
    assert canvas.select_block(right_id)
    assert panel.reset_btn.isEnabled()
    panel.reset_btn.click()
    qtbot.waitUntil(
        lambda: area.checked is not None and area.checked.frame.wire == inherited_wire, timeout=5000
    )
    assert right_id not in [c.id for c in canvas.list_model.cells]

    tree_blocks = area.draft.record(Row())["defaults"]["layout"]["blocks"]
    extra = [dict(b) for b in tree_blocks if b["id"] not in ("c1", "c2")]
    tail_pos = next(i for i, b in enumerate(extra) if b["id"] == "tail")
    extra[tail_pos:tail_pos] = [
        {"id": "c1", "kind": "const", "bytes": "AA"},
        {"id": "c2", "kind": "const", "bytes": "BB"},
    ]
    area.change(Row(), "defaults.layout.blocks", extra)
    area.select(Row("commands", "b"))
    _settle(area, qtbot)
    qtbot.waitUntil(lambda: area.save.isEnabled(), timeout=5000)
    wire_before_merge = wire_now(area)

    canvas.select_block("c1")
    assert panel.merge_btn.isEnabled()
    panel.merge_btn.click()
    qtbot.waitUntil(lambda: "c2" not in [c.id for c in canvas.list_model.cells], timeout=3000)
    _settle(area, qtbot)
    merged_index = area.history.stack.index()
    assert canvas.select_block("c1")
    assert panel.reset_btn.isEnabled()
    panel.reset_btn.click()
    qtbot.waitUntil(
        lambda: area.checked is not None and area.checked.frame.wire == wire_before_merge,
        timeout=5000,
    )
    assert area.history.stack.index() == merged_index + 1
    assert {"c1", "c2"} <= {c.id for c in canvas.list_model.cells}

    canvas.select_block("pre")
    panel.kind_actions["const"].trigger()
    qtbot.waitUntil(
        lambda: (
            area.blocks.canvas.selected_id not in {"pre", "c1", "c2"}
            and bool(area.blocks.canvas.selected_id)
        ),
        timeout=3000,
    )
    ins_id = canvas.selected_id
    assert ins_id
    assert not panel.reset_btn.isEnabled()
    assert area.ctx.t("blocks.reason.reset_insert") in panel.reset_btn.toolTip()
    h_ins = area.history.stack.index()
    panel.reset_btn.click()
    _settle(area, qtbot)
    assert ins_id in [c.id for c in canvas.list_model.cells]
    assert area.history.stack.index() == h_ins


def test_rev1_stage2_and_computed_byte_typing_refused(area: ProtocolArea, qtbot: QtBot) -> None:
    seed_area(area, qtbot)
    canvas = area.blocks.canvas
    panel = area.blocks.props_panel

    area.blocks.stage.setCurrentIndex(2)
    area.blocks.refresh()
    word_cell = next(c for c in canvas.list_model.cells if c.id == "word")
    canvas.select_block("word")
    canvas.update_byte_cursor(word_cell.start)
    h0 = area.history.stack.index()
    QTest.keyClick(canvas, Qt.Key.Key_5)
    QTest.keyClick(canvas, Qt.Key.Key_B)
    _settle(area, qtbot)
    assert area.history.stack.index() == h0
    assert panel.reason.text() == area.ctx.t("blocks.reason.escape_rule")
    assert area.blocks.hint.text() == area.ctx.t("blocks.reason.escape_rule")
    assert canvas.byte_buffer == ""
    rules = area.draft.record(Row("commands", "b")).get("overrides", {}).get("rules", [])
    assert rules == []

    area.blocks.stage.setCurrentIndex(0)
    area.blocks.refresh()
    crc_cell = next(c for c in canvas.list_model.cells if c.id == "crc")
    canvas.select_block("crc")
    canvas.update_byte_cursor(crc_cell.start)
    _settle(area, qtbot)
    h1 = area.history.stack.index()
    QTest.keyClick(canvas, Qt.Key.Key_5)
    QTest.keyClick(canvas, Qt.Key.Key_B)
    _settle(area, qtbot)
    assert area.history.stack.index() == h1
    assert panel.reason.text() == area.ctx.t("blocks.reason.hex_length")
    assert area.blocks.hint.text() == area.ctx.t("blocks.reason.hex_length")
    assert rules == area.draft.record(Row("commands", "b")).get("overrides", {}).get("rules", [])


def test_rev1_range_combos_reject_invalid_without_history_or_blank(
    area: ProtocolArea, qtbot: QtBot
) -> None:
    seed_area(area, qtbot)
    blocks = [
        {"id": "pre", "kind": "const", "bytes": "02"},
        {"id": "len", "kind": "length", "size": 1, "range": {"from": "code", "to": "word"}},
        {"id": "code", "kind": "code"},
        {"id": "word", "kind": "field", "type": "u16", "value": 4660},
        {
            "id": "crc",
            "kind": "checksum",
            "algorithm": "SUM8",
            "range": {"from": "code", "to": "word"},
        },
        {"id": "data", "kind": "payload"},
        {"id": "tail", "kind": "const", "bytes": "03 04"},
    ]
    area.change(Row(), "defaults.layout.blocks", blocks)
    area.select(Row("commands", "b"))
    qtbot.waitUntil(lambda: area.save.isEnabled(), timeout=5000)
    canvas = area.blocks.canvas
    panel = area.blocks.props_panel
    assert canvas.select_block("len")
    area.blocks.refresh()
    h0 = area.history.stack.index()

    bad_from = panel.from_combo.findData("tail")
    assert bad_from >= 0
    panel.from_combo.setCurrentIndex(bad_from)
    panel.from_combo.activated.emit(bad_from)
    _settle(area, qtbot)
    assert area.history.stack.index() == h0
    assert panel.from_combo.currentData() == "code"
    assert panel.to_combo.currentData() == "word"
    assert area.save.isEnabled()
    assert all(c.data for c in canvas.list_model.cells if c.enabled and c.kind != "payload")
    assert area.blocks.hex_line.isVisible()
    assert panel.reason.text()
    assert area.blocks.hint.text() == panel.reason.text()

    good_to = panel.to_combo.findData("tail")
    assert good_to >= 0
    panel.to_combo.setCurrentIndex(good_to)
    panel.to_combo.activated.emit(good_to)
    qtbot.waitUntil(lambda: area.history.stack.index() == h0 + 1, timeout=3000)
    _settle(area, qtbot)
    assert panel.from_combo.currentData() == "code"
    assert panel.to_combo.currentData() == "tail"
    assert area.save.isEnabled()
    assert any(c.data for c in canvas.list_model.cells)


def test_rev1_checksum_alias_and_custom_crc_combo(area: ProtocolArea, qtbot: QtBot) -> None:
    seed_area(area, qtbot)
    canvas = area.blocks.canvas
    panel = area.blocks.props_panel

    def set_crc(alg: object) -> None:
        blocks = [
            dict(b, algorithm=alg) if b["id"] == "crc" else b
            for b in area.draft.record(Row())["defaults"]["layout"]["blocks"]
        ]
        area.change(Row(), "defaults.layout.blocks", blocks)
        canvas.select_block("crc")
        area.blocks.refresh()

    set_crc("CRC-16/CCITT-FALSE")
    assert panel.algorithm_combo.currentData() == "CRC-16/IBM-3740"
    assert panel.algorithm_combo.currentText() == "CRC-16/IBM-3740"

    custom = {
        "width": 16,
        "poly": 0xA001,
        "init": 0xFFFF,
        "refin": True,
        "refout": True,
        "xorout": 0,
    }
    set_crc(custom)
    assert panel.algorithm_combo.currentData() == custom
    assert panel.algorithm_combo.currentText() != "SUM8"

    sum_idx = panel.algorithm_combo.findData("SUM8")
    assert sum_idx >= 0
    panel.algorithm_combo.setCurrentIndex(sum_idx)
    panel.algorithm_combo.activated.emit(sum_idx)
    qtbot.waitUntil(lambda: area.save.isEnabled(), timeout=5000)
    crc_block = next(
        b for b in area.draft.record(Row())["defaults"]["layout"]["blocks"] if b["id"] == "crc"
    )
    assert crc_block["algorithm"] == "SUM8"


def test_rev1_preview_error_priority_over_typed_hint(area: ProtocolArea, qtbot: QtBot) -> None:
    seed_area(area, qtbot)
    canvas = area.blocks.canvas
    assert canvas.select_block("word")
    area.blocks.refresh()
    typed_hint = area.ctx.t("blocks.reason.typed")
    assert area.blocks.props_panel.reason.text() == typed_hint

    area.change(
        Row(),
        "defaults.rules",
        [{"id": "oor", "op": "set", "stage": "wire", "index": 99, "value": "5B"}],
    )
    qtbot.waitUntil(
        lambda: (
            area.checked is not None
            and any(i.level.name == "ERROR" for i in area.checked.issues)
            and not area.save.isEnabled()
        ),
        timeout=5000,
    )
    _settle(area, qtbot)
    checked = area.checked
    assert checked is not None
    error = next(i for i in checked.issues if i.level.name == "ERROR")
    assert area.blocks.hint.text() == area.ctx.issue_text(error)[:300]
    assert area.blocks.hint.text() != typed_hint

    area.change(Row(), "defaults.rules", [])
    qtbot.waitUntil(lambda: area.save.isEnabled(), timeout=5000)
    _settle(area, qtbot)
    assert area.blocks.props_panel.reason.text() == typed_hint
    assert area.blocks.hint.text() == typed_hint


def test_rev1_tooltip_escape_provenance_hex_scroll_and_split_share(
    area: ProtocolArea, qtbot: QtBot
) -> None:
    from dataclasses import replace
    from PySide6.QtGui import QTextDocument

    seed_area(area, qtbot)
    area.change(
        Row("groups", "g"),
        "overrides.layout",
        [{"id": "gs1", "op": "set", "block": "pre", "props": {"bytes": "5B"}}],
    )
    area.select(Row("commands", "b"))
    _settle(area, qtbot)
    canvas = area.blocks.canvas
    pre_cell = next(c for c in canvas.list_model.cells if c.id == "pre")
    assert pre_cell.overridden and pre_cell.scope == "group"
    assert "bytes" in pre_cell.overridden_props
    pre_tip = canvas._cell_tooltip(pre_cell)
    assert area.ctx.t("blocks.state.overridden") in pre_tip
    assert area.ctx.t("blocks.state.inherited") not in pre_tip
    assert area.ctx.t("editor.scope.group") in pre_tip

    pb_cell = next(c for c in canvas.list_model.cells if c.id == "pb")
    assert not pb_cell.overridden
    pb_tip = canvas._cell_tooltip(pb_cell)
    assert area.ctx.t("blocks.state.overridden") not in pb_tip

    hostile = replace(
        pre_cell, overridden_props=(), summary="<b>BOLD</b><img src='file:///etc/passwd'>"
    )
    tip = canvas.list_model.tip_for(hostile)
    assert "<b>" not in tip and "<img" not in tip
    doc = QTextDocument()
    doc.setHtml(tip)
    assert "<b>BOLD</b>" in doc.toPlainText()
    assert "\ufffc" not in doc.toPlainText()

    area.blocks.refresh()
    assert area.blocks.hex_line.cursorPosition() == 0

    area.ctx.settings.set(keys.PROTOCOL_BLOCK_SPLIT, 65)
    area._initial_block_sizes()
    sizes = area.body_splitter.sizes()
    pct = round(sizes[0] * 100 / max(1, sum(sizes)))
    assert abs(pct - 65) <= 1


def test_rev1_coalesced_patch_undo_redo_exact(area: ProtocolArea, qtbot: QtBot) -> None:
    seed_area(area, qtbot)
    base_index = area.history.stack.index()
    base_tree = area.draft.tree()
    assert area.blocks.canvas.select_block("word")
    area.blocks.refresh()

    for i in range(12):
        if i % 2 == 0:
            area._block_prop("word", "byte_order", "little" if i % 4 == 0 else "big")
        else:
            area._block_hex("word", f"{0x1100 + i:04X}")
    _settle(area, qtbot)
    assert area.save.isEnabled()
    final_tree = area.draft.tree()
    final_wire = wire_now(area)
    overrides = area.draft.record(Row("commands", "b"))["overrides"]["layout"]
    word_sets = [op for op in overrides if op.get("op") == "set" and op.get("block") == "word"]
    assert len(word_sets) == 1, word_sets

    final_index = area.history.stack.index()
    area.history.stack.undo()
    _settle(area, qtbot)
    assert area.draft.tree() != final_tree
    area.history.stack.redo()
    _settle(area, qtbot)
    assert area.draft.tree() == final_tree
    assert wire_now(area) == final_wire

    while area.history.stack.index() > base_index:
        area.history.stack.undo()
    _settle(area, qtbot)
    assert area.draft.tree() == base_tree
    while area.history.stack.index() < final_index:
        area.history.stack.redo()
    _settle(area, qtbot)
    assert area.draft.tree() == final_tree


def test_new1_expr_to_raw_hex_and_undo_ui(area: ProtocolArea, qtbot: QtBot) -> None:
    blocks = [
        {"id": "pre", "kind": "const", "bytes": "02"},
        {"id": "code", "kind": "code"},
        {"id": "word", "kind": "field", "type": "u16", "expr": "32274"},
        {"id": "tail", "kind": "const", "bytes": "03 04"},
    ]
    area.change(Row(), "defaults.layout.blocks", blocks)
    area.change(Row(), "defaults.escaping", {"enabled": True, "preset": "hdlc"})
    area.change(Row(), "commands", [{"id": "b", "name": "B", "code": "11", "payload": []}])
    area.select(Row("commands", "b"))
    area.blocks.stage.setCurrentIndex(3)
    area.blocks.refresh()
    _settle(area, qtbot)
    qtbot.waitUntil(lambda: area.save.isEnabled(), timeout=5000)

    assert area.checked is not None
    wire0 = area.checked.frame.wire
    tree0 = area.draft.tree()
    idx0 = area.history.stack.index()
    canvas = area.blocks.canvas
    panel = area.blocks.props_panel
    cell = next(c for c in canvas.list_model.cells if c.id == "word")
    assert cell.logical == b"\x7e\x12"
    assert cell.logical.hex(" ") != "00 00"

    assert canvas.select_block("word")
    area.blocks.refresh()
    _settle(area, qtbot)
    assert panel.hex_line.text() == "7E 12"

    ed = _open_block_editor(area, qtbot, "word")
    assert ed.text() == "7E 12"
    QTest.keyClick(ed, Qt.Key.Key_Return)
    _settle(area, qtbot)
    assert area.history.stack.index() == idx0
    assert area.draft.tree() == tree0
    assert area.checked is not None and area.checked.frame.wire == wire0

    assert canvas.select_block("word")
    area.blocks.refresh()
    assert panel.to_raw_btn.isEnabled()
    panel.to_raw_btn.click()
    qtbot.waitUntil(lambda: area.history.stack.index() == idx0 + 1, timeout=3000)
    _settle(area, qtbot)
    assert area.checked is not None and area.checked.frame.wire == wire0
    assert area.checked.frame.issues == () and area.save.isEnabled()
    assert area.draft.record(Row()).get("defaults", {}).get("layout", {}) is not None

    area.history.stack.undo()
    _settle(area, qtbot)
    assert area.draft.tree() == tree0
    assert area.checked is not None and area.checked.frame.wire == wire0


def test_new1_to_raw_button_kind_states_and_visible_refusal(
    area: ProtocolArea, qtbot: QtBot
) -> None:
    blocks = [
        {"id": "pre", "kind": "const", "bytes": "02"},
        {"id": "len", "kind": "length", "size": 1, "range": {"from": "pre", "to": "pre"}},
        {"id": "code", "kind": "code"},
        {
            "id": "bts",
            "kind": "bits",
            "size": 1,
            "fields": [{"id": "bf", "offset": 0, "width": 4, "value": 5}],
        },
        {"id": "pw", "kind": "field", "type": "u16", "param": "p"},
        {"id": "tail", "kind": "const", "bytes": "03 04"},
    ]
    area.change(Row(), "defaults.layout.blocks", blocks)
    area.change(Row(), "commands", [{"id": "b", "name": "B", "code": "11", "payload": []}])
    area.change(Row("commands", "b"), "params", [{"id": "p", "type": "u16", "default": 4660}])
    area.select(Row("commands", "b"))
    area.blocks.stage.setCurrentIndex(3)
    area.blocks.refresh()
    _settle(area, qtbot)
    qtbot.waitUntil(lambda: area.save.isEnabled(), timeout=5000)

    canvas = area.blocks.canvas
    panel = area.blocks.props_panel
    for key in ("len", "bts", "pre"):
        assert canvas.select_block(key)
        area.blocks.refresh()
        assert not panel.to_raw_btn.isEnabled(), key
        assert area.ctx.t("blocks.reason.to_raw") in panel.to_raw_btn.toolTip()

    area.blocks.stage.setCurrentIndex(2)
    area.blocks.refresh()
    assert canvas.select_block("pre")
    canvas.update_byte_cursor(0)
    _settle(area, qtbot)
    QTest.keyClick(canvas, Qt.Key.Key_5)
    _settle(area, qtbot)
    assert area.blocks.hint.isVisible()
    assert area.blocks.hint.text() == area.ctx.t("blocks.reason.escape_rule")

    assert canvas.select_block("pw")
    area.blocks.refresh()
    _settle(area, qtbot)
    assert panel.to_raw_btn.isEnabled()
    assert panel.hex_line.text() == "12 34"
    assert area.checked is not None
    wire_param = area.checked.frame.wire
    panel.to_raw_btn.click()
    _settle(area, qtbot)
    assert area.checked is not None and area.checked.frame.wire == wire_param
    assert area.save.isEnabled()

    area.change(
        Row(),
        "defaults.layout.blocks",
        [
            *area.draft.record(Row())["defaults"]["layout"]["blocks"],
            {"id": "sa", "kind": "address", "type": "u8", "source": "session"},
        ],
    )
    _settle(area, qtbot)
    assert canvas.select_block("sa")
    area.blocks.refresh()
    _settle(area, qtbot)
    assert not panel.to_raw_btn.isEnabled()
    assert area.ctx.t("blocks.reason.to_raw") in panel.to_raw_btn.toolTip()
    tree_before = area.draft.tree()
    idx_before = area.history.stack.index()
    area._block_to_raw("sa", area._block_ctx())
    _settle(area, qtbot)
    assert area.draft.tree() == tree_before
    assert area.history.stack.index() == idx_before
    assert area.blocks.hint.isVisible() and area.blocks.hint.text()
