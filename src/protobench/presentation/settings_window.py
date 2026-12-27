"""Settings window: pages View, Language, Keys, Profile, Behaviour (UX70-UX73)."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from PySide6.QtCore import QSignalBlocker, QSize, Qt
from PySide6.QtGui import QPainter, QPaintEvent
from protobench.application.settings import monitor
from PySide6.QtWidgets import (
    QSpinBox,
    QButtonGroup,
    QCheckBox,
    QDialog,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QRadioButton,
    QStackedWidget,
    QStyle,
    QVBoxLayout,
    QWidget,
)

from protobench.application.settings import app_keys as keys
from protobench.application.settings.keys import SettingKey
from protobench.application.settings.profile import ProfileFormatError, ProfileImportError
from protobench.application.themes import THEME_ORDER
from protobench.presentation import messages
from protobench.presentation.context import UiContext
from protobench.presentation.shortcut_editor import ShortcutEditor


def choose_save_path(parent: QWidget, title: str, start: str, file_filter: str) -> str:
    """Save-file dialog (a function so that tests can replace it)."""
    return QFileDialog.getSaveFileName(parent, title, start, file_filter)[0]


def choose_open_path(parent: QWidget, title: str, start: str, file_filter: str) -> str:
    """Open-file dialog (a function so that tests can replace it)."""
    return QFileDialog.getOpenFileName(parent, title, start, file_filter)[0]


class PathLabel(QLabel):
    """A file path elided in the middle to the width it gets; the full path is the text and
    the tooltip. A long path (a long user name, a Windows profile) must not widen the window."""

    MIN_CHARS = 12

    def __init__(self, path: str, parent: QWidget) -> None:
        super().__init__(path, parent)
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.setToolTip(path)

    def minimumSizeHint(self) -> QSize:  # noqa: N802 - Qt override
        width = self.fontMetrics().horizontalAdvance("M") * self.MIN_CHARS
        return QSize(width, super().minimumSizeHint().height())

    def sizeHint(self) -> QSize:  # noqa: N802 - Qt override
        return self.minimumSizeHint()

    def shown_text(self) -> str:
        """The text as painted: elided in the middle to the label's width."""
        return self.fontMetrics().elidedText(
            self.text(), Qt.TextElideMode.ElideMiddle, self.contentsRect().width()
        )

    def paintEvent(self, event: QPaintEvent) -> None:  # noqa: N802 - Qt override
        del event
        painter = QPainter(self)
        self.style().drawItemText(
            painter,
            self.contentsRect(),
            int(self.alignment()),
            self.palette(),
            self.isEnabled(),
            self.shown_text(),
            self.foregroundRole(),
        )
        painter.end()


def setting_label(ctx: UiContext, name: str) -> str:
    """Translated name of a setting for the import summary."""
    if name.startswith(keys.KEYS_GROUP + "/"):
        action_id = name.split("/", 1)[1]
        spec = next((s for s in ctx.action_specs if s.id == action_id), None)
        label = ctx.t(spec.label_key) if spec else action_id
        return ctx.t("profile.keys_entry", action=label)
    return ctx.t("setting." + name.replace("/", "."))


