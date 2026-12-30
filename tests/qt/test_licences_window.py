"""Licences window: card, search, Qt note, full text, copy, language, geometry."""

from __future__ import annotations

from pathlib import Path
from random import Random

import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QTreeWidgetItem
from pytestqt.qtbot import QtBot

from protobench import resource_files
from protobench.application.licences import LicencesError
from protobench.presentation.context import UiContext
from protobench.presentation.licences_window import LicencesWindow

pytestmark = pytest.mark.qt


@pytest.fixture
def ctx(qtbot: QtBot, ui_ctx: UiContext) -> UiContext:
    """English and Light whatever the host locale: the tests compare with the English
    title (a fresh profile would follow the system language)."""
    return ui_ctx


@pytest.fixture
def window(qtbot: QtBot, ctx: UiContext) -> LicencesWindow:
    win = LicencesWindow(ctx)
    qtbot.addWidget(win)
    win.show()
    return win


def groups(window: LicencesWindow) -> list[QTreeWidgetItem]:
    """Top-level group items of the tree."""
    items = (window.tree.topLevelItem(i) for i in range(window.tree.topLevelItemCount()))
    return [i for i in items if i is not None]


def resource_text(ctx: UiContext, name: str) -> str:
    return ctx.licence_text(name).replace("\r\n", "\n")


