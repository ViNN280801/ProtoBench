"""Block properties and edit scope panel directly under the block strip (UX48-49)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, cast

from protobench_frames.checksums import names as checksum_names
from protobench_frames.model.layout import MAX_FRAME
from protobench_storage.formats.aliases import ALIASES
from protobench_storage.formats.descriptors import Tree
from protobench_core.validation import Issue, issue
from protobench_ui.application.frame_blocks import can_merge, can_resize, can_split, format_hex
from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QAction, QFontDatabase
from PySide6.QtWidgets import (
    QComboBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMenu,
    QSizePolicy,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from protobench_ui.presentation.context import UiContext
from protobench_ui.presentation.protocol.crc_picker import CrcButton
from protobench_ui.presentation.viewmodels.frame_blocks import BlockCell

ADD_KINDS = ("const", "field", "raw", "length", "checksum", "code", "payload")
HEX_KINDS = ("const", "raw", "field", "address")


@dataclass(frozen=True, slots=True)
class BlockFormState:
    cell: BlockCell | None
    block: Tree
    slot_ids: tuple[str, ...]
    kinds: tuple[str, ...]
    allowed_scopes: tuple[str, ...]
    scope: str
    detached: bool
    can_reset: bool
    next_block: Tree | None
    adjacent: bool
    can_detach: bool
    read_only: bool
    reset_reason: str = ""
    to_raw_reason: str = ""


def _row(parent: QWidget) -> tuple[QWidget, QHBoxLayout]:
    box = QWidget(parent)
    layout = QHBoxLayout(box)
    layout.setContentsMargins(0, 0, 0, 0)
    layout.setSpacing(max(3, box.fontMetrics().height() // 4))
    return box, layout


def _fill_combo(combo: QComboBox, items: list[tuple[str, Any]], current: Any) -> None:
    combo.blockSignals(True)
    combo.clear()
    for text, data in items:
        combo.addItem(text, data)
    index = combo.findData(current)
    combo.setCurrentIndex(index if index >= 0 else 0)
    combo.blockSignals(False)


class BlockProperties(QWidget):
    scopeChanged = Signal(str)
    addRequested = Signal(str)
    actionRequested = Signal(str)
    hexCommitted = Signal(str, str)
    valueCommitted = Signal(str, str)
    propCommitted = Signal(str, str, object)
    rangeCommitted = Signal(str, str, str)
    feedbackChanged = Signal()

    def __init__(self, ctx: UiContext, parent: QWidget) -> None:
        super().__init__(parent)
        self.ctx = ctx
        self.setObjectName("block_properties")
        self._syncing = True
        self._cell: BlockCell | None = None
        self._block: Tree = {}
        self._scope = "command"
        self._allowed: tuple[str, ...] = ("protocol", "group", "command")
        self._error_issue: Issue | None = None
        self._split_reason = ""
        self._merge_reason = ""
        self._resize_reason = ""
        self._reset_reason = ""
        self._to_raw_reason = ""
        self._notice_key = ""
        self._hex_initial = ""
        self._range_from = ""
        self._range_to = ""
        self._read_only = False

        self.top_row, top = _row(self)
        self.scope_label = QLabel(self.top_row)
        self.scope_combo = QComboBox(self.top_row)
        self.scope_combo.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon
        )
        self.scope_combo.setMinimumContentsLength(10)
        self.pointer = QLabel(self.top_row)
        self.pointer.setProperty("role", "muted")
        self.pointer.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Preferred)
        top.addWidget(self.scope_label)
        top.addWidget(self.scope_combo)
        top.addWidget(self.pointer)

        self.add_btn = QToolButton(self.top_row)
        self.add_btn.setAutoRaise(True)
        self.add_menu = QMenu(self.add_btn)
        self.add_btn.setMenu(self.add_menu)
        self.add_btn.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self.kind_actions: dict[str, QAction] = {}
        for kind in ADD_KINDS:
            action = QAction(self.add_menu)
            self.add_menu.addAction(action)
            action.triggered.connect(lambda _checked=False, k=kind: self.addRequested.emit(k))
            self.kind_actions[kind] = action
        top.addWidget(self.add_btn)

        self.split_btn = self._tool("block-split", top)
        self.merge_btn = self._tool("block-merge", top)
        self.to_raw_btn = self._tool("byte-rule", top)
        self.reset_btn = self._tool("profile-reset", top)
        self.detach_btn = self._tool("export-data", top)
        self.remove_btn = self._tool("block-remove", top)
        top.addStretch(1)

        self.hex_row, hex_lay = _row(self)
        self.hex_label = QLabel(self.hex_row)
        self.hex_line = QLineEdit(self.hex_row)
        self.hex_line.setMaxLength(MAX_FRAME * 4 + 16)
        self.hex_line.setFont(QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont))
        hex_lay.addWidget(self.hex_label)
        hex_lay.addWidget(self.hex_line, 1)

        self.range_row, range_lay = _row(self)
        self.from_label = QLabel(self.range_row)
        self.from_combo = QComboBox(self.range_row)
        self.to_label = QLabel(self.range_row)
        self.to_combo = QComboBox(self.range_row)
        for combo_w in (self.from_combo, self.to_combo):
            combo_w.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToContents)
            combo_w.setMinimumContentsLength(4)
        range_lay.addWidget(self.from_label)
        range_lay.addWidget(self.from_combo)
        range_lay.addWidget(self.to_label)
        range_lay.addWidget(self.to_combo)
        range_lay.addStretch(1)

        self.field_extra_row, field_lay = _row(self)
        self.value_label = QLabel(self.field_extra_row)
        self.value_line = QLineEdit(self.field_extra_row)
        self.value_line.setMaxLength(4096)
        self.order_label = QLabel(self.field_extra_row)
        self.order_combo = QComboBox(self.field_extra_row)
        self.order_combo.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon
        )
        self.order_combo.setMinimumContentsLength(8)
        field_lay.addWidget(self.value_label)
        field_lay.addWidget(self.value_line, 1)
        field_lay.addWidget(self.order_label)
        field_lay.addWidget(self.order_combo)

        self.length_extra_row, len_lay = _row(self)
        self.size_label = QLabel(self.length_extra_row)
        self.size_combo = QComboBox(self.length_extra_row)
        for size in (1, 2, 4):
            self.size_combo.addItem(str(size), size)
        self.size_combo.setMinimumContentsLength(2)
        len_lay.addWidget(self.size_label)
        len_lay.addWidget(self.size_combo)
        len_lay.addStretch(1)

        self.checksum_extra_row, crc_lay = _row(self)
        self.algorithm_label = QLabel(self.checksum_extra_row)
        self.algorithm_combo = QComboBox(self.checksum_extra_row)
        for algo_name in checksum_names():
            self.algorithm_combo.addItem(algo_name, algo_name)
        self._base_algo_count = self.algorithm_combo.count()
        self.algorithm_combo.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.crc_button = CrcButton(ctx, self.algorithm_combo, self.checksum_extra_row)
        self.form_label = QLabel(self.checksum_extra_row)
        self.form_combo = QComboBox(self.checksum_extra_row)
        self.form_combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToContents)
        self.form_combo.setMinimumContentsLength(10)
        crc_lay.addWidget(self.algorithm_label)
        crc_lay.addWidget(self.algorithm_combo, 1)
        crc_lay.addWidget(self.crc_button)
        crc_lay.addWidget(self.form_label)
        crc_lay.addWidget(self.form_combo)

        self.reason = QLabel(self)
        self.reason.setProperty("role", "muted")
        self.reason.setWordWrap(True)
        self.reason.setTextFormat(Qt.TextFormat.PlainText)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(max(2, self.fontMetrics().height() // 6))
        for w in (
            self.top_row,
            self.hex_row,
            self.range_row,
            self.field_extra_row,
            self.length_extra_row,
            self.checksum_extra_row,
        ):
            outer.addWidget(w)
        outer.addWidget(self.reason)
        self._outer = outer

        self.scope_combo.activated.connect(self._scope_activated)
        self.split_btn.clicked.connect(lambda: self.actionRequested.emit("split"))
        self.merge_btn.clicked.connect(lambda: self.actionRequested.emit("merge"))
        self.to_raw_btn.clicked.connect(lambda: self.actionRequested.emit("to_raw"))
        self.reset_btn.clicked.connect(lambda: self.actionRequested.emit("reset"))
        self.detach_btn.clicked.connect(lambda: self.actionRequested.emit("detach"))
        self.remove_btn.clicked.connect(lambda: self.actionRequested.emit("remove"))
        self.hex_line.editingFinished.connect(self._commit_hex)
        self.value_line.editingFinished.connect(self._commit_value)
        self.from_combo.activated.connect(self._commit_range)
        self.to_combo.activated.connect(self._commit_range)
        self.order_combo.activated.connect(self._order_chosen)
        self.size_combo.activated.connect(self._size_chosen)
        self.algorithm_combo.activated.connect(self._algo_chosen)
        self.crc_button.chosen.connect(self._algo_chosen)
        self.form_combo.activated.connect(self._form_chosen)

        self._syncing = False
        self.retranslate()
        self._hide_rows()

    def _tool(self, icon: str, layout: QHBoxLayout) -> QToolButton:
        button = QToolButton(self.top_row)
        button.setAutoRaise(True)
        button.setIcon(self.ctx.icons.icon(icon))
        button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonIconOnly)
        layout.addWidget(button)
        return button

    def retranslate(self) -> None:
        t = self.ctx.t
        self.scope_label.setText(t("blocks.scope.label"))
        self.scope_label.setBuddy(self.scope_combo)
        self.hex_label.setText(t("blocks.field.hex"))
        self.hex_label.setBuddy(self.hex_line)
        self.from_label.setText(t("blocks.field.from"))
        self.to_label.setText(t("blocks.field.to"))
        self.value_label.setText(t("blocks.field.value"))
        self.value_label.setBuddy(self.value_line)
        self.order_label.setText(t("editor.byte_order"))
        self.size_label.setText(t("editor.length"))
        self.algorithm_label.setText(t("blocks.field.algorithm"))
        self.crc_button.retranslate()
        self.form_label.setText(t("blocks.field.form"))

        current_scope = self.scope_combo.currentData()
        _fill_combo(
            self.scope_combo,
            [(t("blocks.scope." + s), s) for s in self._allowed],
            current_scope if current_scope is not None else self._scope,
        )
        current_order = self.order_combo.currentData()
        _fill_combo(
            self.order_combo,
            [
                (t("editor.default"), None),
                (t("blocks.order.big"), "big"),
                (t("blocks.order.little"), "little"),
            ],
            current_order,
        )
        current_form = self.form_combo.currentData()
        _fill_combo(
            self.form_combo,
            [
                (t("blocks.form.binary"), "binary"),
                (t("blocks.form.hex_upper"), "hex_upper"),
                (t("blocks.form.hex_lower"), "hex_lower"),
            ],
            current_form if current_form is not None else "binary",
        )

        labels = {
            "add_btn": "blocks.action.add",
            "split_btn": "blocks.action.split",
            "merge_btn": "blocks.action.merge",
            "to_raw_btn": "blocks.action.to_raw",
            "reset_btn": "blocks.action.reset",
            "detach_btn": "blocks.action.detach",
            "remove_btn": "blocks.action.remove",
        }
        for attr, key in labels.items():
            button = getattr(self, attr)
            button.setText(t(key))
            button.setAccessibleName(t(key))
            if attr != "add_btn" or not button.toolTip():
                button.setToolTip(t(key))
        self.add_btn.setToolTip(t("blocks.action.add"))
        for kind, action in self.kind_actions.items():
            text = f"{t('blocks.action.add')}: {t('blocks.kind.' + kind)}"
            action.setText(text)
            action.setToolTip(text)
        self.hex_line.setAccessibleName(t("blocks.field.hex"))
        self.value_line.setAccessibleName(t("blocks.field.value"))
        self.from_combo.setAccessibleName(t("blocks.field.from"))
        self.to_combo.setAccessibleName(t("blocks.field.to"))
        self.order_combo.setAccessibleName(t("editor.byte_order"))
        self.size_combo.setAccessibleName(t("editor.length"))
        self.algorithm_combo.setAccessibleName(t("blocks.field.algorithm"))
        self.form_combo.setAccessibleName(t("blocks.field.form"))
        self._render_state()

    def set_error(self, issue: Issue | None) -> None:
        self._error_issue = issue
        self._update_reason()
        self.feedbackChanged.emit()

    def clear_error(self) -> None:
        self._error_issue = None
        self._notice_key = ""
        self._update_reason()
        self.feedbackChanged.emit()

    def set_notice(self, key: str) -> None:
        self._notice_key = key
        self._update_reason()
        self.feedbackChanged.emit()

    def clear_notice(self) -> None:
        if self._notice_key:
            self._notice_key = ""
            self._update_reason()
            self.feedbackChanged.emit()

    def _scope_activated(self, index: int) -> None:
        data = self.scope_combo.itemData(index)
        if isinstance(data, str) and not self._syncing:
            self._scope = data
            self.scopeChanged.emit(data)

    def _commit_hex(self) -> None:
        if (
            not self._syncing
            and self._cell is not None
            and self._cell.kind in HEX_KINDS
            and self.hex_line.text() != self._hex_initial
        ):
            self._hex_initial = self.hex_line.text()
            self.hexCommitted.emit(self._cell.id, self.hex_line.text())

    def _commit_value(self) -> None:
        if not self._syncing and self._cell is not None and self._cell.kind in ("field", "address"):
            self.valueCommitted.emit(self._cell.id, self.value_line.text())

    def _order_chosen(self, _index: int) -> None:
        self._commit_prop("byte_order", self.order_combo.currentData())

    def _size_chosen(self, _index: int) -> None:
        self._commit_prop("size", self.size_combo.currentData())

    def _algo_chosen(self, index: int) -> None:
        data = self.algorithm_combo.itemData(index)
        self._commit_prop(
            "algorithm",
            data if data is not None else self.algorithm_combo.itemText(index),
        )

    def _form_chosen(self, _index: int) -> None:
        self._commit_prop("form", self.form_combo.currentData())

    def _commit_prop(self, prop: str, value: Any) -> None:
        if not self._syncing and self._cell is not None:
            self.propCommitted.emit(self._cell.id, prop, value)

    def _commit_range(self, _index: int = 0) -> None:
        if self._syncing or self._cell is None:
            return
        f_id, t_id = self.from_combo.currentData(), self.to_combo.currentData()
        if not isinstance(f_id, str) or not isinstance(t_id, str):
            return
        ids = [self.from_combo.itemData(i) for i in range(self.from_combo.count())]
        if f_id not in ids or t_id not in ids:
            return
        if ids.index(f_id) > ids.index(t_id):
            self._syncing = True
            try:
                f_index = self.from_combo.findData(self._range_from)
                t_index = self.to_combo.findData(self._range_to)
                if f_index >= 0:
                    self.from_combo.setCurrentIndex(f_index)
                if t_index >= 0:
                    self.to_combo.setCurrentIndex(t_index)
            finally:
                self._syncing = False
            self.set_error(issue("frame.error.range", self._cell.id))
            return
        if (f_id, t_id) != (self._range_from, self._range_to):
            self.rangeCommitted.emit(self._cell.id, f_id, t_id)

    def _hide_rows(self) -> None:
        for w in (
            self.hex_row,
            self.range_row,
            self.field_extra_row,
            self.length_extra_row,
            self.checksum_extra_row,
        ):
            w.setVisible(False)

    def show_form(self, state: BlockFormState) -> None:
        self._syncing = True
        try:
            self._cell = state.cell
            self._block = state.block
            self._scope = state.scope
            if state.allowed_scopes != self._allowed:
                self._allowed = state.allowed_scopes
                _fill_combo(
                    self.scope_combo,
                    [(self.ctx.t("blocks.scope." + s), s) for s in self._allowed],
                    state.scope,
                )
            index = self.scope_combo.findData(state.scope)
            self.scope_combo.setCurrentIndex(max(0, index))
            self.scope_combo.setEnabled(not state.read_only and len(state.allowed_scopes) > 1)

            read_only = state.read_only
            editable = read_only is False and state.cell is not None
            self._hide_rows()
            self.pointer.setVisible(state.cell is not None)
            if state.cell is None:
                self.pointer.setText("")
                for btn in (
                    self.split_btn,
                    self.merge_btn,
                    self.to_raw_btn,
                    self.reset_btn,
                    self.detach_btn,
                    self.remove_btn,
                ):
                    btn.setEnabled(False)
                self.add_btn.setEnabled(not read_only)
                self._render_state()
                return

            cell = state.cell
            container = "payload" if cell.is_payload_child else "layout"
            block = state.block
            split_reason = can_split(block, container, state.scope)
            merge_reason = can_merge(
                block, state.next_block, container, state.scope, state.adjacent
            )
            resize_reason = can_resize(block, container, state.scope)
            self._split_reason = split_reason
            self._merge_reason = merge_reason
            self._resize_reason = resize_reason
            self._reset_reason = state.reset_reason
            self._to_raw_reason = state.to_raw_reason

            self.add_btn.setEnabled(not read_only)
            self.kind_actions["code"].setEnabled(not read_only and "code" not in state.kinds)
            self.kind_actions["payload"].setEnabled(not read_only and "payload" not in state.kinds)
            self.split_btn.setEnabled(editable and not split_reason)
            self.merge_btn.setEnabled(editable and not merge_reason)
            self.to_raw_btn.setEnabled(editable and not self._to_raw_reason)
            self.reset_btn.setEnabled(editable and state.can_reset)
            self.detach_btn.setEnabled(editable and state.can_detach)
            self._read_only = read_only
            self.remove_btn.setEnabled(
                editable and not (cell.is_payload_child and state.scope != "command")
            )
            self._set_reason_tooltips()

            self.pointer.setText(cell.id[:18])
            self.pointer.setToolTip(cell.id)
            self.hex_row.setVisible(cell.kind in HEX_KINDS)
            self.range_row.setVisible(cell.kind in ("length", "checksum"))
            self.field_extra_row.setVisible(cell.kind in ("field", "address"))
            self.length_extra_row.setVisible(cell.kind == "length")
            self.checksum_extra_row.setVisible(cell.kind == "checksum")
            self._hex_initial = format_hex(cell.logical)
            self.hex_line.setText(self._hex_initial)
            self.hex_line.setToolTip(self.ctx.t("blocks.field.hex_tip"))
            self.hex_line.setEnabled(editable)

            raw_span = block.get("range")
            span: Tree = cast(Tree, raw_span) if isinstance(raw_span, dict) else {}
            f_id = span.get("from")
            t_id = span.get("to")
            self._range_from = str(f_id) if isinstance(f_id, str) else ""
            self._range_to = str(t_id) if isinstance(t_id, str) else ""
            _fill_combo(self.from_combo, [(s, s) for s in state.slot_ids], f_id)
            _fill_combo(self.to_combo, [(s, s) for s in state.slot_ids], t_id)
            self.from_combo.setEnabled(editable)
            self.to_combo.setEnabled(editable)

            _fill_combo(self.order_combo, self._order_combo_items(), block.get("byte_order"))
            self.value_line.setText(self._value_text(block))
            self.value_line.setEnabled(editable)
            self.order_combo.setEnabled(editable)

            s_index = self.size_combo.findData(block.get("size", 1))
            self.size_combo.setCurrentIndex(max(0, s_index))
            self.size_combo.setEnabled(editable)
            self._select_algorithm(block.get("algorithm", ""))
            self.algorithm_combo.setEnabled(editable)
            self.crc_button.setEnabled(editable)
            f_index = self.form_combo.findData(block.get("form", "binary"))
            self.form_combo.setCurrentIndex(max(0, f_index))
            self.form_combo.setEnabled(editable)
        finally:
            self._syncing = False
        self._render_state()

    def _custom_crc_text(self, params: Tree) -> str:
        return self.ctx.t(
            "blocks.algo.custom",
            width=params.get("width", 0),
            poly=f"{params.get('poly', 0):X}",
            init=f"{params.get('init', 0):X}",
            xorout=f"{params.get('xorout', 0):X}",
        )

    def _select_algorithm(self, algorithm: Any) -> None:
        while self.algorithm_combo.count() > self._base_algo_count:
            self.algorithm_combo.removeItem(self.algorithm_combo.count() - 1)
        if isinstance(algorithm, str):
            canonical = ALIASES.get(algorithm, algorithm)
            index = self.algorithm_combo.findData(canonical)
            if index < 0:
                self.algorithm_combo.addItem(algorithm, canonical)
                index = self.algorithm_combo.count() - 1
            self.algorithm_combo.setCurrentIndex(index)
        elif isinstance(algorithm, dict):
            params = cast(Tree, algorithm)
            label = self._custom_crc_text(params)
            self.algorithm_combo.addItem(label, params)
            self.algorithm_combo.setCurrentIndex(self.algorithm_combo.count() - 1)
        else:
            self.algorithm_combo.setCurrentIndex(0)

    @staticmethod
    def _value_text(block: Tree) -> str:
        value = block.get("value")
        if value is not None:
            return value if isinstance(value, str) else str(value)
        if block.get("param") is not None:
            return str(block["param"])
        return str(block.get("expr") or "")

    def _order_combo_items(self) -> list[tuple[str, Any]]:
        t = self.ctx.t
        return [
            (t("editor.default"), None),
            (t("blocks.order.big"), "big"),
            (t("blocks.order.little"), "little"),
        ]

    def _set_reason_tooltips(self) -> None:
        t = self.ctx.t
        pairs = (
            (self.split_btn, "blocks.action.split", self._split_reason),
            (self.merge_btn, "blocks.action.merge", self._merge_reason),
            (self.to_raw_btn, "blocks.action.to_raw", self._to_raw_reason),
            (self.reset_btn, "blocks.action.reset", self._reset_reason),
            (self.detach_btn, "blocks.action.detach", ""),
            (self.remove_btn, "blocks.action.remove", ""),
        )
        for button, key, reason in pairs:
            label = t(key)
            button.setToolTip(label + (f" · {t(reason)}" if reason else ""))
            button.setAccessibleName(label)

    def _render_state(self) -> None:
        if self._cell is not None:
            self._set_reason_tooltips()
        self._update_reason()

    def _update_reason(self) -> None:
        t = self.ctx.t
        if self._error_issue is not None:
            text = self.ctx.issue_text(self._error_issue)
        elif self._notice_key:
            text = t(self._notice_key)
        elif (
            self._cell is not None
            and self._cell.kind in ("field", "address")
            and not self._read_only
            and self._split_reason
        ):
            text = t(self._split_reason)
        else:
            text = ""
        self.reason.setText(text)
        self.reason.setVisible(False)
        self.setMinimumHeight(max(0, self._outer.sizeHint().height()))
