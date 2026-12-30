"""Interactive block preview on the W18 validation pipeline (one engine with send)."""

from __future__ import annotations

from typing import Any, cast

from PySide6.QtCore import QAbstractTableModel, QModelIndex, QPersistentModelIndex, Qt, Signal
from PySide6.QtGui import QColor, QFontDatabase
from PySide6.QtWidgets import (
    QComboBox,
    QFrame,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from protobench_ui.application.frame_blocks import (
    LayoutContext,
    can_reset_block,
    can_to_raw,
    effective_slots,
    visual_items,
)
from protobench_ui.application.protocol_editor import Checked
from protobench_ui.application.settings.app_keys import PROTOCOL_STAGE
from protobench_storage.formats.descriptors import Tree
from protobench_frames.model.layout import MAX_FRAME
from protobench_frames.model.protocol import Overrides
from protobench_frames.model.rules import SetByte
from protobench_core.validation import Level
from protobench_ui.presentation.context import UiContext
from protobench_ui.presentation.protocol.block_props import BlockFormState, BlockProperties
from protobench_ui.presentation.protocol.blocks import BlockCanvas
from protobench_ui.presentation.viewmodels.frame_blocks import CanvasView, build_canvas_view

STAGES = ("fields", "length_crc", "escaping", "wire")
DIRECTIONS = ("request", "response")
EMPTY = QModelIndex()
type Index = QModelIndex | QPersistentModelIndex


class Bytes(QAbstractTableModel):
    """Compatibility byte table model fed by the exact selected stage snapshot."""

    def __init__(self, ctx: UiContext, parent: QWidget):
        super().__init__(parent)
        self.ctx = ctx
        self.result = Checked("", ())
        self.payload = b""
        self.traced = False

    def rowCount(self, parent: Index = EMPTY) -> int:
        return 0 if parent.isValid() else (len(self.payload) + 15) // 16

    def columnCount(self, parent: Index = EMPTY) -> int:
        return 0 if parent.isValid() else min(16, len(self.payload))

    def data(self, index: Index, role: int = Qt.ItemDataRole.DisplayRole) -> Any:
        pos = index.row() * 16 + index.column()
        if not index.isValid() or not 0 <= pos < len(self.payload):
            return None
        if role == Qt.ItemDataRole.DisplayRole:
            return f"{self.payload[pos]:02X}"
        if role == Qt.ItemDataRole.TextAlignmentRole:
            return Qt.AlignmentFlag.AlignCenter
        if self.traced:
            origin = self.result.frame.origins[pos]
            if role == Qt.ItemDataRole.ToolTipRole:
                return self.ctx.t(
                    "editor.origin",
                    index=pos,
                    block=origin.block,
                    scope=self.ctx.t("editor.scope." + origin.scope),
                    stage=self.ctx.t("editor.trace." + origin.stage),
                    rule=origin.rule or "",
                )
            if role == Qt.ItemDataRole.ForegroundRole:
                key = (
                    origin.kind
                    if origin.kind in ("length", "checksum", "code", "address")
                    else "payload"
                )
                if origin.kind == "const" and origin.scope != "command":
                    if origin.block == self.result.frame.origins[0].block:
                        key = "prefix"
                    elif origin.block == self.result.frame.origins[-1].block:
                        key = "suffix"
                return QColor(self.ctx.themes.theme.colors["danger" if origin.rule else key])
        return None

    def show(self, result: Checked, stage: int) -> None:
        self.beginResetModel()
        self.result = result
        self.traced = stage == 3
        snapshots = {s.stage: s.data for s in result.frame.stages}
        self.payload = snapshots.get(
            ("computed", "framed", "escape", "wire")[stage], result.frame.wire
        )
        self.endResetModel()


RULE_STAGE_NAMES = ("logical", "framed", "wire")


class Preview(QFrame):
    """Block canvas with hex mirror and properties right under the strip."""

    oneSendChanged = Signal()

    def __init__(self, ctx: UiContext, parent: QWidget):
        super().__init__(parent)
        self.ctx = ctx
        self.setObjectName("blocks_strip")
        self.setProperty("role", "card")
        self.title = QLabel(self)
        self.title.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Minimum)
        self.stage = QComboBox(self)
        self.direction = QComboBox(self)
        self.variant = QComboBox(self)
        self.variant.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon
        )
        self.variant.hide()
        self._one_send_rules: list[SetByte] = []
        self._one_send_seq = 0
        self.one_send_box = QGroupBox(self)
        self.one_send_index = QLineEdit(self.one_send_box)
        self.one_send_value = QLineEdit(self.one_send_box)
        self.one_send_stage = QComboBox(self.one_send_box)
        self.one_send_add = QPushButton(self.one_send_box)
        self.one_send_clear = QPushButton(self.one_send_box)
        self.one_send_state = QLabel(self.one_send_box)
        self.one_send_state.setWordWrap(True)
        self.one_send_state.setProperty("role", "muted")
        os_grid = QGridLayout(self.one_send_box)
        self.one_send_labels = [
            QLabel(self.one_send_box),
            QLabel(self.one_send_box),
            QLabel(self.one_send_box),
        ]
        os_grid.addWidget(self.one_send_labels[0], 0, 0)
        os_grid.addWidget(self.one_send_index, 0, 1)
        os_grid.addWidget(self.one_send_labels[1], 0, 2)
        os_grid.addWidget(self.one_send_value, 0, 3)
        os_grid.addWidget(self.one_send_labels[2], 0, 4)
        os_grid.addWidget(self.one_send_stage, 0, 5)
        os_grid.addWidget(self.one_send_add, 1, 0, 1, 2)
        os_grid.addWidget(self.one_send_clear, 1, 2, 1, 2)
        os_grid.addWidget(self.one_send_state, 1, 4, 1, 2)
        self.one_send_add.clicked.connect(self._add_one_send)
        self.one_send_clear.clicked.connect(self._clear_one_send)
        self.hint = QLabel(self)
        self.hint.setTextFormat(Qt.TextFormat.PlainText)
        self.hint.setProperty("role", "muted")
        self.hint.setWordWrap(True)
        self.hint.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Minimum)
        self.hex_line = QLineEdit(self)
        self.hex_line.setObjectName("preview_hex_line")
        self.hex_line.setReadOnly(True)
        self.hex_line.setMaxLength(MAX_FRAME * 4 + 16)
        self.hex_line.setFont(QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont))
        self.hex_line.setClearButtonEnabled(False)

        self.canvas = BlockCanvas(ctx, self)
        self.canvas.setMinimumHeight(self.fontMetrics().height() * 3)
        self.title.setMinimumHeight(self.title.fontMetrics().height())
        self.props_panel = BlockProperties(ctx, self)
        self.model = Bytes(ctx, self)
        self.result = Checked("", ())
        self._tree: Tree = {}
        self._layout_ctx: LayoutContext | None = None
        self._allowed_scopes: tuple[str, ...] = ("command", "protocol")

        props_outer = self.props_panel.layout()
        if props_outer is not None:
            props_outer.removeWidget(self.props_panel.top_row)
        self.props_panel.top_row.setParent(self)

        head = QHBoxLayout()
        head.setSpacing(max(6, self.fontMetrics().height() // 3))
        head.addWidget(self.title)
        head.addWidget(self.direction)
        head.addWidget(self.stage)
        head.addWidget(self.variant)
        head.addWidget(self.hex_line, 1)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(6, 6, 6, 6)
        layout.setSpacing(max(3, self.fontMetrics().height() // 6))
        layout.addLayout(head)
        layout.addWidget(self.one_send_box)
        layout.addWidget(self.canvas, 1)
        layout.addWidget(self.props_panel.top_row)
        layout.addWidget(self.props_panel)
        layout.addWidget(self.hint)
        self.hex_line.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        self.canvas.setMinimumHeight(self.fontMetrics().height() * 2)
        self.hint.setMinimumHeight(self.hint.fontMetrics().height())

        self.canvas.byteRuleRefused.connect(self.props_panel.set_notice)
        self.props_panel.feedbackChanged.connect(self.refresh)

        saved = ctx.settings.get(PROTOCOL_STAGE)
        self.retranslate()
        self.stage.setCurrentIndex(saved)
        self.refresh()
        self.stage.currentIndexChanged.connect(self.props_panel.clear_notice)
        self.stage.currentIndexChanged.connect(self.refresh)
        self.stage.currentIndexChanged.connect(
            lambda: self.ctx.settings.set(PROTOCOL_STAGE, self.stage.currentIndex())
        )
        self.direction.currentIndexChanged.connect(self.refresh)
        self.canvas.bytePending.connect(self._byte_pending)

    def send_overrides(self) -> Overrides | None:
        if not self._one_send_rules:
            return None
        return Overrides(rules=tuple(self._one_send_rules))

    def send_key(self) -> tuple[tuple[str, int, int], ...]:
        return tuple((r.stage, r.index, r.value) for r in self._one_send_rules)

    def _update_one_send_state(self, invalid: bool = False) -> None:
        t = self.ctx.t
        if invalid:
            self.one_send_state.setText(t("blocks.one_send.invalid"))
        elif self._one_send_rules:
            self.one_send_state.setText(
                t("blocks.one_send.active", count=len(self._one_send_rules))
            )
        else:
            self.one_send_state.setText(t("blocks.one_send.hint"))
        self.one_send_clear.setEnabled(bool(self._one_send_rules))

    def _add_one_send(self) -> None:
        try:
            index = int(self.one_send_index.text().strip(), 10)
            raw = self.one_send_value.text().strip()
            value = int(raw[2:] if raw.lower().startswith("0x") else raw, 16)
        except ValueError:
            self._update_one_send_state(invalid=True)
            return
        if not -MAX_FRAME <= index <= MAX_FRAME or not 0 <= value <= 255:
            self._update_one_send_state(invalid=True)
            return
        stage = str(self.one_send_stage.currentData() or "logical")
        self._one_send_seq += 1
        self._one_send_rules.append(
            SetByte(f"one_send_{self._one_send_seq}", index, value=value, stage=stage)
        )
        self.one_send_index.clear()
        self.one_send_value.clear()
        self._update_one_send_state()
        self.oneSendChanged.emit()

    def clear_one_send(self) -> None:
        self._clear_one_send()

    def _clear_one_send(self) -> None:
        had_rules = bool(self._one_send_rules)
        self._one_send_rules.clear()
        self.one_send_index.clear()
        self.one_send_value.clear()
        self._update_one_send_state()
        if had_rules:
            self.oneSendChanged.emit()

    def _byte_pending(self, digit: str) -> None:
        if digit:
            self.hint.setText(
                self.ctx.t("blocks.type_hex", index=self.canvas.byte_cursor, digit=digit)
            )
        else:
            self.refresh()

    def retranslate(self) -> None:
        t = self.ctx.t
        for combo, namespace, choices in (
            (self.direction, "direction", DIRECTIONS),
            (self.stage, "stage", STAGES),
        ):
            for i, key in enumerate(choices):
                if combo.count() <= i:
                    combo.addItem("")
                combo.setItemText(i, t("blocks." + namespace + "." + key))
            combo.setAccessibleName(t("blocks.title"))
            combo.setMinimumContentsLength(
                max(len(combo.itemText(i)) for i in range(combo.count()))
            )
        self.stage.setAccessibleName(t("blocks.title"))
        self.direction.setAccessibleName(t("blocks.title"))
        self.variant.setAccessibleName(t("editor.variants"))
        self.variant.setMinimumContentsLength(len(t("editor.choose_variant")))
        if self.variant.count():
            self.variant.setItemText(0, t("editor.choose_variant"))
        self.hex_line.setAccessibleName(t("blocks.hex_label"))
        self.hex_line.setToolTip(t("blocks.hex_label"))
        self.canvas.retranslate()
        self.props_panel.retranslate()
        self.one_send_box.setTitle(t("blocks.one_send.title"))
        self.one_send_labels[0].setText(t("blocks.one_send.index_label"))
        self.one_send_labels[1].setText(t("blocks.one_send.value_label"))
        self.one_send_labels[2].setText(t("blocks.one_send.stage"))
        self.one_send_index.setPlaceholderText(t("blocks.one_send.index"))
        self.one_send_value.setPlaceholderText(t("blocks.one_send.value"))
        self.one_send_index.setToolTip(t("blocks.one_send.index_tip"))
        self.one_send_value.setToolTip(t("blocks.one_send.value_tip"))
        self.one_send_index.setAccessibleName(t("blocks.one_send.index_label"))
        self.one_send_value.setAccessibleName(t("blocks.one_send.value_label"))
        self.one_send_stage.setAccessibleName(t("blocks.one_send.stage"))
        self.one_send_stage.setToolTip(t("blocks.one_send.stage"))
        if self.one_send_stage.count() != len(RULE_STAGE_NAMES):
            self.one_send_stage.clear()
            for name in RULE_STAGE_NAMES:
                self.one_send_stage.addItem(t("blocks.rule.stage." + name), name)
        else:
            for i, name in enumerate(RULE_STAGE_NAMES):
                self.one_send_stage.setItemText(i, t("blocks.rule.stage." + name))
        self.one_send_add.setText(t("blocks.one_send.add"))
        self.one_send_clear.setText(t("blocks.one_send.clear"))
        self.one_send_clear.setToolTip(t("blocks.one_send.clear_tip"))
        self._update_one_send_state()
        self.refresh()

    def update_context(
        self, tree: Tree, layout_ctx: LayoutContext | None, allowed_scopes: tuple[str, ...]
    ) -> None:
        prev_command = self._layout_ctx.command_id if self._layout_ctx is not None else None
        next_command = layout_ctx.command_id if layout_ctx is not None else None
        if layout_ctx is None or prev_command != next_command:
            self._clear_one_send()
        self._tree = tree
        self._layout_ctx = layout_ctx
        self._allowed_scopes = allowed_scopes
        self.refresh()

    def update_frame(self, result: Checked | None) -> None:
        self.result = result or Checked("", ())
        self.refresh()

    def _form_state(self, view: CanvasView, lctx: LayoutContext, reply: bool) -> BlockFormState:
        tree = self._tree
        items = visual_items(tree, lctx)
        selected = next((c for c in view.cells if c.id == self.canvas.selected_id), None)
        eff = effective_slots(tree, lctx)
        slot_ids = tuple(str(s.get("id")) for s in eff.slots)
        kinds = tuple(str(s.get("kind")) for s in eff.slots if s.get("enabled", True))

        block: Tree = {}
        next_block: Tree | None = None
        adjacent = False
        if selected is not None:
            for i, it in enumerate(items):
                if it.key == selected.id:
                    block = it.block
                    if i + 1 < len(items) and items[i + 1].container == it.container:
                        next_block = items[i + 1].block
                        adjacent = True
                    break

        can_reset = False
        reset_reason = ""
        if selected is not None and lctx.scope != "protocol" and not selected.is_payload_child:
            can_reset = can_reset_block(tree, lctx, selected.id)
            if not can_reset:
                parent_ids = {
                    str(s.get("id")) for s in effective_slots(tree, lctx, parent=True).slots
                }
                if selected.id not in parent_ids:
                    reset_reason = "blocks.reason.reset_insert"

        detached = False
        can_detach = False
        if lctx.scope != "protocol":
            if lctx.scope == "group":
                owner = next(
                    (g for g in tree.get("groups", ()) if g.get("id") == lctx.group_id), None
                )
            else:
                owner = next(
                    (c for c in tree.get("commands", ()) if c.get("id") == lctx.command_id), None
                )
            if isinstance(owner, dict):
                raw_over = cast(Tree, owner).get("overrides")
                over: Tree = cast(Tree, raw_over) if isinstance(raw_over, dict) else {}
                detached = over.get("detached_layout") is not None
                can_detach = not detached and not reply

        to_raw_reason = ""
        if selected is not None and not reply:
            to_raw_reason = can_to_raw(tree, lctx, selected.id, self.result)

        return BlockFormState(
            cell=None if reply else selected,
            block=block,
            slot_ids=slot_ids,
            kinds=kinds,
            allowed_scopes=self._allowed_scopes,
            scope=lctx.scope,
            detached=detached,
            can_reset=can_reset,
            next_block=next_block,
            adjacent=adjacent,
            can_detach=can_detach,
            read_only=reply or lctx.scope not in ("protocol", "group", "command"),
            reset_reason=reset_reason,
            to_raw_reason=to_raw_reason,
        )

    def refresh(self) -> None:
        t = self.ctx.t
        self.variant.setToolTip(self.variant.currentText())
        stage = self.stage.currentIndex()
        self.model.show(self.result, stage)
        reply = self.direction.currentIndex() == 1
        self.stage.setEnabled(not reply)
        active = not reply and bool(self.model.payload)
        self.title.setText(
            t("editor.bytes", n=len(self.model.payload)) if active else t("blocks.title")
        )
        self.hex_line.setText(self.model.payload.hex(" ").upper())
        self.hex_line.setCursorPosition(0)
        self.hex_line.setVisible(not reply and bool(self.model.payload))

        if self._layout_ctx is not None:
            view = build_canvas_view(
                self._tree,
                self._layout_ctx,
                self.result if self.result.resolved is not None or self.result.frame.wire else None,
                stage,
                coverage_id=self.canvas.selected_id,
                reply=reply,
            )
            self.canvas.set_view(view, stage)
            self.props_panel.top_row.setVisible(not reply)
            self.props_panel.setVisible(not reply)
            if not reply:
                self.props_panel.show_form(self._form_state(view, self._layout_ctx, reply))
        else:
            self.canvas.set_view(CanvasView((), b"", b"", "", reply), stage)

        reason_text = self.props_panel.reason.text()
        error_issues = [i for i in self.result.issues if i.level == Level.ERROR]
        if self.variant.count() and self.variant.currentData() is None:
            text = t("editor.variant_pending")
        elif error_issues:
            text = self.ctx.issue_text(error_issues[0])
        elif self.result.frame.issues:
            text = self.ctx.issue_text(self.result.frame.issues[0])
        elif self.result.issues and not self.result.digest:
            text = self.ctx.issue_text(self.result.issues[0])
        elif reason_text:
            text = reason_text
        elif reply:
            text = " · ".join(self.result.reply[:10]) or t("editor.no_reply")
        elif active:
            text = t("blocks.canvas_hint")
        else:
            text = t("blocks.empty")
        self.hint.setText(text[:300])
        clean_active = (
            active
            and not reason_text
            and not (self.variant.count() and self.variant.currentData() is None)
            and not self.result.frame.issues
            and not (self.result.issues and not self.result.digest)
            and self.canvas.byte_buffer == ""
        )
        self.hint.setVisible(not clean_active)
        lay = self.layout()
        if lay is not None:
            m = lay.contentsMargins()
            top_row = self.props_panel.top_row
            visible_count = 2 + sum(
                1 for w in (top_row, self.props_panel, self.hint) if w.isVisible()
            )
            spacing_total = lay.spacing() * max(0, visible_count - 1)
            head_min = max(
                self.title.fontMetrics().height(),
                self.stage.sizeHint().height(),
                self.direction.sizeHint().height(),
                self.hex_line.sizeHint().height() if self.hex_line.isVisible() else 0,
            )
            canvas_min = self.canvas.minimumHeight()
            top_min = top_row.sizeHint().height() if top_row.isVisible() else 0
            props_min = self.props_panel.minimumHeight() if self.props_panel.isVisible() else 0
            hint_min = self.hint.fontMetrics().height() * 2 if self.hint.isVisible() else 0
            total_min = (
                m.top()
                + m.bottom()
                + spacing_total
                + head_min
                + canvas_min
                + top_min
                + self.one_send_box.sizeHint().height()
                + props_min
                + hint_min
                + max(2, self.fontMetrics().height() // 8)
            )
            self.setMinimumHeight(total_min)