def test_context_licence_text_refuses_parent_traversal(
    ctx: UiContext, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    root = tmp_path / "resources"
    (root / "licences").mkdir(parents=True)
    (root / "outside.txt").write_text("outside", encoding="utf-8")
    monkeypatch.setattr(resource_files, "resources_dir", lambda: root)

    with pytest.raises(LicencesError):
        ctx.licence_text("../outside.txt")


def test_first_component_selected(window: LicencesWindow, ctx: UiContext) -> None:
    current = window.selected()
    assert current is not None
    assert current == ctx.licences[0]
    assert window.name_label.text() == current.name
    assert window.values["licence"].text() == current.licence
    assert window.values["version"].text() == ctx.version
    assert window.windowTitle() == ctx.t("licences.title")


def test_search_filters(window: LicencesWindow, ctx: UiContext) -> None:
    window.search.setText("zzzz-no-such")
    assert window.selected() is None
    assert not window.card.isVisible()
    assert all(g.isHidden() for g in groups(window))
    window.search.setText("lgpl-3")
    shown = groups(window)
    visible = [g for g in shown if not g.isHidden()]
    assert len(visible) == 1
    selected = window.selected()
    assert selected is not None
    assert selected.group == "qt"
    assert window.card.isVisible()
    window.search.clear()
    assert not any(g.isHidden() for g in shown)


def test_qt_note_only_for_qt(window: LicencesWindow, ctx: UiContext) -> None:
    qt = next(c for c in ctx.licences if c.group == "qt")
    other = next(c for c in ctx.licences if c.group != "qt")
    for target, shown in ((qt, True), (other, False)):
        window.select_component(target.id)
        assert window.qt_note.isVisible() is shown
    assert window.qt_note.text() == ctx.t("licences.qt_note")


def test_qt_note_is_scoped_to_desktop_packaging(window: LicencesWindow, ctx: UiContext) -> None:
    window.module.setCurrentIndex(window.module.findData("desktop"))
    window.select_component("pyside6")
    for language in ("ru", "en"):
        ctx.translator.set_language(language)
        assert window.qt_note.isVisible()
        note = window.qt_note.text()
        assert note == ctx.t("licences.qt_note")
        assert "PyInstaller" in note and "_internal" in note and "Nuitka" in note
    window.module.setCurrentIndex(window.module.findData("core"))
    assert not window.qt_note.isVisible()
    assert "pyside6" not in _visible_ids(window)


def test_search_enter_keeps_the_filtered_dialog_open(window: LicencesWindow) -> None:
    QTest.keyClicks(window.search, "Frames")
    QTest.keyClick(window.search, Qt.Key.Key_Return)
    assert window.isVisible()
    assert window.name_label.text() == "ProtoBench Frames"


def test_full_text_toggle_and_copy(window: LicencesWindow, ctx: UiContext, qtbot: QtBot) -> None:
    current = window.selected()
    assert current is not None
    expected = resource_text(ctx, current.text)
    assert not window.text_view.isVisible()
    window.full_text_button.click()
    assert window.text_view.isVisible()
    assert window.text_view.toPlainText() == expected
    window.copy_button.click()
    assert QApplication.clipboard().text() == expected
    assert window.copied_label.text() == ctx.t("licences.copied")
    window.full_text_button.click()
    assert not window.text_view.isVisible()


def test_extra_texts_are_appended_and_retranslated(window: LicencesWindow, ctx: UiContext) -> None:
    window.select_component("pyside6")
    current = window.selected()
    assert current is not None
    assert current.extra_texts == ("GPL-3.0.txt",)
    expected = [resource_text(ctx, current.text)]
    expected.extend(
        f"{ctx.t('licences.extra_text', name=name)}\n\n{resource_text(ctx, name)}"
        for name in current.extra_texts
    )
    assert window.text_view.toPlainText() == "\n\n".join(expected)
    en_heading = ctx.t("licences.extra_text", name="GPL-3.0.txt")

    ctx.translator.set_language("ru")

    ru_heading = ctx.t("licences.extra_text", name="GPL-3.0.txt")
    assert ru_heading != en_heading
    assert ru_heading in window.text_view.toPlainText()
    assert en_heading not in window.text_view.toPlainText()
    assert window.text_view.toPlainText().endswith(resource_text(ctx, "GPL-3.0.txt"))


def test_component_without_extra_texts_keeps_only_its_main_text(
    window: LicencesWindow, ctx: UiContext
) -> None:
    window.select_component("protobench")
    current = window.selected()
    assert current is not None
    assert current.extra_texts == ()
    assert window.text_view.toPlainText() == resource_text(ctx, current.text)


def test_language_switch(window: LicencesWindow, ctx: UiContext) -> None:
    en = window.windowTitle()
    ctx.translator.set_language("ru")
    assert window.windowTitle() == ctx.t("licences.title")
    assert window.windowTitle() != en
    assert window.close_button.text() == ctx.t("common.close")
    ctx.translator.set_language("en")
    assert window.windowTitle() == en


def test_geometry_saved_and_restored(qtbot: QtBot, ctx: UiContext) -> None:
    first = LicencesWindow(ctx)
    qtbot.addWidget(first)
    first.resize(777, 433)
    first.show()
    first.accept()
    second = LicencesWindow(ctx)
    qtbot.addWidget(second)
    assert (second.width(), second.height()) == (777, 433)


def test_a_licence_ref_is_shown_by_its_translated_label(
    window: LicencesWindow, ctx: UiContext
) -> None:
    def row() -> QTreeWidgetItem:
        found = window.tree.findItems(
            "CRC RevEng catalogue (data)", Qt.MatchFlag.MatchExactly | Qt.MatchFlag.MatchRecursive
        )
        assert len(found) == 1
        return found[0]

    window.select_component("reveng-crc-catalogue")
    ctx.translator.set_language("en")
    assert row().text(1) == "Facts, no licence"
    assert window.values["licence"].text() == "Facts, no licence"
    ctx.translator.set_language("ru")
    assert row().text(1) == ctx.t("licences.ref.facts") != "Facts, no licence"
    assert window.values["licence"].text() == ctx.t("licences.ref.facts")
    assert "LicenseRef" not in row().text(1)
    ctx.translator.set_language("en")


def test_a_compound_licence_ref_is_shown_by_its_translated_label(
    window: LicencesWindow, ctx: UiContext
) -> None:
    def row() -> QTreeWidgetItem:
        found = window.tree.findItems(
            "MD4, MD5, SHA-1 and SipHash code",
            Qt.MatchFlag.MatchExactly | Qt.MatchFlag.MatchRecursive,
        )
        assert len(found) == 1
        return found[0]

    window.select_component("qt-hash-code")
    ctx.translator.set_language("en")
    assert row().text(1) == "CC0-1.0 AND SHA1 Public Domain"
    assert window.values["licence"].text() == "CC0-1.0 AND SHA1 Public Domain"
    ctx.translator.set_language("ru")
    expected = ctx.t("licences.ref.cc0_sha1_public_domain")
    assert row().text(1) == expected != "CC0-1.0 AND SHA1 Public Domain"
    assert window.values["licence"].text() == expected
    assert "LicenseRef" not in row().text(1)
    assert "LicenseRef" not in window.values["licence"].text()
    ctx.translator.set_language("en")


def _visible_ids(window: LicencesWindow) -> list[str]:
    return [
        item.data(0, Qt.ItemDataRole.UserRole).id
        for group in groups(window)
        if not group.isHidden()
        for i in range(group.childCount())
        if not (item := group.child(i)).isHidden()
    ]


def test_module_purpose_is_localised_without_altering_notice_text(
    window: LicencesWindow, ctx: UiContext
) -> None:
    from protobench.application.licence_modules import licence_modules

    for module in licence_modules(ctx.licences):
        window.module.setCurrentIndex(window.module.findData(module.id))
        for language in ("ru", "en"):
            ctx.translator.set_language(language)
            assert window.values["used"].text() == ctx.t(f"licences.purpose.{module.id}")
            assert window.text_view.toPlainText() == resource_text(ctx, module.component.text)
    window.module.setCurrentIndex(0)
    window.select_component("pyside6")
    ctx.translator.set_language("ru")
    assert window.values["used"].text() == next(c.used for c in ctx.licences if c.id == "pyside6")


@pytest.mark.parametrize("standalone", [True, False])
def test_compact_tree_distinguishes_modules_and_keeps_a_resized_column(
    qtbot: QtBot, ctx: UiContext, standalone: bool
) -> None:
    from protobench.application.licence_modules import licence_modules

    modules = licence_modules(ctx.licences)
    names = [m.component.name for m in modules if m.id != "desktop"]
    if standalone:
        ctx.licences = next(m.components for m in modules if m.id == "ui")
    window = LicencesWindow(ctx)
    qtbot.addWidget(window)
    window.module.setCurrentIndex(window.module.findData("ui"))
    window.resize(777, 433)
    window.show()
    QApplication.processEvents()
    tree = window.tree
    metrics = tree.fontMetrics()
    width = tree.columnWidth(0) - 2 * tree.indentation() - 2 * metrics.averageCharWidth()
    labels = {metrics.elidedText(name, tree.textElideMode(), width) for name in names}
    assert len(labels) == len(names)
    assert tree.columnWidth(1) > metrics.horizontalAdvance("MIT")
    compact = tree.columnWidth(1)
    window.resize(1300, 700)
    QApplication.processEvents()
    # Compact layouts can already accommodate the maximum on a small system font.
    assert tree.columnWidth(1) >= compact
    assert tree.columnWidth(1) > metrics.horizontalAdvance("LGPL-3.0-only")
    tree.setColumnWidth(1, compact + 3)
    window.resize(1100, 600)
    QApplication.processEvents()
    assert tree.columnWidth(1) == compact + 3


def test_licence_groups_and_component_rows_are_distinct(
    window: LicencesWindow,
) -> None:
    group = groups(window)[0]
    child = group.child(0)
    assert group.font(0).bold()
    assert window.tree.visualItemRect(child).height() > window.tree.fontMetrics().height()
    assert child.toolTip(0) == child.text(0)
    assert child.toolTip(1) == child.text(1)


def test_module_filter_shows_exact_catalogue_and_selects_own_first(
    window: LicencesWindow, ctx: UiContext
) -> None:
    from protobench.application.licence_modules import licence_modules

    scopes = licence_modules(ctx.licences)
    assert window.module.currentData() == "all"
    assert window.module.count() == 1 + len(scopes)
    assert sorted(_visible_ids(window)) == sorted(c.id for c in ctx.licences)
    for scope in scopes:
        window.module.setCurrentIndex(window.module.findData(scope.id))
        shown = _visible_ids(window)
        assert sorted(shown) == sorted(c.id for c in scope.components)
        assert shown[0] == scope.component.id
        assert window.selected() == scope.component
        assert ctx.t("licences.own") in window.values["modules"].text()
        assert window.status.text() == ctx.t("licences.status", shown=len(shown), total=len(shown))
        assert window.text_view.toPlainText() == resource_text(ctx, scope.component.text)


def test_module_search_by_source_empty_and_reset(window: LicencesWindow, ctx: UiContext) -> None:
    window.module.setCurrentIndex(window.module.findData("frames"))
    window.search.setText("  MADLER/CRCANY  ")
    assert _visible_ids(window) == ["reveng-crc-catalogue"]
    assert "madler/crcany" in window.values["source"].text()
    window.module.setCurrentIndex(window.module.findData("core"))
    assert not _visible_ids(window)
    assert window.selected() is None
    assert window.empty.isVisible() and not window.card.isVisible()
    assert not window.text_view.toPlainText()
    ctx.translator.set_language("ru")
    assert window.empty.text() == ctx.t("licences.no_matches")
    assert window.status.text() == ctx.t("licences.status", shown=0, total=1)
    QTest.mouseClick(window.reset, Qt.MouseButton.LeftButton)
    assert window.module.currentData() == "all"
    assert not window.search.text()
    assert not window.empty.isVisible() and window.card.isVisible()
    assert window.selected() == ctx.licences[0]


def test_shared_licence_roles_survive_live_translation_and_filter(
    window: LicencesWindow, ctx: UiContext
) -> None:
    window.module.setCurrentIndex(window.module.findData("transports"))
    window.select_component("hidapi")
    QTest.mouseClick(window.full_text_button, Qt.MouseButton.LeftButton)
    text = window.text_view.toPlainText()
    for lang in ("ru", "en"):
        ctx.translator.set_language(lang)
        detail = window.values["modules"].text()
        assert window.module.itemText(0) == ctx.t("licences.all")
        assert window.module.accessibleName() == ctx.t("licences.module")
        assert window.module.currentData() == "transports"
        assert ctx.t("licences.optional", extra="hid") in detail
        assert "ProtoBench Transports" in detail
        assert ctx.t("licences.desktop") in detail
        assert ctx.t("licences.conditional") in detail
        assert "sys_platform" in detail
        assert window.text_view.isVisible() and window.text_view.toPlainText() == text
    window.module.setCurrentIndex(window.module.findData("engine"))
    window.select_component("protobench-core")
    detail = window.values["modules"].text()
    assert ctx.t("licences.own") in detail
    assert ctx.t("licences.direct") in detail
    window.select_component("reveng-crc-catalogue")
    assert ctx.t("licences.transitive") in window.values["modules"].text()


def test_ui_catalogue_is_usable_without_the_desktop(qtbot: QtBot, ctx: UiContext) -> None:
    from protobench.application.licence_modules import licence_modules

    scope = next(m for m in licence_modules(ctx.licences) if m.id == "ui")
    ctx.licences = scope.components
    win = LicencesWindow(ctx)
    qtbot.addWidget(win)
    assert win.module.isEnabled()
    assert win.module.findData("desktop") == -1
    win.module.setCurrentIndex(win.module.findData("ui"))
    assert win.selected() == scope.component
    assert sorted(_visible_ids(win)) == sorted(c.id for c in scope.components)
    for lang in ("en", "ru"):
        ctx.translator.set_language(lang)
        assert win.values["used"].text() == ctx.t("licences.purpose.ui")
        assert win.text_view.toPlainText() == resource_text(ctx, "MIT.txt")
        win.select_component("pyside6")
        assert win.qt_note.text() == ctx.t("licences.qt_ui_note")
        assert "PyInstaller" not in win.qt_note.text() and "Nuitka" not in win.qt_note.text()
        win.select_component("protobench-ui")


def test_module_keyboard_selection_saved_immediately_and_restored_by_id(
    qtbot: QtBot, ctx: UiContext, window: LicencesWindow
) -> None:
    from protobench.application.settings.app_keys import LICENCES_MODULE

    QTest.keyClick(window.module, Qt.Key.Key_End)
    assert window.module.currentData() == "ui"
    assert ctx.settings.get(LICENCES_MODULE) == "ui"
    assert ctx.settings.registry.get(LICENCES_MODULE.name) is LICENCES_MODULE
    assert LICENCES_MODULE.name not in ctx.settings.profile_texts()
    window.search.setText("Nothing here")
    window.accept()
    ctx.translator.set_language("ru")
    reopened = LicencesWindow(ctx)
    qtbot.addWidget(reopened)
    assert reopened.module.currentData() == "ui"
    assert not reopened.search.text()
    assert reopened.name_label.text() == "ProtoBench UI"
    reopened.reset.click()
    assert ctx.settings.get(LICENCES_MODULE) == "all"


def test_obsolete_module_id_falls_back_to_all(qtbot: QtBot, ctx: UiContext) -> None:
    from support import MemoryStore

    from protobench.application.settings.facade import Settings

    ctx.settings = Settings(MemoryStore({"window/licences/module": "old"}), ctx.settings.registry)
    win = LicencesWindow(ctx)
    qtbot.addWidget(win)
    assert win.module.currentData() == "all"
    assert win.selected() == ctx.licences[0]


@pytest.mark.parametrize("theme", ["light", "dark", "lagoon"])
def test_licence_card_remains_navigable_when_compact(
    window: LicencesWindow, ctx: UiContext, theme: str
) -> None:
    ctx.themes.apply(theme)
    window.full_text_button.click()
    for lang in ("ru", "en"):
        ctx.translator.set_language(lang)
        for width, height in ((777, 433), (1130, 630), (1800, 920)):
            window.resize(width, height)
            for component in ("reveng-crc-catalogue", "protobench-core", "pyside6"):
                window.select_component(component)
                QApplication.processEvents()
                assert window.width() == width and window.height() == height
                assert window.module.width() >= window.module.minimumSizeHint().width()
                assert window.full_text_button.width() >= window.full_text_button.sizeHint().width()
                assert window.details.horizontalScrollBar().maximum() == 0
                assert window.text_view.isVisible()
                assert window.tree.viewport().width() > 0
                assert window.details.viewport().width() > 0


def test_module_roles_for_bundled_and_optional_transitive_notices(
    window: LicencesWindow, ctx: UiContext
) -> None:
    window.select_component("python")
    assert ctx.t("licences.bundled") in window.values["modules"].text()
    window.module.setCurrentIndex(window.module.findData("transports"))
    window.select_component("libusb")
    detail = window.values["modules"].text()
    assert ctx.t("licences.optional", extra="usb") in detail
    assert ctx.t("licences.transitive") in detail


@pytest.mark.parametrize("seed", [318, 401, 571])
def test_module_navigation_never_leaves_a_stale_notice(
    window: LicencesWindow, ctx: UiContext, seed: int
) -> None:
    rng = Random(seed)
    searches = ("", "  ", "MiT", "py", "qt", "crcany", "Z" * 2000, "\u202e", "<b>")
    for _ in range(36):
        command = rng.randrange(5)
        if command == 0:
            window.search.setText(rng.choice(searches))
        elif command == 1:
            window.module.setCurrentIndex(rng.randrange(window.module.count()))
        elif command == 2:
            ctx.translator.set_language(rng.choice(("ru", "en")))
        elif command == 3:
            window.reset.click()
        else:
            window.full_text_button.click()
        visible = _visible_ids(window)
        current = window.selected()
        assert window.card.isVisible() == bool(visible)
        assert window.copy_button.isEnabled() == bool(visible)
        if current is None:
            assert not visible and not window.text_view.toPlainText()
        else:
            assert current.id in visible
            assert window.text_view.toPlainText().startswith(resource_text(ctx, current.text))


def test_broken_module_map_keeps_catalogue_with_visible_warning(
    qtbot: QtBot, ctx: UiContext
) -> None:
    ctx.licences = ctx.licences[:-1]
    win = LicencesWindow(ctx)
    qtbot.addWidget(win)
    win.show()
    assert not win.module.isEnabled()
    assert win.module.currentData() == "all"
    assert len(_visible_ids(win)) == len(ctx.licences)
    assert ctx.t("licences.incomplete") in win.status.text()
    assert win.selected() == ctx.licences[0]


@pytest.mark.parametrize("missing", ["GPL-3.0.txt", "LGPL-3.0.txt"])
@pytest.mark.parametrize("replacement", [None, "", "  \t\n"])
def test_unavailable_notice_never_copies_a_partial_record(
    window: LicencesWindow, ctx: UiContext, missing: str, replacement: str | None
) -> None:
    read = ctx.licence_text

    def missing_notice(name: str) -> str:
        if name != missing:
            return read(name)
        if replacement is None:
            raise FileNotFoundError(name)
        return replacement

    ctx.licence_text = missing_notice
    window.select_component("pyside6")
    assert not window.copy_button.isEnabled()
    assert window.text_view.isVisible()
    assert window.text_view.toPlainText() == ctx.t("licences.unavailable")
    window.select_component("protobench")
    assert window.copy_button.isEnabled()
    assert window.text_view.toPlainText() == resource_text(ctx, "MIT.txt")
