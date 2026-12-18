"""Profile manager: create, duplicate, rename, delete, export, import, restore (UX26, UX33)."""

from __future__ import annotations

from collections.abc import Callable

from PySide6.QtWidgets import (
    QDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from protobench.presentation.context import UiContext

# (name, icon, needs a selected profile)
ACTIONS = (
    ("new", "conn-profile", False),
    ("duplicate", "duplicate", True),
    ("rename", "save-as", True),
    ("delete", "delete", True),
)
DETAILS = ("name", "channel", "last_used", "file", "copies")
DETAIL_ACTIONS = (
    ("export", "profile-export", True),
    ("import", "profile-import", False),
    ("restore", "profile-reset", True),
)


class ProfilesWindow(QDialog):
    """Manager of connection profiles (UX26, UX33); the list stays empty in the mock-up."""

    def __init__(
        self,
        ctx: UiContext,
        parent: QWidget | None = None,
        on_not_implemented: Callable[[], None] | None = None,
    ) -> None:
        super().__init__(parent)
        self._ctx = ctx
        self._on_not_implemented = on_not_implemented
        self.setObjectName("profiles_window")
        self.search = QLineEdit(self)
        self.search.setObjectName("profiles_search")
        self.search.setClearButtonEnabled(True)
        self.profiles = QListWidget(self)
        self.profiles.setObjectName("profiles_list")
        self._empty = QLabel(self)
        self._empty.setProperty("role", "muted")
        self._empty.setWordWrap(True)
        self.buttons: dict[str, QPushButton] = {}
        left = QVBoxLayout()
        left.addWidget(self.search)
        left.addWidget(self.profiles, 1)
        left.addWidget(self._empty)
        row = QHBoxLayout()
        for name, _icon, needs_profile in ACTIONS:
            row.addWidget(self._button(name, needs_profile))
        left.addLayout(row)

        self.details: dict[str, QLineEdit] = {}
        self._detail_labels: dict[str, QLabel] = {}
        form = QFormLayout()
        form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)
        for name in DETAILS:
            field = QLineEdit(self)
            field.setObjectName(f"profiles_detail_{name}")
            field.setReadOnly(True)
            label = QLabel(self)
            label.setBuddy(field)
            self.details[name] = field
            self._detail_labels[name] = label
            form.addRow(label, field)
        detail_actions = QHBoxLayout()
        for name, _icon, needs_profile in DETAIL_ACTIONS:
            detail_actions.addWidget(self._button(name, needs_profile))
        detail_actions.addStretch(1)
        right = QVBoxLayout()
        right.addLayout(form)
        right.addLayout(detail_actions)
        right.addStretch(1)

        body = QHBoxLayout()
        body.addLayout(left, 1)
        body.addLayout(right, 2)
        self.close_button = QPushButton(self)
        self.close_button.setObjectName("profiles_close")
        self.close_button.setDefault(True)
        self.close_button.clicked.connect(self.accept)
        footer = QHBoxLayout()
        footer.addStretch(1)
        footer.addWidget(self.close_button)
        layout = QVBoxLayout(self)
        layout.addLayout(body, 1)
        layout.addLayout(footer)
        self.retranslate()

    def _button(self, name: str, needs_profile: bool) -> QPushButton:
        button = QPushButton(self)
        button.setObjectName(f"profiles_{name}")
        button.setEnabled(not needs_profile)
        button.clicked.connect(self._not_implemented)
        self.buttons[name] = button
        return button

    def _not_implemented(self) -> None:
        if self._on_not_implemented is not None:
            self._on_not_implemented()

    def retranslate(self) -> None:
        """Every text in the current language."""
        t = self._ctx.t
        self.setWindowTitle(t("profiles_window.title"))
        self.search.setPlaceholderText(t("profiles_window.search"))
        self.search.setAccessibleName(t("profiles_window.search"))
        self.profiles.setAccessibleName(t("profiles_window.title"))
        self._empty.setText(t("profiles_window.empty"))
        for name, icon, needs_profile in ACTIONS:
            self._set_button(name, icon, needs_profile)
        for name, icon, needs_profile in DETAIL_ACTIONS:
            self._set_button(name, icon, needs_profile)
        for name in DETAILS:
            self._detail_labels[name].setText(t(f"profiles_window.detail.{name}"))
            self.details[name].setAccessibleName(t(f"profiles_window.detail.{name}"))
        self.close_button.setText(t("common.close"))

    def _set_button(self, name: str, icon: str, needs_profile: bool) -> None:
        t = self._ctx.t
        button = self.buttons[name]
        button.setText(t(f"profiles_window.{name}"))
        if icon:
            button.setIcon(self._ctx.icons.icon(icon))
        button.setToolTip(t("profiles_window.select_reason") if needs_profile else "")