class ProfileActions:
    """Export, validated import with a summary, and reset of the settings profile."""

    def __init__(self, ctx: UiContext, parent: QWidget) -> None:
        self._ctx = ctx
        self._parent = parent

    def _start(self) -> str:
        return str(Path.home() / "ProtoBench-profile.ini")

    def export_profile(self) -> bool:
        """Ask for a file and export; return True when written."""
        t = self._ctx.t
        path = choose_save_path(
            self._parent, t("profile.export_title"), self._start(), t("profile.filter")
        )
        if not path:
            return False
        try:
            self._ctx.profiles.export(Path(path))
        except OSError as exc:
            messages.inform(
                self._parent,
                t("profile.export_title"),
                t("profile.export_failed"),
                t("common.close"),
                details=str(exc.strerror or exc),
                error=True,
            )
            return False
        return True

    def import_profile(self) -> bool:
        """Ask for a file, check it, show what changes and apply on confirmation."""
        t = self._ctx.t
        path = choose_open_path(
            self._parent, t("profile.import_title"), self._start(), t("profile.filter")
        )
        if not path:
            return False
        try:
            plan = self._ctx.profiles.plan_import(Path(path))
        except ProfileFormatError as exc:
            self._refused([self._ctx.issue_text(exc.issue)])
            return False
        except ProfileImportError as exc:
            self._refused([self._ctx.issue_text(i) for i in exc.issues])
            return False
        except OSError as exc:
            self._refused([str(exc.strerror or exc)])
            return False
        note = [t("profile.import_skipped", count=len(plan.skipped))] if plan.skipped else []
        if not plan.changes:
            messages.inform(
                self._parent,
                t("profile.import_title"),
                t("profile.import_nothing"),
                t("common.close"),
                details="\n".join(note),
            )
            return False
        lines = [
            t("profile.change_line", name=setting_label(self._ctx, c.name)) for c in plan.changes
        ]
        if note:
            lines += ["", *note]
        answer = messages.ask(
            self._parent,
            t("profile.import_title"),
            t("profile.import_summary", count=len(plan.changes)),
            [(t("profile.apply"), "accept"), (t("common.cancel"), "reject")],
            default=0,
            details="\n".join(lines),
        )
        if answer != 0:
            return False
        self._ctx.profiles.apply(plan)
        return True

    def _refused(self, lines: list[str]) -> None:
        t = self._ctx.t
        messages.inform(
            self._parent,
            t("profile.import_title"),
            t("profile.import_refused"),
            t("common.close"),
            details="\n".join(lines),
            error=True,
        )

    def reset_profile(self) -> bool:
        """Reset with "Export and reset / Reset / Cancel" (product spec 14.7)."""
        t = self._ctx.t
        answer = messages.ask(
            self._parent,
            t("profile.reset_title"),
            t("profile.reset_text"),
            [
                (t("profile.export_and_reset"), "action"),
                (t("profile.reset"), "destructive"),
                (t("common.cancel"), "reject"),
            ],
            default=2,
        )
        if answer == 0 and not self.export_profile():
            return False
        if answer in (0, 1):
            self._ctx.profiles.reset()
            return True
        return False


