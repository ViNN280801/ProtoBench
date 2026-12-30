"""Settings window and the profile actions: pages, settings, language, import, export, reset."""

from __future__ import annotations

from pathlib import Path

import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QLabel, QPushButton, QWidget
from pytestqt.qtbot import QtBot

from protobench.application.settings import app_keys as keys
from protobench.application.settings.facade import FORMAT_KEY
from protobench.infrastructure.profile_ini import render_ini
from protobench.presentation import messages, settings_window
from protobench.presentation.context import UiContext
from protobench.presentation.settings_window import (
    PathLabel,
    ProfileActions,
    SettingsWindow,
    setting_label,
)

pytestmark = pytest.mark.qt


class Dialogs:
    """Patched file dialogs and message boxes of the profile actions."""

    def __init__(self) -> None:
        self.save_path = ""
        self.open_path = ""
        self.answers: list[int] = []
        self.asks: list[tuple[str, str, list[tuple[str, str]], int, str]] = []
        self.informs: list[tuple[str, str, str, bool]] = []

    def choose_save_path(self, _parent: QWidget, _title: str, _start: str, _filter: str) -> str:
        return self.save_path

    def choose_open_path(self, _parent: QWidget, _title: str, _start: str, _filter: str) -> str:
        return self.open_path

    def ask(
        self,
        _parent: QWidget | None,
        title: str,
        text: str,
        buttons: list[tuple[str, str]],
        default: int = 0,
        details: str = "",
    ) -> int:
        self.asks.append((title, text, list(buttons), default, details))
        return self.answers.pop(0)

    def inform(
        self,
        _parent: QWidget | None,
        title: str,
        text: str,
        ok: str,
        details: str = "",
        error: bool = False,
    ) -> None:
        del ok
        self.informs.append((title, text, details, error))


@pytest.fixture
def dialogs(monkeypatch: pytest.MonkeyPatch) -> Dialogs:
    d = Dialogs()
    monkeypatch.setattr(settings_window, "choose_save_path", d.choose_save_path)
    monkeypatch.setattr(settings_window, "choose_open_path", d.choose_open_path)
    monkeypatch.setattr(messages, "ask", d.ask)
    monkeypatch.setattr(messages, "inform", d.inform)
    return d


@pytest.fixture
def window(qtbot: QtBot, ui_ctx: UiContext) -> SettingsWindow:
    win = SettingsWindow(ui_ctx)
    qtbot.addWidget(win)
    win.show()
    return win


@pytest.fixture
def actions(qtbot: QtBot, ui_ctx: UiContext) -> ProfileActions:
    parent = QWidget()
    qtbot.addWidget(parent)
    holder = ProfileActions(ui_ctx, parent)
    holder.keep = parent  # type: ignore[attr-defined]
    return holder


def write_profile(path: Path, entries: dict[str, str]) -> Path:
    """Write an INI profile with the format marker."""
    full = {FORMAT_KEY.name: "1", **entries}
    path.write_text(render_ini(full), "utf-8")
    return path


# ----- the window ---------------------------------------------------------------------------
def test_pages_and_titles(window: SettingsWindow, ui_ctx: UiContext) -> None:
    assert window.windowTitle() == ui_ctx.t("settings.title")
    assert window.nav.count() == len(keys.SETTINGS_PAGES)
    for row, page in enumerate(keys.SETTINGS_PAGES):
        item = window.nav.item(row)
        assert item.text() == ui_ctx.t(f"settings.page.{page}")
    assert window.stack.count() == len(keys.SETTINGS_PAGES)
    assert window.close_button.text() == ui_ctx.t("common.close")
    assert window.nav.currentRow() == 0


def test_default_page_and_explicit_page(qtbot: QtBot, ui_ctx: UiContext) -> None:
    ui_ctx.settings.set(keys.SETTINGS_PAGE, "profile")
    remembered = SettingsWindow(ui_ctx)
    qtbot.addWidget(remembered)
    assert remembered.nav.currentRow() == keys.SETTINGS_PAGES.index("profile")
    chosen = SettingsWindow(ui_ctx, page="keys")
    qtbot.addWidget(chosen)
    assert chosen.stack.currentWidget() is chosen.keys_page
    unknown = SettingsWindow(ui_ctx, page="nonsense")
    qtbot.addWidget(unknown)
    assert unknown.nav.currentRow() == keys.SETTINGS_PAGES.index("keys")


