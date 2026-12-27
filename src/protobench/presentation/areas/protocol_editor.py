"""Per-session protocol editor. Validation and preview never touch a live transport."""

from __future__ import annotations

from collections.abc import Callable
from concurrent.futures import Future
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any
from uuid import uuid4
from weakref import ref

from PySide6.QtCore import Qt, QTimer, QThreadPool, Signal
from PySide6.QtGui import QResizeEvent
from PySide6.QtWidgets import (
    QAbstractItemView,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QPushButton,
    QScrollArea,
    QSplitter,
    QSizePolicy,
    QTabWidget,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from protobench.presentation.areas.workspace_cards import CardCaption, WorkspaceCard
from protobench.application.edits import Document, Edit, EditCommand
from protobench.application.frame_blocks import (
    LayoutContext,
    context_for,
    detach_layout,
    hex_edit,
    insert_block,
    logical_block_bytes,
    merge_blocks,
    move_block,
    parse_typed_value,
    remove_block,
    remove_byte_rule,
    reset_block,
    resize_block,
    set_block_props,
    set_byte_rule,
    set_value,
    split_block,
    to_raw_block,
    visual_items,
)
from protobench.application.protocol_editor import (
    Checked,
    Draft,
    LibraryEntry,
    Row,
    read,
    Recovery,
    Stored,
)
from protobench.application.settings.app_keys import (
    PROTOCOL_BLOCK_SCOPE,
    PROTOCOL_BLOCK_SPLIT,
    PROTOCOL_SPLIT,
)
from protobench.domain.devices import ChannelKind, ScanResult
from protobench.domain.formats.document import Finding, FormatError
from protobench.domain.model.types import Invalid
from protobench.domain.validation import Issue, Level, issue
from protobench.presentation import messages
from protobench.presentation.context import UiContext
from protobench.presentation.protocol.files import Workspace, choose, Baseline
from protobench.presentation.protocol.library_browser import (
    choose_reference_entry,
    reference_banner_text,
)
from protobench.presentation.connection.profile_tools import file_task
from protobench.presentation.protocol.preview import Preview
from protobench.presentation.protocol.properties import Properties, Template
from protobench.presentation.protocol.table import Commands, Table
from protobench.presentation.undo_qt import QtHistory


@dataclass(frozen=True, slots=True)
class Selection:
    draft: Draft
    row: Row = Row()


ACTIONS = {
    "add_command": ("protocol.add_command", "add-command"),
    "add_group": ("protocol.add_group", "add-group"),
    "remove": ("protocol.remove", "delete"),
    "copy": ("editor.copy", "copy"),
    "paste": ("editor.paste", "paste"),
    "up": ("editor.up", "move-up"),
    "down": ("editor.down", "move-down"),
    "new": ("editor.new", "session-new"),
    "open": ("action.file_open_protocol", "open"),
    "save": ("action.file_save", "save"),
    "library": ("editor.library", "import-protocol"),
}


class ProtocolArea(QWidget):
    changed = Signal()
    profile_created = Signal()

    def __init__(
        self,
        ctx: UiContext,
        parent: QWidget | None = None,
        *,
        history: QtHistory | None = None,
        push_window: Callable[[Edit], None] | None = None,
        last_scan: Callable[[ChannelKind], ScanResult | None] = lambda _: None,
    ):
        super().__init__(parent)
        self.ctx = ctx
        self.history = history or QtHistory(lambda key, args: ctx.t(key, **args), self)
        self.push_window = push_window or self.history.push
        self.setObjectName("protocol_area")
        self.document = Document(Selection(Draft.new(ctx.t("editor.untitled"), ctx.version)))
        self.workspace = Workspace(ctx, self, self.draft, last_scan)
        self.row = Row()
        self.checked: Checked | None = None
        self._checking: Future[Checked] | None = None
        self._request = 0
        self._restore_problem: Finding | None = None
        self.recovery = ""
        # Only a successful recovery gives the editable document ownership
        # of this token. Placeholder edits and Undo never make it obsolete.
        self.unresolved = False
        self.cleanup = ""
        self.pending = False
        self._closed = False
        self._restore_path: Path | None = None
        self._opening: Future[Stored | Recovery] | None = None
        self._loading = QTimer(self)
        self._loading.setInterval(15)
        self._loading.timeout.connect(self._finish_restore)
        self._running = 0
        self.poll = QTimer(self)
        self.poll.setInterval(15)
        self.poll.timeout.connect(self._validate)
        self.model = Commands(ctx, self.draft, self.change, self)
        self.table = Table(ctx, self.model, self)
        self._table_edit_triggers = self.table.editTriggers()
        self.props = QTabWidget(self)
        self.props.setObjectName("protocol_props")
        self._reference_entry: LibraryEntry | None = None
        self.reference_banner = QLabel(self)
        self.reference_banner.setObjectName("library_reference_banner")
        self.reference_banner.setWordWrap(True)
        self.reference_banner.setProperty("role", "banner")
        self.reference_banner.setTextFormat(Qt.TextFormat.PlainText)
        self.create_copy_button = QPushButton(self)
        self.create_copy_button.setObjectName("library_create_copy")
        self.details = Properties(ctx, self.change, self.props)
        self.problems = QListWidget(self.props)
        self.problems.setUniformItemSizes(True)
        self.problem_page = 0
        self.more = QPushButton(self.props)
        self.more.clicked.connect(self._more)
        issues_panel = QWidget(self.props)
        issues_layout = QVBoxLayout(issues_panel)
        issues_layout.setContentsMargins(0, 0, 0, 0)
        issues_layout.addWidget(self.problems)
        issues_layout.addWidget(self.more)
        for widget in (self.details, self.details.overrides, issues_panel):
            self.props.addTab(widget, "")
        self.blocks = Preview(ctx, self)
        self.blocks_scroll = QScrollArea(self)
        self.blocks_scroll.setObjectName("protocol_blocks_scroll")
        self.blocks_scroll.setWidgetResizable(True)
        self.blocks_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.blocks_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.blocks_scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.blocks_scroll.setWidget(self.blocks)
        self.block_target: str = ctx.settings.get(PROTOCOL_BLOCK_SCOPE)
        self._preview_key: tuple[object, ...] | None = None
        self._in_push = False
        self.buttons = {key: QToolButton(self) for key in ACTIONS}
        self.add_command = self.buttons["add_command"]
        self.add_group = self.buttons["add_group"]
        self.remove = self.buttons["remove"]
        self.save = self.buttons["save"]
        self.save.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.filter = QLineEdit(self)
        self.filter.setObjectName("protocol_filter")
        self.filter.setClearButtonEnabled(True)
        self.empty_add = QPushButton(self)
        self.empty_add.setProperty("role", "send")
        self.empty_open = QPushButton(self)
        self.empty = QLabel(self)
        self.empty.setProperty("role", "muted")
        self.empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.splitter = QSplitter(Qt.Orientation.Horizontal, self)
        self.body_splitter = QSplitter(Qt.Orientation.Vertical, self)
        self._layout()
        self._connect()
        self.retranslate()
        self._update()

    @property
    def draft(self) -> Draft:
        return self.document.snapshot.draft

    @property
    def filename(self) -> Path | None:
        if self.pending:
            return self._restore_path
        baseline = self.workspace.saved.get(self.draft.identity)
        return baseline.path if baseline else None

    @property
    def session_path(self) -> Path | None:
        # Retain the association after failed recovery without making the
        # original file a save target for the empty placeholder.
        if self.unresolved:
            return self._restore_path
        return self.filename

    @property
    def dirty(self) -> bool:
        base = self.workspace.saved.get(self.draft.identity)
        if base is None or (not base.path and base.disk):
            return True
        if base.snapshot and self.draft is base.snapshot():
            return False
        return not self.checked or not self.checked.digest or base.digest != self.checked.digest

    def _layout(self) -> None:
        tools = QHBoxLayout()
        tools.setSpacing(0)
        for key, button in self.buttons.items():
            button.setObjectName("protocol_" + key)
            button.setAutoRaise(True)
            if key == "new":
                tools.addWidget(self.filter, 1)
            tools.addWidget(button)
        left = WorkspaceCard()
        self._commands_card = left
        self._commands_heading = CardCaption(left)
        self._commands_heading.hide()
        self._review = QPushButton(left)
        self._review.setObjectName("protocol_review")
        self._review.setIcon(self.ctx.icons.icon("validate"))
        self._review.clicked.connect(self._review_issues)
        self._review.hide()
        heading = QHBoxLayout()
        heading.addWidget(self._commands_heading, 1)
        heading.addWidget(self._review)
        box = left.body
        box.addLayout(heading)
        box.addWidget(self.table, 1)
        box.addWidget(self.empty)
        actions = QHBoxLayout()
        actions.addStretch()
        actions.addWidget(self.empty_add)
        actions.addWidget(self.empty_open)
        actions.addStretch()
        box.addLayout(actions)
        self.splitter.addWidget(left)
        self._inspector = WorkspaceCard()
        self._inspector.body.addWidget(self.props)
        self.splitter.addWidget(self._inspector)
        self.splitter.setChildrenCollapsible(False)
        self.splitter.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Ignored)
        percent = self.ctx.settings.get(PROTOCOL_SPLIT)
        self.splitter.setSizes([percent * 10, (100 - percent) * 10])
        layout = QVBoxLayout(self)
        toolbar = QWidget(self)
        toolbar.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        tools.setContentsMargins(0, 0, 0, 0)
        toolbar.setLayout(tools)
        layout.addWidget(toolbar)
        self.body_splitter.setObjectName("protocol_body_splitter")
        self.body_splitter.addWidget(self.splitter)
        self.body_splitter.addWidget(self.blocks_scroll)
        self.body_splitter.setCollapsible(0, True)
        self.body_splitter.setCollapsible(1, True)
        QTimer.singleShot(0, self, self._initial_block_sizes)
        b_pct = self.ctx.settings.get(PROTOCOL_BLOCK_SPLIT)
        self.body_splitter.setStretchFactor(0, b_pct)
        self.body_splitter.setStretchFactor(1, 100 - b_pct)
        reference_row = QHBoxLayout()
        reference_row.addWidget(self.reference_banner, 1)
        reference_row.addWidget(self.create_copy_button)
        layout.addLayout(reference_row)
        self.reference_banner.setVisible(False)
        self.create_copy_button.setVisible(False)
        self.create_copy_button.setEnabled(False)
        layout.addWidget(self.body_splitter, 1)

    def show_workspace(self) -> None:
        """Promote the protocol name and validation count to the document header."""
        self._commands_card.expand()
        for listing in (self.details.rules_list, self.details.overrides, self.problems):
            listing.setWordWrap(True)
            listing.setUniformItemSizes(False)
            listing.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._inspector.expand()
        self._commands_heading.show()
        self._review.show()
        self.buttons["save"].hide()
        self.buttons["library"].hide()
        self._commands_heading.set_caption(self.draft.name)
        self._review.setText(self.props.tabText(2))
        for key in ("add_command", "add_group"):
            self.buttons[key].setProperty("role", "pill")

    def _review_issues(self) -> None:
        self.props.setCurrentIndex(2)
        self.problems.setFocus()

    def _connect(self) -> None:
        self.document.subscribe(self._update)
        self.add_command.clicked.connect(lambda: self.add("commands"))
        self.add_group.clicked.connect(lambda: self.add("groups"))
        self.empty_add.clicked.connect(self.add_command.click)
        self.empty_open.clicked.connect(self.buttons["open"].click)
        self.buttons["open"].clicked.connect(lambda: self.file_action("file_open_protocol"))
        self.buttons["save"].clicked.connect(lambda: self.file_action("file_save"))
        self.buttons["copy"].clicked.connect(self.copy_rows)
        self.buttons["paste"].clicked.connect(self.paste_rows)
        self.buttons["up"].clicked.connect(lambda: self.move_row(-1))
        self.buttons["down"].clicked.connect(lambda: self.move_row(1))
        self.buttons["new"].clicked.connect(self.new)
        self.buttons["library"].clicked.connect(self.open_reference_library)
        self.remove.clicked.connect(self.delete_rows)
        self.table.copy_requested.connect(self.copy_rows)
        self.table.paste_requested.connect(self.paste_rows)
        self.table.moved.connect(self._drop)
        self.filter.textChanged.connect(self._filter)
        self.table.selectionModel().currentRowChanged.connect(self._selected)
        self.blocks.variant.currentIndexChanged.connect(self._variant)
        self.problems.itemActivated.connect(self._jump)
        self.details.template_requested.connect(self._template)
        self.details.rule_remove_requested.connect(self._remove_byte_rule)
        self.blocks.oneSendChanged.connect(self._one_send_changed)
        self.details.create_profile.connect(lambda: self.file_action("profile"))
        self.splitter.splitterMoved.connect(self._persist_split)
        self.body_splitter.splitterMoved.connect(self._persist_block_split)
        self.blocks.canvas.moveRequested.connect(self._block_move)
        self.blocks.canvas.hexCommitted.connect(self._block_hex)
        self.blocks.canvas.byteRuleTyped.connect(self._block_byte_rule)
        self.blocks.canvas.actionRequested.connect(self._block_action)
        self.blocks.canvas.blockSelected.connect(self._block_selected)
        self.blocks.props_panel.scopeChanged.connect(self._block_scope)
        self.blocks.props_panel.addRequested.connect(self._block_add)
        self.blocks.props_panel.actionRequested.connect(self._block_action)
        self.blocks.props_panel.hexCommitted.connect(self._block_hex)
        self.blocks.props_panel.valueCommitted.connect(self._block_value)
        self.blocks.props_panel.propCommitted.connect(self._block_prop)
        self.blocks.props_panel.rangeCommitted.connect(self._block_range)
        self.create_copy_button.clicked.connect(self.create_reference_copy)

    def _initial_block_sizes(self) -> None:
        total = self.body_splitter.height()
        if total > 0 and self.blocks_scroll.isVisible() is not False:
            pct = max(15, min(90, int(self.ctx.settings.get(PROTOCOL_BLOCK_SPLIT))))
            low = min(30, total)
            high = max(low, total - 60)
            top_share = max(low, min(high, round(total * pct / 100)))
            self.body_splitter.setSizes([top_share, total - top_share])

    def _persist_block_split(self) -> None:
        sizes = self.body_splitter.sizes()
        total = max(1, sum(sizes))
        self.ctx.settings.set(PROTOCOL_BLOCK_SPLIT, max(15, min(90, round(sizes[0] * 100 / total))))

    def _persist_split(self) -> None:
        sizes = self.splitter.sizes()
        self.ctx.settings.set(
            PROTOCOL_SPLIT, max(15, min(85, round(sizes[0] * 100 / max(1, sum(sizes)))))
        )

    def resizeEvent(self, event: QResizeEvent) -> None:  # noqa: N802
        super().resizeEvent(event)
        wide = event.size().width() > self.fontMetrics().averageCharWidth() * 130
        for key in ("add_command", "add_group", "save", "library"):
            self.buttons[key].setToolButtonStyle(
                Qt.ToolButtonStyle.ToolButtonTextBesideIcon
                if wide
                else Qt.ToolButtonStyle.ToolButtonIconOnly
            )

    def retranslate(self) -> None:
        t = self.ctx.t
        for key, button in self.buttons.items():
            label, icon = ACTIONS[key]
            text = t(label)
            button.setText(text)
            button.setToolTip(text)
            button.setAccessibleName(text)
            button.setIcon(self.ctx.icons.icon(icon))
        copy_label = t("library.create_copy")
        self.create_copy_button.setText(copy_label)
        self.create_copy_button.setToolTip(t("library.create_copy_tip"))
        self.create_copy_button.setAccessibleName(copy_label)
        self.create_copy_button.setIcon(self.ctx.icons.icon("import-protocol"))
        self.filter.setPlaceholderText(t("protocol.filter"))
        self.filter.setAccessibleName(t("protocol.filter"))
        self.table.setAccessibleName(t("protocol.table"))
        self.empty.setText(t("protocol.empty"))
        self.empty_add.setText(t("protocol.empty_add"))
        self.empty_open.setText(t("protocol.empty_open"))
        self.props.setTabText(0, t("protocol.props.title"))
        self.problems.setAccessibleName(t("editor.problems", n=self.problems.count()))
        self.props.setTabText(1, t("protocol.overrides.title"))
        self.commit_pending()
        self.model.refresh()
        self.details.retranslate()
        self.details.show_row(self.draft, self.row, self.model.variant, self.checked)
        self._sync_block_context()
        self.blocks.retranslate()
        self.history.retranslate()
        self._issues()
        self._apply_reference_mode()

    def _update(self) -> None:
        # Workspace owns the disk baseline. Do not pin the first loaded file
        # in Document after the corresponding history entries have expired.
        if self.document.modified:
            self.document.mark_saved()
            return
        for widget in (self.empty, self.empty_add, self.empty_open):
            widget.setVisible(not self.draft.items("commands"))
        combo = self.blocks.variant
        last = combo.currentData() if self.draft.identity is self.model.draft.identity else None
        combo.blockSignals(True)
        combo.clear()
        if self.draft.items("variants"):
            combo.addItem(self.ctx.t("editor.choose_variant"))
        for variant in self.draft.items("variants"):
            combo.addItem(variant["id"], variant["id"])
        combo.setCurrentIndex(max(0, combo.findData(last)))
        combo.setVisible(bool(combo.count()))
        combo.blockSignals(False)
        self.model.variant = combo.currentData()
        self.filter.blockSignals(True)
        self.filter.clear()
        self.filter.blockSignals(False)
        same_doc = self.model.draft.identity is self.draft.identity
        keep_row = self.row
        self.model.reset(self.draft, "")
        target_row = self.document.snapshot.row
        if not self._in_push and same_doc and keep_row in self.model.rows:
            target_row = keep_row
        self.select(target_row)

    def _filter(self) -> None:
        self.model.reset(self.draft, self.filter.text())
        self.select(self.row)

    def select(self, row: Row) -> None:
        index = self.model.rows.index(row) if row in self.model.rows else 0
        if self.table.currentIndex().row() == index:
            self._selected()
        else:
            self.table.selectRow(index)

    def _variant(self) -> None:
        self.model.variant = self.blocks.variant.currentData()
        self.model.refresh()
        self._selected()

    def _selected(self) -> None:
        i = self.table.currentIndex().row()
        if not 0 <= i < len(self.model.rows):
            return
        new_row = self.model.rows[i]
        if new_row != self.row:
            self.blocks.clear_one_send()
        self.row = new_row
        self.details.show_row(self.draft, self.row, self.model.variant, self.checked)
        self.remove.setEnabled(bool(self.row.section))
        self.buttons["copy"].setEnabled(self.row.section == "commands")
        for key in ("up", "down"):
            self.buttons[key].setEnabled(bool(self.row.section))
        self.problem_page = 0
        self.table.scrollTo(self.table.currentIndex())
        self._request += 1
        self.checked = None
        self._sync_block_context()
        pkey = (
            self.draft.identity,
            self._preview_command_id(),
            self.model.variant,
            self.blocks.send_key(),
        )
        if pkey != self._preview_key:
            self._preview_key = pkey
            self.blocks.update_frame(None)
        self._apply_reference_mode()
        self._issues()
        self.poll.start()

    def _validate(self) -> None:
        if self._checking is not None:
            if not self._checking.done():
                return
            done = self._checking
            self._checking = None
            if self._running == self._request:
                self.poll.stop()
                self.checked = done.result()
                self._sync_block_context()
                self.blocks.update_frame(self.checked)
                self.details.update_rules()
                self._issues()
                return
        self._running = self._request
        factory = self.ctx.protocol_files
        draft = self.draft
        command = self._preview_command_id()
        variant = self.model.variant
        one_send = self.blocks.send_overrides()
        future: Future[Checked] = Future()
        self._checking = future

        def run() -> None:
            try:
                result = (
                    factory().check(draft, command, variant, send=one_send)
                    if one_send is not None
                    else factory().check(draft, command, variant)
                )
            except FormatError as exc:
                result = Checked("", (exc.problem,))
            except (ValueError, OverflowError, RecursionError, MemoryError):
                result = Checked("", (Finding("formats.limit"),))
            except Exception:
                # A failed worker must release the pending request, even if a provider fails.
                result = Checked("", (Finding("formats.io"),))
            future.set_result(result)

        QThreadPool.globalInstance().start(run)

    def _preview_command_id(self) -> str:
        if self.row.section == "commands":
            return self.row.key
        return context_for(self.draft, self.row, self.block_target).command_id

    def _allowed_scopes(self) -> tuple[str, ...]:
        if self.row.section == "commands":
            command = self.draft.record(self.row)
            gid = command.get("group")
            has_group = any(g["id"] == gid for g in self.draft.items("groups"))
            return ("command", "group", "protocol") if has_group else ("command", "protocol")
        if self.row.section == "groups":
            return ("group", "protocol")
        return ("protocol",)

    def _block_ctx(self) -> LayoutContext:
        return context_for(self.draft, self.row, self.block_target, self.model.variant)

    def _sync_block_context(self) -> None:
        self.blocks.update_context(
            self.draft.record(Row()), self._block_ctx(), self._allowed_scopes()
        )

    def _block_selected(self, _block_id: str) -> None:
        self._sync_block_context()

    def _block_scope(self, scope: str) -> None:
        self.block_target = scope
        self.ctx.settings.set(PROTOCOL_BLOCK_SCOPE, scope)
        self.blocks.props_panel.clear_error()
        self._sync_block_context()

    def _apply_block_result(
        self, updated: Draft | None, label: str, select_id: str | None = None
    ) -> bool:
        if updated is None:
            return False
        if not self._push(updated, self.row, label):
            return False
        self.blocks.props_panel.clear_error()
        self._sync_block_context()
        if select_id:
            self.blocks.canvas.select_block(select_id)
        return True

    def _run_block_edit(
        self,
        fn: Callable[[Draft, LayoutContext], Draft | None],
        label: str,
        select_id: str | None = None,
    ) -> bool:
        try:
            updated = fn(self.draft, self._block_ctx())
        except Invalid as exc:
            self.blocks.props_panel.set_error(exc.problem)
            self._sync_block_context()
            return False
        return self._apply_block_result(updated, label, select_id)

    def _block_move(self, block_id: str, before_key: object) -> None:
        anchor = before_key if isinstance(before_key, str) else None
        self._run_block_edit(
            lambda d, c: move_block(d, c, block_id, anchor), "block_move", block_id
        )

    def _block_hex(self, block_id: str, text: str) -> None:
        self._run_block_edit(lambda d, c: hex_edit(d, c, block_id, text), "block_hex", block_id)

    def _block_byte_rule(self, index: int, value: int, stage: str) -> None:
        self._run_block_edit(lambda d, c: set_byte_rule(d, c, index, value, stage), "block_rule")

    def _remove_byte_rule(self, rule_id: str) -> None:
        scope = {"commands": "command", "groups": "group"}.get(self.row.section, "protocol")
        ctx = context_for(self.draft, self.row, scope, self.model.variant)
        self._run_block_edit(lambda d, _c: remove_byte_rule(d, ctx, rule_id), "block_rule")

    def _one_send_changed(self) -> None:
        self._preview_key = None
        self._request += 1
        self.poll.start()

    def _block_prop(self, block_id: str, prop: str, value: object) -> None:
        self._run_block_edit(
            lambda d, c: set_block_props(d, c, block_id, {prop: value}), "block_edit", block_id
        )

    def _block_range(self, block_id: str, from_id: str, to_id: str) -> None:
        props = {"range": {"from": from_id, "to": to_id}}
        self._run_block_edit(
            lambda d, c: set_block_props(d, c, block_id, props), "block_edit", block_id
        )

    def _block_value(self, block_id: str, text: str) -> None:
        def run(d: Draft, c: LayoutContext) -> Draft | None:
            item = next((it for it in visual_items(d.record(Row()), c) if it.key == block_id), None)
            if item is None:
                raise Invalid(issue("frame.error.patch", block_id))
            return set_value(
                d, c, block_id, parse_typed_value(str(item.block.get("type", "")), text)
            )

        self._run_block_edit(run, "block_edit", block_id)

    def _block_add(self, kind: str) -> None:
        sel = self.blocks.canvas.selected_cell()
        anchor = sel.id if sel is not None else None
        if sel is not None and sel.is_payload_child and kind in ("code", "payload"):
            anchor = sel.slot_id
        ctx = self._block_ctx()
        try:
            updated, new_id = insert_block(self.draft, ctx, kind, after_key=anchor)
        except Invalid as exc:
            self.blocks.props_panel.set_error(exc.problem)
            return
        if self._apply_block_result(updated, "block_add", new_id):
            self.blocks.canvas.setFocus()

    def _selected_split_offset(self, key: str) -> int:
        cell = next((c for c in self.blocks.canvas.list_model.cells if c.id == key), None)
        size = (
            len(cell.logical)
            if cell is not None and cell.logical
            else (len(cell.data) if cell is not None else 2)
        )
        intra = self.blocks.canvas.byte_cursor - cell.start if cell is not None else 0
        if 1 <= intra < size:
            return intra
        return max(1, size // 2)

    def _selected_resize_target(self, key: str, bigger: bool) -> int | None:
        items = visual_items(self.draft.record(Row()), self._block_ctx())
        item = next((it for it in items if it.key == key), None)
        if item is None:
            return None
        block = item.block
        if block.get("kind") == "length":
            sizes = [1, 2, 4]
            cur = int(block.get("size", 1)) if block.get("size") in sizes else 1
            idx = max(0, min(len(sizes) - 1, sizes.index(cur) + (1 if bigger else -1)))
            return sizes[idx]
        data = block.get("bytes", "")
        cur = len(data.split()) if data else 0
        return max(0, cur + (1 if bigger else -1))

    def _block_to_raw(self, key: str, ctx: LayoutContext) -> None:
        def convert(d: Draft, c: LayoutContext) -> Draft:
            data = logical_block_bytes(d.record(Row()), c, key, self.checked)
            return to_raw_block(d, c, key, data)

        self._run_block_edit(convert, "block_edit", key)

    def _block_action(self, action: str) -> None:
        key = self.blocks.canvas.selected_id
        ctx = self._block_ctx()
        if action == "insert":
            self._block_add("const")
            return
        if action == "detach":
            self._run_block_edit(lambda d, c: detach_layout(d, c), "block_detach")
            return
        if action == "focus_props":
            self.blocks.props_panel.hex_line.setFocus()
            self.blocks.props_panel.hex_line.selectAll()
            return
        if not key:
            self.blocks.props_panel.set_error(None)
            return
        if action == "remove":
            self._run_block_edit(lambda d, c: remove_block(d, c, key), "block_remove")
        elif action == "split":
            offset = self._selected_split_offset(key)
            self._run_block_edit(lambda d, c: split_block(d, c, key, offset), "block_split", key)
        elif action == "merge":
            items = visual_items(self.draft.record(Row()), ctx)
            ids = [it.key for it in items]
            pos = ids.index(key) if key in ids else -1
            right_key = ids[pos + 1] if 0 <= pos < len(ids) - 1 else None
            self._run_block_edit(
                lambda d, c: merge_blocks(d, c, key, right_key), "block_merge", key
            )
        elif action == "to_raw":
            self._block_to_raw(key, ctx)
        elif action == "reset":
            self._run_block_edit(lambda d, c: reset_block(d, c, key), "block_reset", key)
        elif action in ("resize_smaller", "resize_bigger"):
            target = self._selected_resize_target(key, action == "resize_bigger")
            if target is not None:
                self._run_block_edit(
                    lambda d, c: resize_block(d, c, key, target), "block_resize", key
                )

    def _describe(self, found: Issue) -> str:
        text = self.ctx.issue_text(found)
        if isinstance(found, Finding) and found.line:
            return self.ctx.t("editor.position", message=text, line=found.line, path=found.path)
        return f"{found.path} · {text}" if found.path else text

    def _more(self) -> None:
        self.problem_page += 1
        self._issues()

    def _issues(self) -> None:
        t = self.ctx.t
        self.problems.clear()
        self.model.marks = {}
        issues = self.checked.issues if self.checked else ()
        preview = self.checked.frame.issues if self.checked else ()
        failed = self._restore_problem
        visible = issues + tuple(p for p in preview if p not in issues)
        preview = visible[len(issues) :]
        if failed:
            visible = (failed, *visible)
        if self.problem_page * 200 >= len(visible):
            self.problem_page = 0
        start = self.problem_page * 200
        self.more.setVisible(len(visible) > 200)
        self.more.setText(
            t("editor.page", page=self.problem_page + 1, total=(len(visible) + 199) // 200)
        )
        for index, found in enumerate(visible):
            row = self.row if index >= len(visible) - len(preview) else self._owner(found.path)
            if found.level == Level.ERROR or row not in self.model.marks:
                self.model.marks[row] = "!" if found.level == Level.ERROR else "△"
            if start <= index < start + 200:
                text = self._describe(found)
                if failed is not None and found is failed and failed.source:
                    text = f"{failed.source} · {text}"
                self.problems.addItem(text)
                item = self.problems.item(self.problems.count() - 1)
                item.setData(Qt.ItemDataRole.UserRole, row.path)
                item.setToolTip(text.replace("<", "&lt;"))
        self.model.refresh(marks_only=True)
        self.props.setTabText(2, t("editor.problems", n=len(visible)))
        if not self._review.isHidden():
            self._commands_heading.set_caption(self.draft.name)
            self._review.setText(self.props.tabText(2) if self.checked else t("editor.checking"))
        error = next((f for f in issues if f.level == Level.ERROR), None)
        self.save.setEnabled(
            bool(self.checked) and not error and not self.pending and self._reference_entry is None
        )
        self.save.setToolTip(
            t("editor.loading")
            if self.pending
            else self._describe(error)
            if error
            else t("action.file_save")
            if self.checked
            else t("editor.checking")
        )
        for problem in issues:
            if problem.level == Level.ERROR and self._owner(problem.path) == self.row:
                self.details.highlight(problem.path, self.ctx.issue_text(problem))
                break
        self._apply_reference_mode()
        self.changed.emit()

    def _owner(self, problem: str) -> Row:
        for section in ("commands", "groups"):
            if problem.startswith(section + "["):
                key = problem.partition("[")[2].partition("]")[0]
                return Row(section, key)
        return Row()

    def _jump(self) -> None:
        current = self.problems.currentItem()
        if current:
            path = current.data(Qt.ItemDataRole.UserRole)
            self.filter.clear()
            self.select(self._owner(path))
            self.props.setCurrentIndex(0)

    def _push(self, draft: Draft, row: Row, key: str) -> bool:
        if self._reference_entry is not None:
            return False
        if self.pending and self.unresolved:
            return False
        if draft.identity is not self.draft.identity and not self.discard_recovery():
            return False
        self.stop_restore()
        if not self.unresolved:
            self._restore_problem = None
        self._in_push = True
        try:
            self.history.push(EditCommand(self.document, Selection(draft, row), "editor." + key))
        finally:
            self._in_push = False
        return True

    def change(self, row: Row, path: str, value: Any) -> None:
        if self._reference_entry is not None:
            return
        old = read(self.draft.record(row), path)
        if type(old) is type(value) and old == value and not isinstance(old, (list, dict)):
            return
        self._push(self.draft.change(row, path, value), row, "edit")

    def _template(self) -> None:
        dialog = Template(self, self.ctx, self.draft, self.row)
        if dialog.exec():
            self._push(dialog.draft, self.row, "edit")
        dialog.deleteLater()

    def save_now(self) -> bool:
        if self._reference_entry is not None:
            return False
        self.commit_pending()
        if self.pending:
            return False
        try:
            return self._save("file_save")
        except FormatError as exc:
            self._report(exc.problem)
        except (OSError, ValueError):
            self._report(Finding("formats.io"))
        return False

    def _replace_allowed(self) -> bool:
        self.commit_pending()
        if self.pending and self.unresolved:
            return False
        if not self.dirty and (not self.recovery or self.unresolved):
            return True
        choice = self.workspace.unsaved(self.draft.name)
        return choice == 0 or choice == 2 and self.save_now()

    def save_dialog(self) -> bool:
        if self._reference_entry is not None:
            return False
        return self.save_now()

    def new(self) -> None:
        if not self._replace_allowed():
            return
        self._leave_reference()
        self._push(Draft.new(self.ctx.t("editor.untitled"), self.ctx.version), Row(), "new")

    def add(self, section: str) -> None:
        key = "add_command" if section == "commands" else "add_group"
        name = self.ctx.t("protocol." + key) + " " + str(len(self.draft.items(section)) + 1)
        row = Row(section, uuid4().hex)
        group = (
            self.row.key
            if self.row.section == "groups"
            else self.draft.record(self.row).get("group", "")
            if self.row.section == "commands"
            else ""
        )
        self._push(self.draft.add(row, name, group), row, key)
        self.props.setCurrentIndex(0)
        self.details.inputs["name"].setFocus()
        self.details.inputs["name"].selectAll()

    def _rows(self) -> list[Row]:
        return [
            self.model.rows[i.row()]
            for i in sorted(self.table.selectionModel().selectedRows(), key=lambda i: i.row())
            if i.row()
        ]

    def delete_rows(self) -> None:
        rows = self._rows()
        if rows:
            self._push(self.draft.remove(rows), Row(), "remove")

    def copy_rows(self) -> None:
        commands = tuple(self.draft.record(r) for r in self._rows() if r.section == "commands")
        if commands:
            self.ctx.clipboard_source = self.draft.identity
            origin = self.draft.record(Row()).get("x-library")
            if origin is not None:
                commands = tuple({"x-library": origin} | record for record in commands)
            self.ctx.protocol_clipboard = commands

    def paste_rows(self) -> None:
        if self.ctx.protocol_clipboard:
            if (
                self.ctx.clipboard_source is not self.draft.identity
                and any("x-library" in item for item in self.ctx.protocol_clipboard)
                and not self.workspace.confirm("editor.private_paste")
            ):
                return
            draft, row = self.draft.paste(self.ctx.protocol_clipboard)
            self._push(draft, row, "paste")

    def move_row(self, delta: int) -> None:
        rows = [r for r in self.model.rows if r.section == self.row.section]
        index = rows.index(self.row) + delta
        if self.row.section and 0 <= index < len(rows):
            rows.remove(self.row)
            self._push(
                self.draft.move(self.row, rows[index] if index < len(rows) else None),
                self.row,
                "reorder",
            )

    def _drop(self, source: int, target: int) -> None:
        if 0 < source < len(self.model.rows) and source != target:
            row = self.model.rows[source]
            before = self.model.rows[target] if 0 <= target < len(self.model.rows) else None
            if before is None or before.section == row.section:
                self._push(self.draft.move(row, before), row, "reorder")

    def commit_pending(self) -> None:
        """A menu command can arrive while the focused line still owns its edit."""
        focus = self.focusWidget()
        if isinstance(focus, QLineEdit) and self.table.isAncestorOf(focus):
            focus.clearFocus()
        self.details.commit_pending()

    def file_action(self, key: str) -> None:
        allowed = self.save.isEnabled()
        self.commit_pending()
        try:
            self._file(key, allowed)
        except FormatError as exc:
            self._report(exc.problem)
        except (OSError, ValueError):
            self._report(Finding("formats.io"))

    def _report(self, found: Finding) -> None:
        t = self.ctx.t
        messages.inform(
            self,
            t("editor.files"),
            self._describe(found),
            t("common.close"),
            details=found.source,
            error=True,
        )

    def _file(self, key: str, allowed: bool) -> None:
        if self.pending and self.unresolved:
            return
        if key == "library":
            copy = self.workspace.library()
            if copy and self._replace_allowed():
                self._push(copy, Row(), "library_copy")
        elif key == "profile":
            if self.workspace.profile(self.draft, self.push_window):
                self.profile_created.emit()
        elif key in ("file_open_protocol", "file_import_protocol"):
            path = choose(self.ctx, self, "action." + key, False)
            if path and self._replace_allowed():
                draft = self.workspace.opened(path, key == "file_import_protocol")
                self._leave_reference()
                if self._push(draft, Row(), "load"):
                    self._show_report(draft)
        elif allowed and not self.pending:
            self._save(key)

    def _save(self, key: str) -> bool:
        if self._reference_entry is not None:
            return False
        if not self.retry_cleanup():
            return False
        destination = self.filename if key == "file_save" else None
        destination = destination or choose(self.ctx, self, "action." + key, True)
        if not destination:
            return False
        source = self._restore_path
        if (
            self.unresolved
            and source
            and file_task(lambda: destination.resolve() == source.resolve())
        ):
            self._report(Finding("editor.recovery_path"))
            return False
        if not self.workspace.write(self.draft, destination, key == "file_export_protocol"):
            return False
        if not self.dirty and self.recovery and not self.unresolved:
            # The write already committed. Never restore the older snapshot.
            self.cleanup, self.recovery = self.recovery, ""
        self.changed.emit()
        return self.retry_cleanup()

    def _show_report(self, draft: Draft) -> None:
        report = self.workspace.saved[draft.identity].report
        if report:
            t = self.ctx.t
            self.props.setCurrentIndex(2)
            messages.inform(
                self,
                t("editor.files"),
                t("editor.report", n=len(report)),
                t("common.close"),
                details="\n".join(self._describe(f) for f in report[:20]),
            )

    def keep_draft(self) -> str:
        if self.unresolved:
            raise ValueError
        base = self.workspace.saved.get(self.draft.identity)
        snapshot = (
            Recovery(self.draft, base.digest, base.disk)
            if base and base.path
            else Recovery(self.draft)
        )
        return file_task(lambda: self.ctx.protocol_files().keep(snapshot))

    def _forget(self, token: str) -> bool:
        try:
            file_task(lambda: self.ctx.protocol_files().forget(token))
        except (OSError, ValueError):
            self._report(Finding("editor.cleanup_error"))
            return False
        return True

    def retry_cleanup(self) -> bool:
        """An obsolete token must remain reachable but never be restored."""
        if not self.cleanup:
            return True
        if not self._forget(self.cleanup):
            return False
        self.cleanup = ""
        self.changed.emit()
        return True

    def _confirm_recovery_deletion(self, session: str) -> bool:
        t = self.ctx.t
        details = [t("editor.discard_recovery"), session, str(self._restore_path or "")]
        choice = messages.ask(
            self,
            t("editor.unsaved"),
            "\n\n".join(part for part in details if part),
            [(t("editor.delete_draft"), "destructive"), (t("common.cancel"), "reject")],
            default=1,
        )
        return choice == 0

    def discard_recovery(self, session: str = "") -> bool:
        if not self.retry_cleanup():
            return False
        if self.recovery:
            if self.unresolved and (self.pending or not self._confirm_recovery_deletion(session)):
                return False
            if not self._forget(self.recovery):
                return False
            self.recovery = ""
            self.unresolved = False
            self._restore_problem = None
            self.changed.emit()
        return True

    def prepare_close(self) -> bool:
        self.commit_pending()
        if self.pending or self.unresolved or self.dirty:
            return self.retry_cleanup()
        return self.discard_recovery()

    def queue_restore(self, path: Path | None, token: str) -> None:
        if self.recovery:
            return
        self.pending = True
        self.recovery = token
        self.unresolved = bool(token)
        self._restore_path = path
        self.setEnabled(False)
        self._issues()

    def shutdown(self) -> None:
        # Retain a queued path through MainWindow's final settings flush.
        self._closed = True
        self._loading.stop()
        self._opening = None
        self.poll.stop()

    def stop_restore(self) -> None:
        if self.pending:
            self._loading.stop()
            self._opening = None
            self.pending = False
            self.setEnabled(True)

    def confirm_replace_allowed(self) -> bool:
        """Ask unsaved-draft confirmation without opening anything."""
        return self._replace_allowed()

    def open_path(self, path: Path, *, confirm: bool = True) -> bool:
        """Open a saved protocol file without a file dialog.

        With ``confirm=False`` unsaved prompts are skipped; callers must already
        have confirmed replacement (for example via ``confirm_replace_allowed``),
        so a Discard or Save choice is never prompted a second time.
        """
        if self._closed or self.recovery or (confirm and not self._replace_allowed()):
            return False
        self.stop_restore()
        self._leave_reference()
        draft = self.workspace.opened(path, False)
        return self._push(draft, Row(), "load")

    @property
    def reference_entry(self) -> LibraryEntry | None:
        return self._reference_entry

    def open_reference_library(self) -> bool:
        """Toolbar Library flow: choose and show a verified reference read-only."""
        if self._closed:
            return False
        try:
            entries = file_task(lambda: self.ctx.protocol_files().entries())
            if not entries:
                messages.inform(
                    self,
                    self.ctx.t("editor.library"),
                    self.ctx.t("editor.no_library"),
                    self.ctx.t("common.close"),
                )
                return False
            entry = choose_reference_entry(self.ctx, self, entries)
            if entry is None:
                return False
            return self.open_reference(entry)
        except FormatError as exc:
            self._report(exc.problem)
        except (OSError, ValueError):
            self._report(Finding("formats.io"))
        return False

    def open_reference(self, entry: LibraryEntry) -> bool:
        """Load a verified library entry into the editor in read-only mode."""
        if self._closed or (self.pending and self.unresolved):
            return False
        try:
            stored = file_task(lambda: self.ctx.protocol_files().read_entry(entry))
        except FormatError as exc:
            self._report(exc.problem)
            return False
        except (OSError, ValueError):
            self._report(Finding("formats.io"))
            return False
        if not self._replace_allowed():
            return False
        previous = self._reference_entry
        self._reference_entry = None
        if not self._push(stored.draft, Row(), "load"):
            self._reference_entry = previous
            self._apply_reference_mode()
            return False
        self.workspace.saved[stored.draft.identity] = Baseline(
            ref(stored.draft), stored.digest, None, None, stored.report
        )
        self.history.stack.clear()
        self._reference_entry = entry
        self._apply_reference_mode()
        self.changed.emit()
        return True

    def create_reference_copy(self) -> bool:
        """Materialize an editable user draft from the open reference entry."""
        entry = self._reference_entry
        if entry is None or self._closed:
            return False
        try:
            copy_draft = file_task(lambda: self.ctx.protocol_files().copy(entry))
        except FormatError as exc:
            self._report(exc.problem)
            return False
        except (OSError, ValueError):
            self._report(Finding("formats.io"))
            return False
        self._reference_entry = None
        self._apply_reference_mode()
        if not self._push(copy_draft, Row(), "library_copy"):
            self._reference_entry = entry
            self._apply_reference_mode()
            return False
        self.history.stack.clear()
        self._apply_reference_mode()
        self.changed.emit()
        return True

    def _leave_reference(self) -> None:
        self._reference_entry = None
        self._apply_reference_mode()

    def _apply_reference_mode(self) -> None:
        entry = self._reference_entry
        locked = entry is not None
        self.reference_banner.setVisible(locked)
        self.create_copy_button.setVisible(locked)
        self.create_copy_button.setEnabled(locked)
        if entry is not None:
            self.reference_banner.setText(reference_banner_text(self.ctx, entry))
            self.reference_banner.setToolTip(entry.digest)
            self.reference_banner.setAccessibleName(self.ctx.t("library.reference_title"))
        issues = self.checked.issues if self.checked else ()
        error = next((f for f in issues if f.level == Level.ERROR), None)
        self.save.setEnabled(
            not locked and bool(self.checked) and error is None and not self.pending
        )
        for key in ("add_command", "add_group", "paste"):
            self.buttons[key].setEnabled(not locked)
        for key in ("remove", "up", "down"):
            self.buttons[key].setEnabled(not locked and bool(self.row.section))
        self.empty_add.setEnabled(not locked)
        for line in self.details.inputs.values():
            line.setReadOnly(locked)
        self.details.group.setEnabled(not locked)
        for button in self.details.reverts.values():
            button.setEnabled(not locked)
        self.blocks.props_panel.setEnabled(not locked)
        self.table.setEditTriggers(
            QAbstractItemView.EditTrigger.NoEditTriggers if locked else self._table_edit_triggers
        )

    def restore(self, path: Path) -> None:
        self.queue_restore(path, "")
        self.start_restore()

    def start_restore(self) -> None:
        if self._closed or not self.pending:
            return
        factory = self.ctx.protocol_files
        token, path = self.recovery, self._restore_path
        future: Future[Stored | Recovery] = Future()
        self._opening = future

        def load() -> None:
            try:
                files = factory()
                if token:
                    future.set_result(files.recover(token))
                elif path:
                    future.set_result(files.read(path))
            except Exception as exc:
                future.set_exception(exc)

        QThreadPool.globalInstance().start(load)
        self._loading.start()

    def _finish_restore(self) -> None:
        future = self._opening
        if not future or not future.done():
            return
        self.stop_restore()
        path = self._restore_path
        try:
            snapshot = future.result()
        except Exception as exc:
            if self.recovery:
                problem = Finding("editor.recovery_error")
            else:
                problem = exc.problem if isinstance(exc, FormatError) else Finding("formats.io")
            self._restore_problem = replace(problem, source=str(path or ""))
            self.props.setCurrentIndex(2)
            self._issues()
            return
        if isinstance(snapshot, Stored):
            draft = self.workspace.attach(snapshot, path)
        else:
            draft = snapshot.draft
            if path and snapshot.disk:
                self.workspace.saved[draft.identity] = Baseline(
                    None, snapshot.digest, path, snapshot.disk
                )
        self.unresolved = False
        self._restore_problem = None
        self._reference_entry = None
        self.document = Document(Selection(draft))
        self.document.subscribe(self._update)
        self._update()
        self._apply_reference_mode()