class SettingsWindow(QDialog):
    """Changes apply at once. Defaults apply only to the current page."""

    def __init__(
        self, ctx: UiContext, parent: QWidget | None = None, page: str | None = None
    ) -> None:
        super().__init__(parent)
        self._ctx = ctx
        self.setObjectName("settings_window")
        self.nav = QListWidget(self)
        self.nav.setObjectName("settings_nav")
        self.stack = QStackedWidget(self)
        self._texts: list[tuple[Callable[[str], None], str]] = []
        self._build_view_page()
        self._build_language_page()
        self.keys_page = ShortcutEditor(ctx, self)
        self.stack.addWidget(self.keys_page)
        self._build_profile_page()
        self._build_behaviour_page()
        for _ in keys.SETTINGS_PAGES:
            self.nav.addItem(QListWidgetItem())
        self.close_button = QPushButton(self)
        self.close_button.setObjectName("settings_close")
        self.close_button.clicked.connect(self.accept)
        body = QHBoxLayout()
        body.addWidget(self.nav, 1)
        body.addWidget(self.stack, 4)
        self.reset_page = QPushButton(self)
        self.reset_page.setObjectName("settings_page_defaults")
        self.reset_page.setAutoDefault(False)
        self.reset_page.clicked.connect(self._reset_current_page)
        self._texts.append((self.reset_page.setText, "common.reset_defaults"))
        self._texts.append((self.reset_page.setToolTip, "settings.reset_page_tip"))
        buttons = QHBoxLayout()
        buttons.addWidget(self.reset_page)
        buttons.addStretch(1)
        buttons.addWidget(self.close_button)
        layout = QVBoxLayout(self)
        layout.addLayout(body)
        layout.addLayout(buttons)
        self.nav.currentRowChanged.connect(self._on_page)
        self._unsubscribe = [
            ctx.translator.subscribe(lambda _: self.retranslate()),
            ctx.settings.subscribe(lambda _: self.sync_from_settings()),
        ]
        self.finished.connect(self._save_and_detach)
        geometry = ctx.settings.get(keys.SETTINGS_GEOMETRY)
        if not geometry or not self.restoreGeometry(geometry):
            self.resize(820, 560)
        start = page if page in keys.SETTINGS_PAGES else ctx.settings.get(keys.SETTINGS_PAGE)
        self.retranslate()
        self.nav.setCurrentRow(keys.SETTINGS_PAGES.index(start))

    # ----- pages --------------------------------------------------------------------------
    def _page(self) -> tuple[QWidget, QVBoxLayout]:
        page = QWidget(self.stack)
        layout = QVBoxLayout(page)
        self.stack.addWidget(page)
        return page, layout

    def _label(self, parent: QWidget, key: str, role: str = "") -> QLabel:
        label = QLabel(parent)
        label.setWordWrap(True)
        label.setTextFormat(Qt.TextFormat.PlainText)
        if role:
            label.setProperty("role", role)
        self._texts.append((label.setText, key))
        return label

    def _build_view_page(self) -> None:
        page, layout = self._page()
        layout.addWidget(self._label(page, "settings.view.theme"))
        self.theme_list = QListWidget(page)
        self.theme_list.setObjectName("settings_theme_list")
        for theme_id in THEME_ORDER:
            item = QListWidgetItem()
            item.setData(Qt.ItemDataRole.UserRole, theme_id)
            self.theme_list.addItem(item)
        # Not itemClicked: the arrow keys move the current row without a click.
        self.theme_list.currentRowChanged.connect(self._on_theme_row)
        layout.addWidget(self.theme_list)

    def _build_language_page(self) -> None:
        page, layout = self._page()
        layout.addWidget(self._label(page, "settings.language.title"))
        self.language_group = QButtonGroup(page)
        self.language_buttons: dict[str, QRadioButton] = {}
        for lang in self._ctx.translator.languages():
            button = QRadioButton(page)
            button.setObjectName(f"settings_language_{lang}")
            self.language_buttons[lang] = button
            self.language_group.addButton(button)
            layout.addWidget(button)
            button.toggled.connect(self._language_toggler(lang))
        layout.addWidget(self._label(page, "settings.language.hint", "muted"))
        layout.addStretch(1)

    def _build_profile_page(self) -> None:
        page, layout = self._page()
        layout.addWidget(self._label(page, "settings.profile.title"))
        path = PathLabel(str(self._ctx.settings_path), page)
        path.setObjectName("settings_profile_path")
        layout.addWidget(path)
        layout.addWidget(self._label(page, "settings.profile.hint", "muted"))
        row = QHBoxLayout()
        # Kept on the window: PySide holds the connected bound methods weakly.
        self.profile_actions = actions = ProfileActions(self._ctx, self)
        for name, key, handler in (
            ("export", "action.settings_export_profile", actions.export_profile),
            ("import", "action.settings_import_profile", actions.import_profile),
            ("reset", "action.settings_reset_profile", actions.reset_profile),
        ):
            button = QPushButton(page)
            button.setObjectName(f"settings_profile_{name}")
            self._texts.append((button.setText, key))
            button.clicked.connect(handler)
            row.addWidget(button)
        row.addStretch(1)
        layout.addLayout(row)
        layout.addStretch(1)

    def _build_behaviour_page(self) -> None:
        page, layout = self._page()
        self.behaviour: dict[str, tuple[QCheckBox, SettingKey[bool]]] = {}
        for name, key, text_key in (
            ("confirm_exit", keys.CONFIRM_EXIT, "settings.behaviour.confirm_exit"),
            ("restore_sessions", keys.RESTORE_SESSIONS, "settings.behaviour.restore_sessions"),
        ):
            box = QCheckBox(page)
            box.setObjectName(f"settings_{name}")
            self._texts.append((box.setText, text_key))
            box.toggled.connect(self._behaviour_toggler(key))
            self.behaviour[name] = (box, key)
            layout.addWidget(box)
        self.record_limit = QSpinBox(page)
        self.record_limit.setRange(1, 2000000)
        self._texts.append((self.record_limit.setPrefix, "monitor.limit_label"))
        self._texts.append((self.record_limit.setAccessibleName, "monitor.limit_label"))
        self.record_limit.valueChanged.connect(
            lambda: self._ctx.settings.set(monitor.LIMIT, self.record_limit.value())
        )
        layout.addWidget(self.record_limit)
        layout.addStretch(1)

    def _language_toggler(self, code: str) -> Callable[[bool], None]:
        def toggled(on: bool) -> None:
            self._on_language(on, code)

        return toggled

    def _behaviour_toggler(self, key: SettingKey[bool]) -> Callable[[bool], None]:
        def toggled(on: bool) -> None:
            self._ctx.settings.set(key, on)

        return toggled

    # ----- behaviour ------------------------------------------------------------------------
    def retranslate(self) -> None:
        """Every text in the current language."""
        t = self._ctx.t
        self.setWindowTitle(t("settings.title"))
        for row, page in enumerate(keys.SETTINGS_PAGES):
            self.nav.item(row).setText(t(f"settings.page.{page}"))
        for setter, key in self._texts:
            setter(t(key))
        for row in range(self.theme_list.count()):
            item = self.theme_list.item(row)
            item.setText(t(f"theme.{item.data(Qt.ItemDataRole.UserRole)}"))
        for lang, button in self.language_buttons.items():
            button.setText(t(f"languages.{lang}"))
        self.close_button.setText(t("common.close"))
        self.nav.setAccessibleName(t("settings.pages"))
        self.theme_list.setAccessibleName(t("settings.view.theme"))
        self.keys_page.retranslate()
        self._fit_nav()

    def _fit_nav(self) -> None:
        """The page list is as wide as its longest entry in the current language."""
        self.nav.setMinimumWidth(
            self.nav.sizeHintForColumn(0)
            + 2 * self.nav.frameWidth()
            + self.nav.style().pixelMetric(QStyle.PixelMetric.PM_ScrollBarExtent) // 2
        )
        self.sync_from_settings()

    def sync_from_settings(self) -> None:
        """Show the stored values."""
        settings = self._ctx.settings
        theme = settings.get(keys.THEME)
        self.theme_list.blockSignals(True)  # showing the theme must not write it back
        for row in range(self.theme_list.count()):
            item = self.theme_list.item(row)
            if item.data(Qt.ItemDataRole.UserRole) == theme:
                self.theme_list.setCurrentRow(row)
        self.theme_list.blockSignals(False)
        button = self.language_buttons.get(self._ctx.translator.language)
        if button is not None and not button.isChecked():
            button.blockSignals(True)
            button.setChecked(True)
            button.blockSignals(False)
        with QSignalBlocker(self.record_limit):
            self.record_limit.setValue(settings.get(monitor.LIMIT))
        for box, key in self.behaviour.values():
            box.blockSignals(True)
            box.setChecked(settings.get(key))
            box.blockSignals(False)

    def _on_language(self, on: bool, code: str) -> None:
        if on:
            self._ctx.settings.set(keys.language_key(code), code)

    def _on_theme_row(self, row: int) -> None:
        item = self.theme_list.item(row) if row >= 0 else None
        if item is not None:
            self._ctx.settings.set(keys.THEME, str(item.data(Qt.ItemDataRole.UserRole)))

    def _reset_current_page(self) -> None:
        settings = self._ctx.settings
        page = keys.SETTINGS_PAGES[self.stack.currentIndex()]
        if page == "view":
            settings.reset(keys.THEME)
        elif page == "language":
            language = settings.registry.get("ui/language")
            if language is not None:
                settings.reset(language)
        elif page == "behaviour":
            if settings.get(monitor.LIMIT) > monitor.LIMIT.default:
                t = self._ctx.t
                answer = messages.ask(
                    self,
                    t("settings.page.behaviour"),
                    t("settings.confirm_limit_reset", limit=monitor.LIMIT.default),
                    [(t("profile.reset"), "destructive"), (t("common.cancel"), "reject")],
                    default=1,
                )
                if answer != 0:
                    return
            for _, key in self.behaviour.values():
                settings.reset(key)
            settings.reset(monitor.LIMIT)

    def _on_page(self, row: int) -> None:
        if 0 <= row < len(keys.SETTINGS_PAGES):
            self.stack.setCurrentIndex(row)
            self.reset_page.setVisible(
                keys.SETTINGS_PAGES[row] in ("view", "language", "behaviour")
            )
            self._ctx.settings.set(keys.SETTINGS_PAGE, keys.SETTINGS_PAGES[row])

    def _save_and_detach(self, _result: int = 0) -> None:
        self._ctx.settings.set(keys.SETTINGS_GEOMETRY, bytes(self.saveGeometry().data()))
        for unsubscribe in self._unsubscribe:
            unsubscribe()
        self._unsubscribe.clear()
        self.keys_page.detach()