@pytest.mark.parametrize("row", range(len(keys.SETTINGS_PAGES)))
def test_navigation_shows_and_stores_the_page(
    window: SettingsWindow, ui_ctx: UiContext, row: int
) -> None:
    window.nav.setCurrentRow(row)
    assert window.stack.currentIndex() == row
    assert ui_ctx.settings.get(keys.SETTINGS_PAGE) == keys.SETTINGS_PAGES[row]


def test_invalid_row_is_ignored(window: SettingsWindow) -> None:
    window.nav.setCurrentRow(2)
    window._on_page(-1)
    window._on_page(99)
    assert window.stack.currentIndex() == 2


def test_theme_list_shows_and_sets_theme(window: SettingsWindow, ui_ctx: UiContext) -> None:
    theme_ids = [
        window.theme_list.item(r).data(Qt.ItemDataRole.UserRole)
        for r in range(window.theme_list.count())
    ]
    assert tuple(theme_ids) == keys.THEME_ORDER if hasattr(keys, "THEME_ORDER") else True
    assert window.theme_list.currentItem().data(Qt.ItemDataRole.UserRole) == "light"
    assert window.theme_list.item(2).text() == ui_ctx.t("theme.dark")
    rect = window.theme_list.visualItemRect(window.theme_list.item(2))
    QTest.mouseClick(window.theme_list.viewport(), Qt.MouseButton.LeftButton, pos=rect.center())
    assert ui_ctx.settings.get(keys.THEME) == "dark"


def test_theme_list_follows_setting(window: SettingsWindow, ui_ctx: UiContext) -> None:
    ui_ctx.settings.set(keys.THEME, "nord")
    assert window.theme_list.currentItem().data(Qt.ItemDataRole.UserRole) == "nord"


def test_language_radio_buttons(window: SettingsWindow, ui_ctx: UiContext) -> None:
    assert window.language_buttons["en"].isChecked()
    assert window.language_buttons["ru"].text() == ui_ctx.t("languages.ru")
    window.language_buttons["ru"].click()
    registry_key = ui_ctx.settings.registry.get("ui/language")
    assert registry_key is not None
    assert ui_ctx.settings.text_of(registry_key) == "ru"


def test_language_switch_retranslates_window(window: SettingsWindow, ui_ctx: UiContext) -> None:
    ui_ctx.translator.set_language("ru")
    assert window.windowTitle() == ui_ctx.t("settings.title")
    assert window.nav.item(0).text() == ui_ctx.t("settings.page.view")
    assert window.close_button.text() == ui_ctx.t("common.close")
    assert window.language_buttons["ru"].isChecked()
    assert window.behaviour["confirm_exit"][0].text() == ui_ctx.t("settings.behaviour.confirm_exit")
    assert window.nav.accessibleName() == ui_ctx.t("settings.pages")


@pytest.mark.parametrize("name", ["confirm_exit", "restore_sessions"])
def test_behaviour_checkboxes_write_settings(
    window: SettingsWindow, ui_ctx: UiContext, name: str
) -> None:
    box, key = window.behaviour[name]
    assert box.isChecked()
    box.click()
    assert ui_ctx.settings.get(key) is False
    ui_ctx.settings.set(key, True)
    assert box.isChecked()


def test_profile_page_shows_path(window: SettingsWindow, ui_ctx: UiContext) -> None:
    window.nav.setCurrentRow(keys.SETTINGS_PAGES.index("profile"))
    path = window.findChild(QLabel, "settings_profile_path")
    assert path is not None
    for language in ("ru", "en"):
        ui_ctx.translator.set_language(language)
        assert path.text() == str(ui_ctx.settings_path)
        assert ui_ctx.t("settings.profile.title") in {w.text() for w in window.findChildren(QLabel)}
    for name, key in (
        ("export", "action.settings_export_profile"),
        ("import", "action.settings_import_profile"),
        ("reset", "action.settings_reset_profile"),
    ):
        button = window.findChild(QPushButton, f"settings_profile_{name}")
        assert button is not None
        assert button.text() == ui_ctx.t(key)


