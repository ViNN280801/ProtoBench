"""Licences window: components grouped in a tree, a card with the licence text (UX88)."""

from __future__ import annotations

from PySide6.QtCore import QModelIndex, Qt
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import (
    QDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QPushButton,
    QToolButton,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from protobench.application.licences import GROUPS, Component
from protobench.application.settings import app_keys as keys
from protobench.presentation.context import UiContext

_FIELDS = ("licence", "version", "copyright", "source", "used")
_LICENSE_REF = "LicenseRef-"
_LICENCE_REF_KEYS = {
    "LicenseRef-Facts": "facts",
    "LicenseRef-ICC-License": "icc_license",
    "LicenseRef-public-domain": "public_domain",
    (
        "LicenseRef-BSD-3-Clause-with-PCRE2-Binary-Like-Packages-Exception AND BSD-2-Clause"
    ): "pcre2_bsd",
    "CC0-1.0 AND LicenseRef-SHA1-Public-Domain": "cc0_sha1_public_domain",
    "LicenseRef-BSD-variant": "bsd_variant",
    "LicenseRef-Microsoft-Distributable-Code": "microsoft_distributable_code",
}
_COMPONENT_ROLE = Qt.ItemDataRole.UserRole


class LicencesWindow(QDialog):
    """Help, Licences: search, grouped components, the card of the selected one."""

    def __init__(self, ctx: UiContext, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._ctx = ctx
        self.setObjectName("licences_window")
        self.search = QLineEdit(self)
        self.search.setObjectName("licences_search")
        self.search.setClearButtonEnabled(True)
        self.tree = QTreeWidget(self)
        self.tree.setObjectName("licences_tree")
        self.tree.setColumnCount(2)
        self.tree.setHeaderHidden(True)
        self.tree.setRootIsDecorated(True)
        self._groups: dict[str, QTreeWidgetItem] = {}
        for group in GROUPS:
            if any(c.group == group for c in ctx.licences):
                self._groups[group] = self._add_group(group)
        self.card = QWidget(self)
        self.card.setObjectName("licences_card")
        self.name_label = self._value_label("licences_name")
        self.name_label.setProperty("role", "title")
        self.values: dict[str, QLabel] = {f: self._value_label(f"licences_{f}") for f in _FIELDS}
        self.field_labels: dict[str, QLabel] = {}
        form = QFormLayout()
        for field in _FIELDS:
            caption = QLabel(self.card)
            caption.setTextFormat(Qt.TextFormat.PlainText)
            self.field_labels[field] = caption
            form.addRow(caption, self.values[field])
        self.qt_note = QLabel(self.card)
        self.qt_note.setObjectName("licences_qt_note")
        self.qt_note.setWordWrap(True)
        self.qt_note.setTextFormat(Qt.TextFormat.PlainText)
        self.full_text_button = QToolButton(self.card)
        self.full_text_button.setObjectName("licences_full_text_toggle")
        self.full_text_button.setCheckable(True)
        self.full_text_button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.full_text_button.setArrowType(Qt.ArrowType.RightArrow)
        self.copy_button = QPushButton(self.card)
        self.copy_button.setObjectName("licences_copy")
        self.copied_label = QLabel(self.card)
        self.copied_label.setObjectName("licences_copied")
        self.copied_label.setTextFormat(Qt.TextFormat.PlainText)
        self.text_view = QPlainTextEdit(self.card)
        self.text_view.setObjectName("licences_text")
        self.text_view.setReadOnly(True)
        self.text_view.setVisible(False)
        text_row = QHBoxLayout()
        text_row.addWidget(self.full_text_button)
        text_row.addStretch(1)
        text_row.addWidget(self.copied_label)
        text_row.addWidget(self.copy_button)
        card_layout = QVBoxLayout(self.card)
        card_layout.setContentsMargins(0, 0, 0, 0)
        card_layout.addWidget(self.name_label)
        card_layout.addLayout(form)
        card_layout.addWidget(self.qt_note)
        card_layout.addLayout(text_row)
        card_layout.addWidget(self.text_view, 1)
        card_layout.addStretch(0)
        self.close_button = QPushButton(self)
        self.close_button.setObjectName("licences_close")
        self.close_button.clicked.connect(self.accept)
        left = QVBoxLayout()
        left.addWidget(self.search)
        left.addWidget(self.tree, 1)
        body = QHBoxLayout()
        body.addLayout(left, 2)
        body.addWidget(self.card, 3)
        buttons = QHBoxLayout()
        buttons.addStretch(1)
        buttons.addWidget(self.close_button)
        layout = QVBoxLayout(self)
        layout.addLayout(body, 1)
        layout.addLayout(buttons)
        self._fill_tree()
        self.tree.header().setSectionResizeMode(0, self.tree.header().ResizeMode.Stretch)
        self.tree.header().setStretchLastSection(False)
        self.tree.expandAll()
        self.search.textChanged.connect(self._apply_filter)
        self.tree.currentItemChanged.connect(self._on_current)
        self.full_text_button.toggled.connect(self._on_toggle_text)
        self.copy_button.clicked.connect(self._copy)
        self._unsubscribe = ctx.translator.subscribe(lambda _: self.retranslate())
        self.finished.connect(self._save_and_detach)
        geometry = ctx.settings.get(keys.LICENCES_GEOMETRY)
        if not geometry or not self.restoreGeometry(geometry):
            self.resize(900, 560)
        self.retranslate()
        first = self._first_visible()
        if first is not None:
            self.tree.setCurrentItem(first)
        self._show_current()

    # ----- building -------------------------------------------------------------------------
    def _value_label(self, name: str) -> QLabel:
        label = QLabel(self.card)
        label.setObjectName(name)
        label.setWordWrap(True)
        label.setTextFormat(Qt.TextFormat.PlainText)
        label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        return label

    def _add_group(self, group: str) -> QTreeWidgetItem:
        item = QTreeWidgetItem(self.tree)
        item.setFlags(Qt.ItemFlag.ItemIsEnabled)
        item.setData(0, _COMPONENT_ROLE, group)
        return item

    def _fill_tree(self) -> None:
        for component in self._ctx.licences:
            item = QTreeWidgetItem(self._groups[component.group])
            item.setText(0, component.name)
            item.setText(1, self._licence_label(component.licence))
            item.setData(0, _COMPONENT_ROLE, component)

    # ----- behaviour ------------------------------------------------------------------------
    def retranslate(self) -> None:
        """Every text in the current language."""
        t = self._ctx.t
        self.setWindowTitle(t("licences.title"))
        self.search.setPlaceholderText(t("licences.search"))
        self.search.setAccessibleName(t("licences.search"))
        self.tree.setAccessibleName(t("licences.tree"))
        self.card.setAccessibleName(t("licences.card"))
        for group, item in self._groups.items():
            item.setText(0, t(f"licences.group.{group}"))
        for field, caption in self.field_labels.items():
            caption.setText(t(f"licences.field.{field}"))
            self.values[field].setAccessibleName(t(f"licences.field.{field}"))
        self.qt_note.setText(t("licences.qt_note"))
        self.full_text_button.setText(t("licences.full_text"))
        self.full_text_button.setAccessibleName(t("licences.full_text"))
        self.text_view.setAccessibleName(t("licences.text_view"))
        self.copy_button.setText(t("licences.copy"))
        self.copy_button.setAccessibleName(t("licences.copy"))
        self.close_button.setText(t("common.close"))
        component = self.selected()
        if component is not None:
            self.text_view.setPlainText(self._full_text(component))
        if self.copied_label.text():
            self.copied_label.setText(t("licences.copied"))
        for item in self._components():
            data = item.data(0, _COMPONENT_ROLE)
            if isinstance(data, Component):
                item.setText(1, self._licence_label(data.licence))
        if (component := self.selected()) is not None:
            self.values["licence"].setText(self._licence_label(component.licence))

    def _licence_label(self, licence: str) -> str:
        """An SPDX expression as it is; a ``LicenseRef-`` licence by its translated label."""
        if _LICENSE_REF in licence:
            key = _LICENCE_REF_KEYS.get(licence, licence.removeprefix(_LICENSE_REF).lower())
            return self._ctx.t(f"licences.ref.{key}")
        return licence

    def selected(self) -> Component | None:
        """The component whose card is shown."""
        item = self.tree.currentItem()
        # The stub says non-None, Qt returns None when nothing is current.
        has_item = isinstance(item, QTreeWidgetItem)  # pyright: ignore[reportUnnecessaryIsInstance]
        data = item.data(0, _COMPONENT_ROLE) if has_item else None
        return data if isinstance(data, Component) else None

    def select_component(self, component_id: str) -> None:
        """Select the component with this id (no effect when it is filtered out)."""
        for item in self._components():
            data = item.data(0, _COMPONENT_ROLE)
            if isinstance(data, Component) and data.id == component_id and not item.isHidden():
                self.tree.setCurrentItem(item)

    def _components(self) -> list[QTreeWidgetItem]:
        return [g.child(i) for g in self._groups.values() for i in range(g.childCount())]

    def _first_visible(self) -> QTreeWidgetItem | None:
        return next((c for c in self._components() if not c.isHidden()), None)

    def _apply_filter(self, text: str) -> None:
        needle = text.strip().casefold()
        for item in self._components():
            component = item.data(0, _COMPONENT_ROLE)
            hit = isinstance(component, Component) and (
                needle in component.name.casefold() or needle in component.licence.casefold()
            )
            item.setHidden(not hit)
        for group in self._groups.values():
            group.setHidden(all(group.child(i).isHidden() for i in range(group.childCount())))
        current = self.tree.currentItem()
        if not isinstance(current, QTreeWidgetItem) or current.isHidden():  # pyright: ignore[reportUnnecessaryIsInstance]
            first = self._first_visible()
            if first is not None:
                self.tree.setCurrentItem(first)
            else:
                self.tree.setCurrentIndex(QModelIndex())
        self._show_current()

    def _on_current(
        self, _current: QTreeWidgetItem | None, _previous: QTreeWidgetItem | None
    ) -> None:
        self._show_current()

    def _full_text(self, component: Component) -> str:
        parts = [self._ctx.licence_text(component.text)]
        parts.extend(
            f"{self._ctx.t('licences.extra_text', name=name)}\n\n{self._ctx.licence_text(name)}"
            for name in component.extra_texts
        )
        return "\n\n".join(parts)

    def _show_current(self) -> None:
        component = self.selected()
        self.card.setVisible(component is not None)
        self.copied_label.clear()
        if component is None:
            return
        self.name_label.setText(component.name)
        shown = {
            "licence": self._licence_label(component.licence),
            "version": self._ctx.version if component.version == "build" else component.version,
            "copyright": component.copyright,
            "source": component.source,
            "used": component.used,
        }
        for field, value in shown.items():
            self.values[field].setText(value)
        self.qt_note.setVisible(component.group == "qt")
        self.text_view.setPlainText(self._full_text(component))

    def _on_toggle_text(self, shown: bool) -> None:
        self.text_view.setVisible(shown)
        self.full_text_button.setArrowType(
            Qt.ArrowType.DownArrow if shown else Qt.ArrowType.RightArrow
        )

    def _copy(self) -> None:
        QGuiApplication.clipboard().setText(self.text_view.toPlainText())
        self.copied_label.setText(self._ctx.t("licences.copied"))

    def _save_and_detach(self, _result: int = 0) -> None:
        self._ctx.settings.set(keys.LICENCES_GEOMETRY, bytes(self.saveGeometry().data()))
        self._unsubscribe()
