"""Scope-sensitive properties. Advanced records use the same grammar as interchange."""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QResizeEvent
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from protobench_ui.application.protocol_editor import Checked, Draft, Row, read
from protobench_ui.application.frame_blocks import ByteRuleRow, byte_rule_rows, context_for
from protobench_ui.application.request_template import append_template
from protobench_frames import checksums
from protobench_storage.formats.descriptors import Tree
from protobench_storage.formats.document import FormatError
from protobench_ui.presentation.connection.profile_tools import file_task
from protobench_ui.presentation.context import UiContext
from protobench_ui.presentation.protocol.crc_picker import CrcButton
from protobench_ui.presentation.protocol.table import TIMES, parse, path

type Change = Callable[[Row, str, Any], None]
GENERAL = ("name", "description", "version", "author", "device")
SETTINGS = ("byte_order", "encoding", *TIMES)
ADVANCED = {
    "layout": ("defaults.layout.blocks", "[Block]"),
    "variants": ("variants", "[Variant]"),
    "channels": ("channels", "[Hint]"),
    "tables": ("tables", "[Table]"),
    "link": ("link", "Link"),
    "keepalive": ("keepalive", "Keepalive"),
    "params": ("params", "[Parameter]"),
    "payload": ("payload", "[Block]"),
    "example": ("example", "{scalar}"),
    "response": ("response", "Response"),
    "overrides": ("overrides", "Overrides"),
    "receive": ("defaults.receive", "Receive"),
    "escaping": ("defaults.escaping", "Escaping"),
    "rules": ("defaults.rules", "[Rule]"),
}


def prop_path(row: Row, key: str) -> str:
    if key in ("encoding", "byte_order") and row.section:
        return "overrides.settings." + key
    return path(row, key)


def invalid(widget: QWidget, state: bool) -> None:
    if widget.property("invalid") != state:
        widget.setProperty("invalid", state)
        widget.style().unpolish(widget)
        widget.style().polish(widget)


class EditDialog(QDialog):
    def __init__(self, parent: QWidget, ctx: UiContext, title: str):
        super().__init__(parent)
        self.ctx = ctx
        self.setWindowTitle(ctx.t("editor." + title))
        self.body = QVBoxLayout(self)
        self.error = QLabel(self)
        self.error.setTextFormat(Qt.TextFormat.PlainText)
        self.error.setWordWrap(True)
        self.error.setProperty("role", "danger")
        self.body.addWidget(self.error)
        buttons = QHBoxLayout()
        buttons.addStretch()
        self.ok = QPushButton(ctx.t("common.ok"), self)
        self.ok.setProperty("role", "send")
        self.ok.clicked.connect(self.accept)
        buttons.addWidget(self.ok)
        self.cancel = QPushButton(ctx.t("common.cancel"), self)
        self.cancel.clicked.connect(self.reject)
        buttons.addWidget(self.cancel)
        self.body.addLayout(buttons)


def plain_text(editor: QPlainTextEdit) -> str:
    # toPlainText also folds non-breaking spaces. Only undo Qt paragraph delimiters.
    return editor.document().toRawText().replace("\u2029", "\n")


class Structured(EditDialog):
    def __init__(self, parent: QWidget, ctx: UiContext, key: str, value: Any):
        super().__init__(parent, ctx, key)
        self.key = key
        self.shape = ADVANCED[key][1]
        self.value: Any = value
        self.text = QPlainTextEdit(self)
        self.text.setTabChangesFocus(True)
        self.text.setAccessibleName(self.windowTitle())
        if value is not None:
            formatted = json.dumps(value, ensure_ascii=False, indent=2)
            for char in ("\u00a0", "\u2028", "\u2029", "\ufdd0", "\ufdd1"):
                formatted = formatted.replace(char, f"\\u{ord(char):04x}")
            self.text.setPlainText(formatted)
        self.initial = plain_text(self.text)
        hint = QLabel(ctx.t("editor.json", shape=self.shape), self)
        hint.setWordWrap(True)
        self.body.insertWidget(0, hint)
        self.body.insertWidget(1, self.text, 1)
        self.resize(self.fontMetrics().averageCharWidth() * 72, self.fontMetrics().height() * 24)

    def accept(self) -> None:
        raw = plain_text(self.text).strip(" \r\n\t")
        try:
            if raw:
                self.value = file_task(lambda: self.ctx.protocol_files().parse(raw, self.shape))
            else:
                self.value = list[Tree]() if self.key == "layout" else None
        except FormatError as exc:
            self.error.setText(
                self.ctx.t(
                    "editor.position",
                    message=self.ctx.issue_text(exc.problem),
                    line=exc.problem.line or 1,
                    path=exc.problem.path,
                )
            )
            invalid(self.text, True)
            return
        super().accept()