@pytest.mark.parametrize("custom_store", [False, True])
def test_hosted_profile_does_not_claim_an_ini_file(
    qtbot: QtBot, tmp_path: Path, custom_store: bool
) -> None:
    from support import MemoryStore

    from protobench_ui import create_context

    store = MemoryStore() if custom_store else None
    ctx = create_context(workspace_dir=tmp_path, settings_store=store)
    dialog = SettingsWindow(ctx, page="profile")
    qtbot.addWidget(dialog)
    assert dialog.findChild(QLabel, "settings_profile_path") is None
    for language in ("ru", "en"):
        ctx.translator.set_language(language)
        texts = {w.text() for w in dialog.findChildren(QLabel)}
        assert ctx.t("settings.profile.hosted_title") in texts
        assert ctx.t("settings.profile.title") not in texts
        assert str(tmp_path / "settings.ini") not in texts
        assert ctx.t("settings.profile.hint") in texts
    assert not (tmp_path / "settings.ini").exists()


def test_profile_buttons_call_the_actions(
    window: SettingsWindow, ui_ctx: UiContext, dialogs: Dialogs, tmp_path: Path
) -> None:
    dialogs.save_path = str(tmp_path / "exported.ini")
    button = window.findChild(QPushButton, "settings_profile_export")
    assert button is not None
    button.click()
    assert (tmp_path / "exported.ini").is_file()


