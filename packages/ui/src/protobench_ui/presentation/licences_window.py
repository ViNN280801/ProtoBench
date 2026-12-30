"""Licences window: components grouped in a tree, a card with the licence text (UX88)."""

from __future__ import annotations

from PySide6.QtCore import QModelIndex, QSignalBlocker, QSize, Qt
from PySide6.QtGui import QGuiApplication, QResizeEvent
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QFrame,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QToolButton,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from protobench_ui.application.licence_modules import MODULE_IDS, ModuleLicences, display_modules
from protobench_ui.application.licences import GROUPS, Component, LicencesError
from protobench_ui.application.settings import app_keys as keys
from protobench_ui.presentation.areas.workspace_cards import WorkspaceCard
from protobench_ui.presentation.connection.device_text import literal_tooltip
from protobench_ui.presentation.context import UiContext

_FIELDS = ("licence", "version", "modules", "copyright", "source", "used")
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
_OWNERS = {"protobench": "desktop", **{f"protobench-{name}": name for name in MODULE_IDS[1:]}}


class _ComponentTree(QTreeWidget):
    """Reserve room for module names while keeping short licence identifiers readable."""

    def __init__(self, parent: QWidget, names: tuple[str, ...]) -> None:
        super().__init__(parent)
        self._names = names
        self.setColumnCount(2)
        self.setHeaderHidden(True)
        self.setTextElideMode(Qt.TextElideMode.ElideMiddle)
        self.header().setSectionResizeMode(0, self.header().ResizeMode.Stretch)
        self.header().setStretchLastSection(False)
        self._automatic_width = self.columnWidth(1)

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        if self.columnWidth(1) != self._automatic_width:
            return
        metrics = self.fontMetrics()
        char = metrics.averageCharWidth()
        longest = max((metrics.horizontalAdvance(name) for name in self._names), default=0)
        remaining = self.viewport().width() - 2 * self.indentation() - longest - 2 * char
        self.setColumnWidth(1, min(19 * char, max(12 * char, remaining)))
        self._automatic_width = self.columnWidth(1)