class Template(EditDialog):
    def __init__(self, parent: QWidget, ctx: UiContext, draft: Draft, row: Row):
        super().__init__(parent, ctx, "template")
        self.draft = draft
        self.row = row
        self.kind = QComboBox(self)
        self.kind.addItems([ctx.t("editor.hex_template"), ctx.t("editor.text_template")])
        self.input = QPlainTextEdit(self)
        self.input.setAccessibleName(self.windowTitle())
        self.input.setTabChangesFocus(True)
        hint = QLabel(ctx.t("editor.template_hint"), self)
        hint.setWordWrap(True)
        self.body.insertWidget(0, hint)
        self.body.insertWidget(1, self.kind)
        self.body.insertWidget(2, self.input, 1)
        self.input.setFocus()

    def accept(self) -> None:
        try:
            value = plain_text(self.input)
            text = self.kind.currentIndex() == 1
            self.draft = file_task(lambda: append_template(self.draft, self.row, value, text))
        except ValueError:
            self.error.setText(self.ctx.t("editor.template_invalid"))
            return
        super().accept()


class Framing(EditDialog):
    """Simple editor only for the standard layout. Other layouts stay intact."""

    def __init__(self, parent: QWidget, ctx: UiContext, blocks: list[Tree]):
        super().__init__(parent, ctx, "framing")
        form = QFormLayout()
        self.body.insertLayout(0, form)
        self.prefix = QLineEdit(self)
        self.suffix = QLineEdit(self)
        for line in (self.prefix, self.suffix):
            line.setMaxLength(1048576)
        self.length = QComboBox(self)
        self.length.addItems([ctx.t("editor.none"), "1", "2", "4"])
        checksum = QHBoxLayout()
        self.algorithm = QComboBox(self)
        self.algorithm.addItems([ctx.t("editor.none"), *checksums.names()])
        self.crc_button = CrcButton(ctx, self.algorithm, self)
        checksum.addWidget(self.algorithm, 1)
        checksum.addWidget(self.crc_button)
        form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)
        self.labels: dict[str, QLabel] = {}
        for key, widget in (
            ("prefix", self.prefix),
            ("length", self.length),
            ("checksum", self.algorithm),
            ("suffix", self.suffix),
        ):
            label = self.labels[key] = QLabel(self)
            label.setBuddy(widget)
            if widget is self.algorithm:
                form.addRow(label, checksum)
            else:
                form.addRow(label, widget)
        self.hint = QLabel(self)
        self.hint.setWordWrap(True)
        form.addRow(self.hint)
        for block in blocks:
            key = block["id"]
            if (
                key in ("prefix", "suffix")
                and block["kind"] == "const"
                and isinstance(block.get("bytes"), str)
            ):
                (self.prefix if key == "prefix" else self.suffix).setText(block.get("bytes", ""))
            elif key == "length" and block["kind"] == "length":
                self.length.setCurrentText(str(block.get("size", "")))
            elif key == "checksum" and block["kind"] == "checksum":
                self.algorithm.setCurrentText(str(block.get("algorithm", "")))
        if self.blocks() != blocks:
            self.ok.setDisabled(True)
            self.crc_button.setDisabled(True)
        self.retranslate()
        self.destroyed.connect(ctx.translator.subscribe(lambda _: self.retranslate()))

    def retranslate(self) -> None:
        t = self.ctx.t
        self.setWindowTitle(t("editor.framing"))
        for key, label in self.labels.items():
            label.setText(t("editor." + key))
        for combo in (self.algorithm, self.length):
            combo.setItemText(0, t("editor.none"))
        self.crc_button.retranslate()
        self.hint.setText(t("editor.coverage"))
        self.ok.setText(t("common.ok"))
        self.cancel.setText(t("common.cancel"))
        if not self.ok.isEnabled():
            self.error.setText(t("editor.custom"))

    def blocks(self) -> list[Tree]:
        result: list[Tree] = []
        if self.prefix.text():
            result.append(
                {"id": "prefix", "kind": "const", "bytes": parse("request", self.prefix.text())}
            )
        result.append({"id": "code", "kind": "code"})
        if self.length.currentIndex():
            result.append(
                {
                    "id": "length",
                    "kind": "length",
                    "size": int(self.length.currentText()),
                    "range": {"from": "data", "to": "data"},
                }
            )
        result.append({"id": "data", "kind": "payload"})
        if self.algorithm.currentIndex():
            result.append(
                {
                    "id": "checksum",
                    "kind": "checksum",
                    "algorithm": self.algorithm.currentText(),
                    "range": {"from": "code", "to": "data"},
                }
            )
        if self.suffix.text():
            result.append(
                {"id": "suffix", "kind": "const", "bytes": parse("request", self.suffix.text())}
            )
        return result