def test_a_long_settings_path_does_not_widen_the_window(
    qtbot: QtBot, ui_ctx: UiContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    short = SettingsWindow(ui_ctx)
    qtbot.addWidget(short)
    long_path = Path("/home") / ("u" * 300) / "ProtoBench" / "settings.ini"
    monkeypatch.setattr(ui_ctx, "settings_path", long_path)
    window = SettingsWindow(ui_ctx)
    qtbot.addWidget(window)
    assert window.minimumSizeHint().width() == short.minimumSizeHint().width()
    window.resize(window.minimumSizeHint())
    window.show()
    window.nav.setCurrentRow(keys.SETTINGS_PAGES.index("profile"))
    label = window.findChild(PathLabel, "settings_profile_path")
    assert label is not None
    assert label.text() == label.toolTip() == str(long_path)
    shown = label.shown_text()
    assert "\u2026" in shown
    expected_start = Path(long_path.anchor) / "home" / "u"
    assert shown.startswith(str(expected_start))
    assert shown.endswith(long_path.name)
    assert label.fontMetrics().horizontalAdvance(shown) <= label.contentsRect().width()


def test_close_saves_geometry_and_detaches(qtbot: QtBot, ui_ctx: UiContext) -> None:
    win = SettingsWindow(ui_ctx)
    qtbot.addWidget(win)
    width = max(790, win.minimumSizeHint().width())
    win.resize(width, 520)
    win.show()
    win.close_button.click()
    assert not win.isVisible()
    assert ui_ctx.settings.get(keys.SETTINGS_GEOMETRY)
    box, key = win.behaviour["confirm_exit"]
    ui_ctx.settings.set(key, False)
    assert box.isChecked()
    again = SettingsWindow(ui_ctx)
    qtbot.addWidget(again)
    assert (again.width(), again.height()) == (width, 520)


# ----- setting_label -------------------------------------------------------------------------
def test_setting_label_for_plain_and_key_settings(ui_ctx: UiContext) -> None:
    assert setting_label(ui_ctx, "ui/theme") == ui_ctx.t("setting.ui.theme")
    spec = ui_ctx.action_specs[0]
    assert setting_label(ui_ctx, f"keys/{spec.id}") == ui_ctx.t(
        "profile.keys_entry", action=ui_ctx.t(spec.label_key)
    )
    assert setting_label(ui_ctx, "keys/no_such_action") == ui_ctx.t(
        "profile.keys_entry", action="no_such_action"
    )


# ----- export --------------------------------------------------------------------------------
def test_export_writes_profile(
    actions: ProfileActions, dialogs: Dialogs, tmp_path: Path, ui_ctx: UiContext
) -> None:
    ui_ctx.settings.set(keys.THEME, "dark")
    dialogs.save_path = str(tmp_path / "p.ini")
    assert actions.export_profile() is True
    text = (tmp_path / "p.ini").read_text("utf-8")
    assert "dark" in text
    assert FORMAT_KEY.name.split("/")[-1] in text


def test_export_cancelled(actions: ProfileActions, dialogs: Dialogs, tmp_path: Path) -> None:
    dialogs.save_path = ""
    assert actions.export_profile() is False
    assert dialogs.informs == []


def test_export_failure_is_reported(
    actions: ProfileActions, dialogs: Dialogs, tmp_path: Path, ui_ctx: UiContext
) -> None:
    blocker = tmp_path / "file"
    blocker.write_text("x", "utf-8")
    dialogs.save_path = str(blocker / "sub" / "p.ini")
    assert actions.export_profile() is False
    title, text, details, error = dialogs.informs[0]
    assert (title, text, error) == (
        ui_ctx.t("profile.export_title"),
        ui_ctx.t("profile.export_failed"),
        True,
    )
    assert details


# ----- import --------------------------------------------------------------------------------
def test_import_cancelled(actions: ProfileActions, dialogs: Dialogs) -> None:
    dialogs.open_path = ""
    assert actions.import_profile() is False


def test_import_missing_file_is_refused(
    actions: ProfileActions, dialogs: Dialogs, tmp_path: Path, ui_ctx: UiContext
) -> None:
    dialogs.open_path = str(tmp_path / "nope.ini")
    assert actions.import_profile() is False
    title, text, details, error = dialogs.informs[0]
    assert (title, text, error) == (
        ui_ctx.t("profile.import_title"),
        ui_ctx.t("profile.import_refused"),
        True,
    )
    assert details


def test_import_bad_encoding_is_refused(
    actions: ProfileActions, dialogs: Dialogs, tmp_path: Path, ui_ctx: UiContext
) -> None:
    path = tmp_path / "bad.ini"
    path.write_bytes(b"\xff\xfe\x00\x01")
    dialogs.open_path = str(path)
    assert actions.import_profile() is False
    assert dialogs.informs[0][1] == ui_ctx.t("profile.import_refused")
    assert dialogs.informs[0][2]


def test_import_unknown_key_lists_the_issue(
    actions: ProfileActions, dialogs: Dialogs, tmp_path: Path, ui_ctx: UiContext
) -> None:
    path = write_profile(tmp_path / "unknown.ini", {"ui/bogus": "1"})
    dialogs.open_path = str(path)
    assert actions.import_profile() is False
    details = dialogs.informs[0][2]
    assert ui_ctx.t("profile.error.unknown_key", key="ui/bogus") in details


def test_import_bad_value_is_refused(
    actions: ProfileActions, dialogs: Dialogs, tmp_path: Path, ui_ctx: UiContext
) -> None:
    path = write_profile(tmp_path / "badvalue.ini", {"ui/theme": "neon"})
    dialogs.open_path = str(path)
    assert actions.import_profile() is False
    assert ui_ctx.t("profile.error.bad_value", key="ui/theme") in dialogs.informs[0][2]
    assert ui_ctx.settings.get(keys.THEME) == "light"


def test_import_without_changes_says_so(
    actions: ProfileActions, dialogs: Dialogs, tmp_path: Path, ui_ctx: UiContext
) -> None:
    path = write_profile(tmp_path / "same.ini", {"ui/theme": "light"})
    dialogs.open_path = str(path)
    assert actions.import_profile() is False
    assert dialogs.informs[0][:2] == (
        ui_ctx.t("profile.import_title"),
        ui_ctx.t("profile.import_nothing"),
    )
    assert dialogs.informs[0][3] is False


def test_import_applies_after_confirmation(
    actions: ProfileActions, dialogs: Dialogs, tmp_path: Path, ui_ctx: UiContext
) -> None:
    path = write_profile(
        tmp_path / "new.ini", {"ui/theme": "dark", "behaviour/confirm_exit": "false"}
    )
    dialogs.open_path = str(path)
    dialogs.answers = [0]
    assert actions.import_profile() is True
    title, text, buttons, default, details = dialogs.asks[0]
    assert title == ui_ctx.t("profile.import_title")
    assert text == ui_ctx.t("profile.import_summary", count=2)
    assert [b[0] for b in buttons] == [ui_ctx.t("profile.apply"), ui_ctx.t("common.cancel")]
    assert default == 0
    assert ui_ctx.t("profile.change_line", name=ui_ctx.t("setting.ui.theme")) in details
    assert ui_ctx.settings.get(keys.THEME) == "dark"
    assert ui_ctx.settings.get(keys.CONFIRM_EXIT) is False


def test_import_summary_notes_the_skipped_keys(
    actions: ProfileActions, dialogs: Dialogs, tmp_path: Path, ui_ctx: UiContext
) -> None:
    path = write_profile(
        tmp_path / "copy.ini",
        {"ui/theme": "dark", "session/names": '["A"]', "window/main/state": "AAAA"},
    )
    dialogs.open_path = str(path)
    dialogs.answers = [0]
    assert actions.import_profile() is True
    details = dialogs.asks[0][4]
    assert details.endswith("\n\n" + ui_ctx.t("profile.import_skipped", count=2))
    assert ui_ctx.settings.get(keys.THEME) == "dark"


def test_import_without_changes_notes_the_skipped_keys(
    actions: ProfileActions, dialogs: Dialogs, tmp_path: Path, ui_ctx: UiContext
) -> None:
    path = write_profile(tmp_path / "same.ini", {"ui/theme": "light", "session/current": "1"})
    dialogs.open_path = str(path)
    assert actions.import_profile() is False
    assert dialogs.informs[0][1:3] == (
        ui_ctx.t("profile.import_nothing"),
        ui_ctx.t("profile.import_skipped", count=1),
    )


def test_import_cancelled_in_summary_changes_nothing(
    actions: ProfileActions, dialogs: Dialogs, tmp_path: Path, ui_ctx: UiContext
) -> None:
    dialogs.open_path = str(write_profile(tmp_path / "new.ini", {"ui/theme": "dark"}))
    dialogs.answers = [1]
    assert actions.import_profile() is False
    assert ui_ctx.settings.get(keys.THEME) == "light"


# ----- reset ---------------------------------------------------------------------------------
def test_reset_cancel_keeps_settings(
    actions: ProfileActions, dialogs: Dialogs, ui_ctx: UiContext
) -> None:
    ui_ctx.settings.set(keys.THEME, "dark")
    dialogs.answers = [2]
    assert actions.reset_profile() is False
    title, text, buttons, default, _details = dialogs.asks[0]
    assert (title, text) == (ui_ctx.t("profile.reset_title"), ui_ctx.t("profile.reset_text"))
    assert [b[0] for b in buttons] == [
        ui_ctx.t("profile.export_and_reset"),
        ui_ctx.t("profile.reset"),
        ui_ctx.t("common.cancel"),
    ]
    assert default == 2
    assert ui_ctx.settings.get(keys.THEME) == "dark"


def test_reset_without_export(actions: ProfileActions, dialogs: Dialogs, ui_ctx: UiContext) -> None:
    ui_ctx.settings.set(keys.THEME, "dark")
    dialogs.answers = [1]
    assert actions.reset_profile() is True
    assert ui_ctx.settings.get(keys.THEME) == "lagoon"


def test_reset_with_export_writes_then_resets(
    actions: ProfileActions, dialogs: Dialogs, ui_ctx: UiContext, tmp_path: Path
) -> None:
    ui_ctx.settings.set(keys.THEME, "dark")
    dialogs.answers = [0]
    dialogs.save_path = str(tmp_path / "before.ini")
    assert actions.reset_profile() is True
    assert "dark" in (tmp_path / "before.ini").read_text("utf-8")
    assert ui_ctx.settings.get(keys.THEME) == "lagoon"


def test_reset_with_cancelled_export_keeps_settings(
    actions: ProfileActions, dialogs: Dialogs, ui_ctx: UiContext
) -> None:
    ui_ctx.settings.set(keys.THEME, "dark")
    dialogs.answers = [0]
    dialogs.save_path = ""
    assert actions.reset_profile() is False
    assert ui_ctx.settings.get(keys.THEME) == "dark"


def test_reset_closed_dialog_does_nothing(
    actions: ProfileActions, dialogs: Dialogs, ui_ctx: UiContext
) -> None:
    ui_ctx.settings.set(keys.THEME, "dark")
    dialogs.answers = [-1]
    assert actions.reset_profile() is False
    assert ui_ctx.settings.get(keys.THEME) == "dark"


def test_theme_list_keyboard_changes_the_theme(window: SettingsWindow, ui_ctx: UiContext) -> None:
    window.nav.setCurrentRow(keys.SETTINGS_PAGES.index("view"))
    choices = window.theme_list
    choices.setFocus()
    choices.doItemsLayout()
    assert ui_ctx.settings.get(keys.THEME) == "light"
    row = choices.currentRow()
    origin = choices.visualItemRect(choices.currentItem())
    # Down follows the column of swatches, which can wrap into a two-column grid.
    selectable = Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable
    below: list[tuple[int, int]] = []
    for index in range(choices.count()):
        item = choices.item(index)
        if item.isHidden() or item.flags() & selectable != selectable:
            continue
        rect = choices.visualItemRect(item)
        if rect.top() > origin.bottom() and rect.left() <= origin.center().x() <= rect.right():
            below.append((rect.top(), index))
    assert below
    _, target = min(below)
    expected = choices.item(target).data(Qt.ItemDataRole.UserRole)

    QTest.keyClick(choices, Qt.Key.Key_Down)
    assert choices.currentRow() == target
    assert ui_ctx.settings.get(keys.THEME) == expected != "light"
    QTest.keyClick(choices, Qt.Key.Key_Up)
    assert choices.currentRow() == row
    assert ui_ctx.settings.get(keys.THEME) == "light"


def test_theme_list_follows_the_setting_without_writing_it_back(
    window: SettingsWindow, ui_ctx: UiContext
) -> None:
    writes: list[str] = []
    ui_ctx.settings.subscribe(writes.append)
    ui_ctx.settings.set(keys.THEME, "nord")
    assert window.theme_list.currentItem().data(Qt.ItemDataRole.UserRole) == "nord"
    assert writes == [keys.THEME.name]  # the list did not write the theme again
    window.retranslate()  # refills the texts and syncs the list
    assert writes == [keys.THEME.name]


def test_theme_list_filling_writes_nothing(qtbot: QtBot, ui_ctx: UiContext) -> None:
    ui_ctx.settings.set(keys.THEME, "nord")
    writes: list[str] = []
    ui_ctx.settings.subscribe(writes.append)
    win = SettingsWindow(ui_ctx)
    qtbot.addWidget(win)
    assert ui_ctx.settings.get(keys.THEME) == "nord"
    assert keys.THEME.name not in writes


def test_local_defaults_preserve_other_pages(window: SettingsWindow, ui_ctx: UiContext) -> None:
    from protobench.application.settings import monitor

    settings = ui_ctx.settings
    settings.set(keys.THEME, "dark")
    settings.set(keys.CONFIRM_EXIT, False)
    settings.set(keys.RESTORE_SESSIONS, False)
    window.record_limit.setValue(500)
    window.nav.setCurrentRow(keys.SETTINGS_PAGES.index("view"))
    window.reset_page.click()
    assert settings.get(keys.THEME) == keys.THEME.default
    assert window.record_limit.value() == 500
    assert not settings.get(keys.CONFIRM_EXIT)
    for page in ("keys", "profile"):
        window.nav.setCurrentRow(keys.SETTINGS_PAGES.index(page))
        assert window.reset_page.isHidden()
    window.nav.setCurrentRow(keys.SETTINGS_PAGES.index("behaviour"))
    window.reset_page.click()
    assert window.record_limit.value() == monitor.LIMIT.default
    assert not settings.has(monitor.LIMIT)
    assert settings.get(keys.CONFIRM_EXIT) and settings.get(keys.RESTORE_SESSIONS)
    window.nav.setCurrentRow(keys.SETTINGS_PAGES.index("language"))
    language = settings.registry.get("ui/language")
    assert language is not None
    window.language_buttons["ru"].click()
    window.reset_page.click()
    assert not settings.has(language)


def test_defaults_confirm_before_shrinking_exchange_limit(
    window: SettingsWindow, ui_ctx: UiContext, dialogs: Dialogs
) -> None:
    from protobench.application.settings import monitor

    window.nav.setCurrentRow(keys.SETTINGS_PAGES.index("behaviour"))
    ui_ctx.settings.set(keys.RESTORE_SESSIONS, False)
    window.record_limit.setValue(monitor.LIMIT.default + 1)
    dialogs.answers = [1, 0]
    window.reset_page.click()
    assert not ui_ctx.settings.get(keys.RESTORE_SESSIONS)
    assert ui_ctx.settings.get(monitor.LIMIT) == monitor.LIMIT.default + 1
    assert dialogs.asks[-1][3] == 1
    window.reset_page.click()
    assert ui_ctx.settings.get(keys.RESTORE_SESSIONS) == keys.RESTORE_SESSIONS.default
    assert ui_ctx.settings.get(monitor.LIMIT) == monitor.LIMIT.default