class LicencesWindow(QDialog):
    """Help, Licences: search, grouped components, the card of the selected one."""

    def __init__(self, ctx: UiContext, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._ctx = ctx
        self.setObjectName("licences_window")
        try:
            self._modules = {m.id: m for m in display_modules(ctx.licences)}
        except LicencesError:
            # Keep all available notices accessible, without guessing their scope.
            self._modules = {}
        filters = self._build_filters()
        self._build_tree()
        self._build_details()
        self.status = QLabel(self)
        self.status.setObjectName("licences_status")
        self.status.setProperty("role", "muted" if self._modules else "danger")
        self.status.setWordWrap(True)
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.close_button = QPushButton(self)
        self.close_button.setObjectName("licences_close")
        self.close_button.setAutoDefault(False)
        self.close_button.clicked.connect(self.accept)
        body = QHBoxLayout()
        body.addWidget(self.tree, 3)
        body.addWidget(self.details, 4)
        body.addWidget(self.empty, 4)
        buttons = QHBoxLayout()
        buttons.addWidget(self.status, 1)
        buttons.addWidget(self.copied_label)
        buttons.addWidget(self.close_button)
        layout = QVBoxLayout(self)
        layout.addLayout(filters)
        layout.addLayout(body, 1)
        layout.addLayout(buttons)
        self._unsubscribe = ctx.translator.subscribe(lambda _: self.retranslate())
        self.finished.connect(self._save_and_detach)
        geometry = ctx.settings.get(keys.LICENCES_GEOMETRY)
        if not geometry or not self.restoreGeometry(geometry):
            self.resize(900, 560)
        self.retranslate()
        self.module.currentIndexChanged.connect(self._change_module)
        self.search.textChanged.connect(self._apply_filter)
        self.search.returnPressed.connect(self.tree.setFocus)
        self.reset.clicked.connect(self._reset_filters)
        self.tree.currentItemChanged.connect(self._show_current)
        self.copy_button.clicked.connect(self._copy)
        self.search.setFocus()

    def _build_filters(self) -> QHBoxLayout:
        self.module_label = QLabel(self)
        self.module = QComboBox(self)
        self.module.setObjectName("licences_module")
        self.module_label.setBuddy(self.module)
        self.module.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToContents)
        self.module.addItem("", keys.LICENCES_MODULE.default)
        for module in self._modules.values():
            self.module.addItem(module.component.name, module.id)
        self.module.setEnabled(bool(self._modules))
        saved = self._ctx.settings.get(keys.LICENCES_MODULE)
        self.module.setCurrentIndex(max(0, self.module.findData(saved)))
        self.search = QLineEdit(self)
        self.search.setObjectName("licences_search")
        self.search.setClearButtonEnabled(True)
        self.reset = QPushButton(self)
        self.reset.setObjectName("licences_reset")
        self.reset.setAutoDefault(False)
        filters = QHBoxLayout()
        filters.addWidget(self.module_label)
        filters.addWidget(self.module)
        filters.addWidget(self.search, 1)
        filters.addWidget(self.reset)
        return filters

    def _build_tree(self) -> None:
        names = tuple(c.name for c in self._ctx.licences if c.id in _OWNERS)
        self.tree = _ComponentTree(self, names)
        self.tree.setObjectName("licences_tree")
        self._groups: dict[str, QTreeWidgetItem] = {}

    def _build_details(self) -> None:
        self.empty = QLabel(self)
        self.empty.setWordWrap(True)
        self.empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.empty.setProperty("role", "muted")
        self.details = QScrollArea(self)
        self.details.setWidgetResizable(True)
        self.details.setFrameShape(QFrame.Shape.NoFrame)
        self.card = WorkspaceCard(self.details)
        self.card.expand()
        self.card.setObjectName("licences_card")
        self.name_label = self._value_label("licences_name")
        self.name_label.setProperty("role", "eyebrow")
        self.values: dict[str, QLabel] = {f: self._value_label(f"licences_{f}") for f in _FIELDS}
        self.field_labels: dict[str, QLabel] = {}
        form = QFormLayout()
        form.setVerticalSpacing(self.fontMetrics().height() * 2 // 3)
        form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)
        for field in _FIELDS:
            caption = QLabel(self.card)
            caption.setProperty("role", "muted")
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
        self.full_text_button.toggled.connect(self._on_toggle_text)
        self.full_text_button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.full_text_button.setArrowType(Qt.ArrowType.RightArrow)
        self.copy_button = QPushButton(self.card)
        self.copy_button.setObjectName("licences_copy")
        self.copy_button.setAutoDefault(False)
        self.copied_label = QLabel(self)
        self.copied_label.setObjectName("licences_copied")
        self.copied_label.setTextFormat(Qt.TextFormat.PlainText)
        self.text_view = QPlainTextEdit(self.card)
        self.text_view.setObjectName("licences_text")
        self.text_view.setReadOnly(True)
        self.text_view.setMinimumHeight(5 * self.text_view.fontMetrics().lineSpacing())
        self.text_view.setVisible(False)
        text_row = QHBoxLayout()
        text_row.addWidget(self.full_text_button)
        text_row.addStretch(1)
        text_row.addWidget(self.copy_button)
        card_layout = self.card.body
        card_layout.setSpacing(self.fontMetrics().height())
        card_layout.addWidget(self.name_label)
        card_layout.addLayout(form)
        card_layout.addWidget(self.qt_note)
        card_layout.addLayout(text_row)
        card_layout.addWidget(self.text_view, 1)
        card_layout.addStretch(0)
        self.details.setWidget(self.card)

    def _value_label(self, name: str) -> QLabel:
        label = QLabel(self.card)
        label.setObjectName(name)
        label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        label.setWordWrap(True)
        label.setTextFormat(Qt.TextFormat.PlainText)
        label.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
            | Qt.TextInteractionFlag.TextSelectableByKeyboard
        )
        return label

    def _fill_tree(self) -> None:
        scope = self._modules.get(self.module.currentData())
        components = self._ctx.licences if scope is None else scope.components
        if scope is not None:
            components = (scope.component, *(c for c in components if c != scope.component))
        line = self.tree.fontMetrics().height()
        heading = self.tree.font()
        heading.setBold(True)
        with QSignalBlocker(self.tree):
            self.tree.clear()
            self._groups.clear()
            for group in GROUPS:
                members = [c for c in components if c.group == group]
                if not members:
                    continue
                parent = QTreeWidgetItem(self.tree)
                parent.setFlags(Qt.ItemFlag.ItemIsEnabled)
                parent.setFirstColumnSpanned(True)
                parent.setFont(0, heading)
                parent.setSizeHint(0, QSize(0, 2 * line))
                parent.setText(0, self._ctx.t(f"licences.group.{group}"))
                self._groups[group] = parent
                for component in members:
                    item = QTreeWidgetItem(parent)
                    item.setSizeHint(0, QSize(0, 3 * line // 2))
                    item.setText(0, component.name)
                    item.setText(1, self._licence_label(component.licence))
                    item.setToolTip(0, literal_tooltip(component.name))
                    item.setToolTip(1, literal_tooltip(item.text(1)))
                    item.setData(0, _COMPONENT_ROLE, component)
            self.tree.expandAll()
        self._apply_filter()

    def _change_module(self) -> None:
        self._ctx.settings.set(keys.LICENCES_MODULE, self.module.currentData())
        self._fill_tree()

    def _reset_filters(self) -> None:
        with QSignalBlocker(self.search), QSignalBlocker(self.module):
            self.search.clear()
            self.module.setCurrentIndex(0)
        self._ctx.settings.reset(keys.LICENCES_MODULE)
        self._fill_tree()
        self.search.setFocus()

    # ----- behaviour ------------------------------------------------------------------------
    def retranslate(self) -> None:
        """Every text in the current language."""
        t = self._ctx.t
        self.setWindowTitle(t("licences.title"))
        self.module_label.setText(t("licences.module"))
        self.module.setAccessibleName(t("licences.module"))
        self.module.setItemText(0, t("licences.all"))
        if "desktop" in self._modules:
            self.module.setItemText(self.module.findData("desktop"), t("licences.desktop"))
        self.reset.setText(t("licences.reset"))
        self.reset.setAccessibleName(t("licences.reset"))
        self.search.setPlaceholderText(t("licences.search"))
        self.search.setAccessibleName(t("licences.search"))
        self.tree.setAccessibleName(t("licences.tree"))
        self.details.setAccessibleName(t("licences.card"))
        self.card.setAccessibleName(t("licences.card"))
        for group, item in self._groups.items():
            item.setText(0, t(f"licences.group.{group}"))
        for field, caption in self.field_labels.items():
            caption.setText(t(f"licences.field.{field}"))
            self.values[field].setAccessibleName(t(f"licences.field.{field}"))
        embedded = "ui" in self._modules and "desktop" not in self._modules
        self.qt_note.setText(t("licences.qt_ui_note" if embedded else "licences.qt_note"))
        self.full_text_button.setText(t("licences.full_text"))
        self.full_text_button.setAccessibleName(t("licences.full_text"))
        self.text_view.setAccessibleName(t("licences.text_view"))
        self.copy_button.setText(t("licences.copy"))
        self.copy_button.setAccessibleName(t("licences.copy"))
        self.close_button.setText(t("common.close"))
        if not self._groups:
            self._fill_tree()
            return
        for item in self._components():
            data = item.data(0, _COMPONENT_ROLE)
            if isinstance(data, Component):
                item.setText(1, self._licence_label(data.licence))
                item.setToolTip(1, literal_tooltip(item.text(1)))
        copied = bool(self.copied_label.text())
        self._apply_filter()
        if copied and self.copy_button.isEnabled():
            self.copied_label.setText(t("licences.copied"))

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
                item.parent().setExpanded(True)
                self.tree.setCurrentItem(item)

    def _components(self) -> list[QTreeWidgetItem]:
        return [g.child(i) for g in self._groups.values() for i in range(g.childCount())]

    def _apply_filter(self) -> None:
        needle = self.search.text().strip().casefold()
        items = self._components()
        visible: list[QTreeWidgetItem] = []
        with QSignalBlocker(self.tree):
            for item in items:
                component = item.data(0, _COMPONENT_ROLE)
                hit = isinstance(component, Component) and any(
                    needle in field.casefold()
                    for field in (
                        component.id,
                        component.name,
                        component.source,
                        component.licence,
                        item.text(1),
                    )
                )
                item.setHidden(not hit)
                if hit:
                    visible.append(item)
            for group in self._groups.values():
                group.setHidden(all(group.child(i).isHidden() for i in range(group.childCount())))
                if needle:
                    group.setExpanded(True)
            if not visible:
                self.tree.setCurrentIndex(QModelIndex())
            elif self.tree.currentItem() not in visible:
                self.tree.setCurrentItem(visible[0])
        self.tree.setVisible(bool(visible))
        self.status.setText(
            self._ctx.t("licences.status", shown=len(visible), total=len(items))
            if self._modules
            else self._ctx.t("licences.incomplete")
        )
        self.reset.setEnabled(bool(self.search.text()) or self.module.currentIndex() > 0)
        self._show_current()

    def _roles(self, module: ModuleLicences, component: Component) -> list[str]:
        t = self._ctx.t
        roles: list[str] = []
        if component == module.component:
            roles.append(t("licences.own"))
        elif component in module.direct:
            roles.append(t("licences.direct"))
        elif component in module.transitive:
            roles.append(t("licences.transitive"))
        elif component in module.bundled:
            roles.append(t("licences.bundled"))
        for feature in (*module.extras, *module.conditional):
            if component not in feature.components:
                continue
            scope = (
                t("licences.optional", extra=feature.name)
                if feature in module.extras
                else t("licences.conditional")
            )
            relation = (
                t("licences.direct") if component in feature.direct else t("licences.transitive")
            )
            role = f"{scope} · {relation}"
            if feature.marker:
                role = f"{role} ({feature.marker})"
            roles.append(role)
        return roles

    def _membership(self, component: Component) -> str:
        """Group shared roles, leading with the selected module or the owner."""
        selected = self.module.currentData()
        modules = sorted(
            self._modules.values(),
            key=lambda m: (m.id != selected, m.component != component),
        )
        by_role: dict[str, list[str]] = {}
        for module in modules:
            name = self.module.itemText(self.module.findData(module.id))
            for role in self._roles(module, component):
                by_role.setdefault(role, []).append(name)
        return "\n".join(f"{role} · {', '.join(names)}" for role, names in by_role.items())

    def _full_text(self, component: Component) -> str:
        def notice(name: str) -> str:
            source = self._ctx.licence_text(name)
            if not source.strip():
                raise LicencesError(name)
            return source

        parts = [notice(component.text)]
        parts.extend(
            f"{self._ctx.t('licences.extra_text', name=name)}\n\n{notice(name)}"
            for name in component.extra_texts
        )
        return "\n\n".join(parts)

    def _show_current(self) -> None:
        component = self.selected()
        self.details.setVisible(component is not None)
        self.empty.setVisible(component is None)
        self.copied_label.clear()
        if component is None:
            self.empty.setText(
                self._ctx.t("licences.no_matches")
                if self.search.text().strip()
                else self._ctx.t("licences.select")
            )
            self.text_view.clear()
            self.copy_button.setEnabled(False)
            return
        self.details.verticalScrollBar().setValue(0)
        self.name_label.setText(component.name)
        owner = _OWNERS.get(component.id)
        shown = {
            "licence": self._licence_label(component.licence),
            "version": self._ctx.version if component.version == "build" else component.version,
            "modules": self._membership(component),
            "copyright": component.copyright,
            "source": component.source,
            "used": self._ctx.t(f"licences.purpose.{owner}") if owner else component.used,
        }
        for field, value in shown.items():
            self.values[field].setText(value)
            self.values[field].setVisible(bool(value))
            self.field_labels[field].setVisible(bool(value))
        self.qt_note.setVisible(component.group == "qt")
        try:
            text = self._full_text(component)
        except (LicencesError, OSError, UnicodeError):
            self.text_view.setPlainText(self._ctx.t("licences.unavailable"))
            self.copy_button.setEnabled(False)
            self.full_text_button.setChecked(True)
        else:
            self.text_view.setPlainText(text)
            self.copy_button.setEnabled(True)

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