class Properties(QScrollArea):
    create_profile = Signal()
    rule_remove_requested = Signal(str)
    template_requested = Signal()

    def __init__(self, ctx: UiContext, change: Change, parent: QWidget):
        super().__init__(parent)
        self.ctx = ctx
        self.change = change
        self.row = Row()
        self.setWidgetResizable(True)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.inside = QWidget()
        self.setWidget(self.inside)
        self.form = QFormLayout(self.inside)
        self.form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)
        self.form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        self.error = QLabel(self.inside)
        self.error.setWordWrap(True)
        self.error.setTextFormat(Qt.TextFormat.PlainText)
        self.error.setProperty("role", "danger")
        self.form.addRow(self.error)
        self.inputs: dict[str, QLineEdit] = {}
        self.reverts: dict[str, QToolButton] = {}
        self.labels: dict[str, QLabel] = {}
        self.fields: dict[str, QWidget] = {}
        self.identity = QLineEdit(self)
        self.identity.setReadOnly(True)
        self.group = QComboBox(self)
        self.group.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon
        )
        self.group.activated.connect(self._group)
        for key in (
            "framing",
            "name",
            "request",
            "group",
            "description",
            "template",
            "params",
            "payload",
            "example",
            "response",
            *SETTINGS,
            "id",
            "version",
            "device",
            "author",
            *ADVANCED,
            "profile",
        ):
            if key not in self.fields:
                self._field(key)
        self.overrides = QListWidget(parent)
        self.overrides.itemActivated.connect(self._revert)
        self.rules_box = QWidget(self.inside)
        rules_lay = QVBoxLayout(self.rules_box)
        self.rules_title = QLabel(self.rules_box)
        self.rules_list = QListWidget(self.rules_box)
        self.remove_rule_btn = QPushButton(self.rules_box)
        self.remove_rule_btn.clicked.connect(self._remove_selected_rule)
        self.rules_list.itemSelectionChanged.connect(self._update_rule_button)
        rules_lay.addWidget(self.rules_title)
        rules_lay.addWidget(self.rules_list)
        rules_lay.addWidget(self.remove_rule_btn)
        self.form.addRow(self.rules_box)
        self._draft: Draft | None = None
        self._checked: Checked | None = None
        self._variant: str | None = None
        self._rule_rows: tuple[ByteRuleRow, ...] = ()
        self.retranslate()

    def resizeEvent(self, event: QResizeEvent) -> None:  # noqa: N802
        super().resizeEvent(event)
        policy = QFormLayout.RowWrapPolicy
        self.form.setRowWrapPolicy(
            policy.WrapAllRows
            if event.size().width() < self.fontMetrics().averageCharWidth() * 36
            else policy.WrapLongRows
        )

    def _field(self, key: str) -> None:
        widget: QWidget
        if key in ("id", "group"):
            widget = self.identity if key == "id" else self.group
        elif key in ADVANCED or key in ("framing", "profile", "template"):
            button = QPushButton(self.inside)
            button.clicked.connect(lambda: self._edit(key))
            widget = button
        else:
            widget = QWidget(self.inside)
            line = QLineEdit(widget)
            line.setMaxLength(1048576)
            self.inputs[key] = line
            line.editingFinished.connect(lambda: self._commit(key))
            box = QHBoxLayout(widget)
            box.setContentsMargins(0, 0, 0, 0)
            box.addWidget(line)
            if key in SETTINGS:
                undo = QToolButton(widget)
                undo.clicked.connect(lambda: self.change(self.row, prop_path(self.row, key), None))
                box.addWidget(undo)
                self.reverts[key] = undo
        widget.setObjectName("property_" + key)
        self.fields[key] = widget
        if isinstance(widget, QPushButton):
            self.form.addRow(widget)
        else:
            label = QLabel(self.inside)
            label.setBuddy(self.inputs.get(key, widget))
            self.labels[key] = label
            self.form.addRow(label, widget)

    def _group(self) -> None:
        self.change(self.row, "group", self.group.currentData() or None)

    def commit_pending(self) -> None:
        for key, widget in self.inputs.items():
            if widget.isModified() and not self.fields[key].isHidden():
                self._commit(key)

    def _commit(self, key: str) -> None:
        line = self.inputs[key]
        if line.isModified():
            line.setModified(False)
            self.change(self.row, prop_path(self.row, key), parse(key, line.text()))

    def _edit(self, key: str) -> None:
        if key == "template":
            self.template_requested.emit()
            return
        if key == "profile":
            self.create_profile.emit()
            return
        if key == "framing":
            layout = ADVANCED["layout"][0]
            framing = Framing(self, self.ctx, read(self.record, layout))
            if framing.exec():
                self.change(self.row, layout, framing.blocks())
            framing.deleteLater()
            return
        field = ADVANCED[key][0]
        dialog = Structured(self, self.ctx, key, read(self.record, field))
        if dialog.exec() and plain_text(dialog.text) != dialog.initial:
            self.change(self.row, field, dialog.value)
        dialog.deleteLater()

    def _revert(self) -> None:
        item = self.overrides.currentItem()
        if item and item.data(Qt.ItemDataRole.UserRole):
            self.change(self.row, item.data(Qt.ItemDataRole.UserRole), None)

    def retranslate(self) -> None:
        t = self.ctx.t
        for key, widget in self.fields.items():
            label = self.ctx.t("editor." + key)
            if isinstance(widget, QPushButton):
                widget.setText(label)
                if key == "framing":
                    widget.setIcon(self.ctx.icons.icon("bt-checksum"))
            else:
                self.labels[key].setText(label)
                self.inputs.get(key, widget).setAccessibleName(label)
        self.rules_title.setText(t("blocks.rule.title"))
        self.remove_rule_btn.setText(t("blocks.rule.remove"))
        self.remove_rule_btn.setIcon(self.ctx.icons.icon("delete"))
        self.remove_rule_btn.setAccessibleName(t("blocks.rule.remove"))
        self._render_rules()
        for undo in self.reverts.values():
            undo.setIcon(self.ctx.icons.icon("undo"))
            undo.setToolTip(self.ctx.t("editor.revert"))
            undo.setAccessibleName(undo.toolTip())

    def _setting(self, key: str, draft: Draft, variant: str | None, value: Any) -> None:
        line = self.inputs[key]
        source = self.ctx.t("editor.base")
        inherited = None
        if self.row.section:
            leaf = prop_path(self.row, key).removeprefix("overrides.settings.")
            inherited, owner = draft.inherited(self.row, leaf, variant)
            if owner != "protocol":
                source = owner
        if inherited is None:
            inherited = {"encoding": "ascii", "byte_order": "big"}.get(key, "")
        line.setPlaceholderText(
            self.ctx.t("editor.source", value=inherited, source=source)
            if inherited != ""
            else self.ctx.t("editor.default")
        )
        line.setToolTip(line.placeholderText())
        self.reverts[key].setVisible(value is not None)
        font = line.font()
        font.setBold(value is not None and bool(self.row.section))
        line.setFont(font)

    def show_row(
        self, draft: Draft, row: Row, variant: str | None, checked: Checked | None = None
    ) -> None:
        self.row = row
        self.error.clear()
        self.error.hide()
        self.record = draft.record(row)
        active = {"name", "description", "id", *SETTINGS}
        if not row.section:
            active.update(
                (
                    "version",
                    "device",
                    "author",
                    "framing",
                    "layout",
                    "receive",
                    "escaping",
                    "channels",
                    "variants",
                    "rules",
                    "tables",
                    "link",
                    "keepalive",
                )
            )
            if draft.items("channels"):
                active.add("profile")
        else:
            active.add("overrides")
            if row.section == "commands":
                active.update(
                    ("group", "request", "template", "params", "payload", "response", "example")
                )
        for key, widget in self.fields.items():
            self.form.setRowVisible(widget, key in active)
        self.identity.setText(row.key or self.record["protocol"]["id"])
        for key, line in self.inputs.items():
            if key not in active:
                continue
            value = read(self.record, prop_path(row, key))
            line.setText("" if value is None else str(value))
            invalid(line, False)
            if key in SETTINGS:
                self._setting(key, draft, variant, value)
        self.group.clear()
        self.group.addItem(self.ctx.t("editor.none"), "")
        for group in draft.items("groups"):
            self.group.addItem(group["name"], group["id"])
        if row.section == "commands":
            self.group.setCurrentIndex(self.group.findData(self.record.get("group", "")))
        self.overrides.clear()
        if row.section:
            self._list(self.record.get("overrides", {}), "overrides")
        if not self.overrides.count():
            self.overrides.addItem(self.ctx.t("protocol.overrides.hint"))
        self._draft, self._checked, self._variant = draft, checked, variant
        self.update_rules()

    def _list(self, record: Tree, prefix: str) -> None:
        for key, value in record.items():
            full = prefix + "." + key
            if (
                key in ("settings", "timing", "escaping", "receive")
                and isinstance(value, dict)
                and value
            ):
                self._list(record[key], full)
            else:
                summary = json.dumps(value, ensure_ascii=False)[:256]
                self.overrides.addItem(f"{full.removeprefix('overrides.')}: {summary}")
                item = self.overrides.item(self.overrides.count() - 1)
                item.setData(Qt.ItemDataRole.UserRole, full)
                item.setToolTip(self.ctx.t("editor.revert"))

    def update_rules(self) -> None:
        if self._draft is None:
            return
        scope = {"commands": "command", "groups": "group"}.get(self.row.section, "protocol")
        lctx = context_for(self._draft, self.row, scope, self._variant)
        try:
            self._rule_rows = byte_rule_rows(self._draft.tree(), lctx, self._checked)
        except Exception:
            self._rule_rows = ()
        self._render_rules()

    def _render_rules(self) -> None:
        if not hasattr(self, "rules_list"):
            return
        t = self.ctx.t
        current = self.rules_list.currentItem()
        selected_id = current.data(Qt.ItemDataRole.UserRole) if current else None
        self.rules_list.clear()
        for r in self._rule_rows:
            if r.op == "set":
                summary = t(
                    "blocks.rule.set",
                    index=r.index,
                    value=f"{r.value or 0:02X}",
                    mask=f"{r.mask if r.mask is not None else 255:02X}",
                )
            elif r.op == "insert":
                summary = t("blocks.rule.insert", index=r.index, data=r.data)
            else:
                summary = t("blocks.rule.remove_op", index=r.index, count=r.count)
            text = t("blocks.rule.item", scope=t("editor.scope." + r.scope), summary=summary)
            marks: list[str] = []
            if r.retargeted:
                marks.append(t("blocks.rule.retargeted_mark"))
            if r.out_of_range:
                marks.append(t("blocks.rule.out_of_range_mark"))
            if marks:
                text = t("blocks.rule.marked", item=text, marks=", ".join(marks))
            self.rules_list.addItem(text)
            item = self.rules_list.item(self.rules_list.count() - 1)
            item.setData(Qt.ItemDataRole.UserRole, r.id)
            scope_name = t("editor.scope." + r.scope)
            tip = t(
                "blocks.rule.origin_tip",
                scope=scope_name,
                stage=t("blocks.rule.stage." + r.stage),
                block=r.owner_block or t("editor.none"),
            )
            if r.retargeted:
                tip += "\n" + t("blocks.rule.retargeted")
            if r.out_of_range:
                tip += "\n" + t("blocks.rule.out_of_range")
            item.setToolTip(tip)
            if r.id == selected_id:
                self.rules_list.setCurrentItem(item)
        if not self._rule_rows:
            self.rules_list.addItem(t("blocks.rule.empty"))
        self._update_rule_button()

    def _selected_rule_id(self) -> str | None:
        item = self.rules_list.currentItem()
        value = item.data(Qt.ItemDataRole.UserRole) if item else None
        return value if isinstance(value, str) and value else None

    def _update_rule_button(self) -> None:
        t = self.ctx.t
        rule_id = self._selected_rule_id()
        rule = next((r for r in self._rule_rows if r.id == rule_id), None)
        scope = {"commands": "command", "groups": "group"}.get(self.row.section, "protocol")
        self.remove_rule_btn.setEnabled(rule_id is not None)
        if rule_id is None:
            tip = t("blocks.rule.select_first")
        elif rule is not None and rule.scope != scope:
            tip = t("blocks.rule.disable_hint")
        else:
            tip = t("blocks.rule.remove_hint")
        self.remove_rule_btn.setToolTip(tip)

    def _remove_selected_rule(self) -> None:
        rule_id = self._selected_rule_id()
        if rule_id is not None:
            self.rule_remove_requested.emit(rule_id)

    def highlight(self, problem: str, message: str) -> None:

        self.error.setText(message)
        self.error.show()
        for key, field in self.inputs.items():
            invalid(field, problem.endswith(prop_path(self.row, key)))
