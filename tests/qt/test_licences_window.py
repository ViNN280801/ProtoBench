"""Licences window: card, search, Qt note, full text, copy, language, geometry."""

from __future__ import annotations

from pathlib import Path

import pytest
from PySide6.QtCore import Qt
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
