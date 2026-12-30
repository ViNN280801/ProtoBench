"""The full "all details" frame beside the connection panel (UX101, UX102).

Every fact the system reported, grouped; values are selectable text; empty fields are not
listed; "Copy" puts ``field: value`` lines on the clipboard.
"""

from __future__ import annotations

from collections.abc import Callable

from PySide6.QtCore import Qt
from PySide6.QtGui import QKeyEvent
from PySide6.QtWidgets import (
    QApplication,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from protobench_ui.application.devices.device_list import DeviceEntry
from protobench_ui.presentation.connection.device_text import (
    escape_tooltip,
    group_text,
    key_text,
    seen_text,
    value_text,
)
from protobench_ui.presentation.context import UiContext


class DeviceDetailsFrame(QFrame):
    """Shows one device list entry in full."""

    def __init__(
        self, ctx: UiContext, on_close: Callable[[], None], parent: QWidget | None = None
    ) -> None:
        super().__init__(parent)
        self._ctx = ctx
        self._on_close = on_close
        self._entry: DeviceEntry | None = None
        self.profile_names: Callable[[DeviceEntry], tuple[str, ...]] = lambda entry: ()
        self.setObjectName("device_details")
        self.setProperty("role", "card")
        self.setFrameShape(QFrame.Shape.StyledPanel)
        self._title = QLabel(self)
        self._title.setObjectName("device_details_title")
        self._title.setWordWrap(True)
        self._title.setTextFormat(Qt.TextFormat.PlainText)
        self._title.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        font = self._title.font()
        font.setBold(True)
        self._title.setFont(font)
        self.tree = QTreeWidget(self)
        self.tree.setObjectName("device_details_tree")
        self.tree.setColumnCount(3)
        self.tree.setUniformRowHeights(True)
        self.tree.setAlternatingRowColors(True)
        self.copy_button = QPushButton(self)
        self.copy_button.setObjectName("device_details_copy")
        self.close_button = QPushButton(self)
        self.close_button.setObjectName("device_details_close")
        self._empty = QLabel(self)
        self._empty.setProperty("role", "muted")
        self._empty.setWordWrap(True)
        buttons = QHBoxLayout()
        buttons.addWidget(self.copy_button)
        buttons.addStretch(1)
        buttons.addWidget(self.close_button)
        layout = QVBoxLayout(self)
        layout.addWidget(self._title)
        layout.addWidget(self._empty)
        layout.addWidget(self.tree, 1)
        layout.addLayout(buttons)
        self.copy_button.clicked.connect(self.copy)
        self.close_button.clicked.connect(on_close)
        self.retranslate()

    def show_entry(self, entry: DeviceEntry | None) -> None:
        """Fill the frame from ``entry`` (``None``: nothing selected)."""
        self._entry = entry
        self._fill()

    def lines(self) -> list[str]:
        """The copied text, one ``field: value`` line per fact."""
        out: list[str] = []
        for i in range(self.tree.topLevelItemCount()):
            group = self.tree.topLevelItem(i)
            if group is None:
                continue
            for j in range(group.childCount()):
                child = group.child(j)
                out.append(f"{child.text(0)}: {child.text(1)}")
        return out

    def copy(self) -> None:
        """Copy every fact as text."""
        clipboard = QApplication.clipboard()
        clipboard.setText("\n".join(self.lines()))

    def keyPressEvent(self, event: QKeyEvent) -> None:  # noqa: N802 - Qt override
        if event.key() == Qt.Key.Key_Escape:
            self._on_close()
            event.accept()
            return
        super().keyPressEvent(event)

    def retranslate(self) -> None:
        """Texts in the current language."""
        t = self._ctx.t
        self.tree.setHeaderLabels(
            [t("device.column.field"), t("device.column.value"), t("device.column.source")]
        )
        self.tree.setAccessibleName(t("connection.details_title"))
        self.copy_button.setText(t("connection.copy"))
        self.close_button.setText(t("common.close"))
        self._empty.setText(t("connection.details_empty"))
        self._fill()

    def _fill(self) -> None:
        t = self._ctx.t
        self.tree.clear()
        entry = self._entry
        self._empty.setVisible(entry is None)
        self.copy_button.setEnabled(entry is not None)
        if entry is None:
            self._title.setText(t("connection.details_title"))
            return
        self._title.setText(entry.alias or entry.system_name)
        common = QTreeWidgetItem(self.tree, [t("device.group.protobench")])
        rows = [
            (t("device.prop.system_name"), entry.system_name),
            (t("device.prop.alias"), entry.alias or t("connection.no_alias")),
            (t("device.prop.identified_by"), key_text(self._ctx, entry)),
            (t("device.prop.last_seen"), seen_text(self._ctx, entry.last_seen)),
        ]
        if entry.record is not None:
            rows.append(
                (t("device.prop.first_seen"), seen_text(self._ctx, entry.record.first_seen))
            )
        names = self.profile_names(entry)
        if names or entry.record:
            rows.append(
                (t("device.prop.profiles"), ", ".join(names) or t("connection.profiles_none"))
            )
        if entry.info is not None:
            rows.append((t("device.prop.open_target"), entry.info.open_target))
            rows.extend((t("device.prop.warning"), t(w)) for w in entry.info.warnings)
        else:
            rows.append((t("device.prop.state"), t("connection.absent_state")))
        for name, value in rows:
            if value:
                QTreeWidgetItem(common, [name, value, "ProtoBench"])
        groups: dict[str, QTreeWidgetItem] = {}
        for prop in entry.info.properties if entry.info is not None else ():
            heading = group_text(self._ctx, prop)
            parent = groups.get(heading)
            if parent is None:
                parent = QTreeWidgetItem(self.tree, [heading])
                groups[heading] = parent
            item = QTreeWidgetItem(
                parent, [t(f"device.prop.{prop.key}"), value_text(self._ctx, prop), prop.source]
            )
            item.setToolTip(1, escape_tooltip(prop.value))
        self.tree.expandAll()
        for column in range(3):
            self.tree.resizeColumnToContents(column)
