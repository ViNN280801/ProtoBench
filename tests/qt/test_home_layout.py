"""Check the client home page in the space left by a tall exchange dock."""

import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QListWidget, QPushButton

from protobench.presentation.desktop import Desktop
from qt.layout_probe import clipped_widgets
from qt.test_desktop import desktop as desktop

pytestmark = pytest.mark.qt


@pytest.mark.parametrize("language", ("en", "ru"))
def test_client_home_keeps_the_lower_actions_above_the_exchange_dock(
    desktop: Desktop, language: str
) -> None:
    window = desktop.owner
    desktop.ctx.translator.set_language(language)
    window.resize(1130, 630)
    QApplication.processEvents()
    assert desktop.section == "home"
    dock = window.exchange
    dock.show_tab(0)
    window.dock_host.resizeDocks([dock], [300], Qt.Orientation.Vertical)
    QApplication.processEvents()
    assert dock.isVisible() and window.height() == 630
    page = desktop.home
    buttons = [item for item in page.findChildren(QPushButton) if item.isVisible()]
    assert len(buttons) == 6
    for button in buttons:
        assert button.visibleRegion().boundingRect() == button.rect(), button.text()
        assert window.childAt(button.mapTo(window, button.rect().center())) is button
    sessions = next(w for w in page.findChildren(QListWidget, "recent_sessions") if w.isVisible())
    assert sessions.viewport().height() >= sessions.sizeHintForRow(0)
    assert not clipped_widgets(window)
    observe = next(b for b in buttons if b.text() == desktop.ctx.t("desktop.observation"))
    QTest.mouseClick(observe, Qt.MouseButton.LeftButton)
    assert window.observation is not None and window.observation.isVisible()
    desktop.nav["catalog"].click()
    dock.collapse.click()
    window.resize(1540, 960)
    QApplication.processEvents()
    assert desktop.home.isVisible() and not clipped_widgets(window)


@pytest.mark.parametrize("language", ("en", "ru"))
def test_home_cards_fit_on_the_first_layout_after_dock_collapse(
    desktop: Desktop, language: str
) -> None:
    window = desktop.owner
    font = desktop.font()
    font.setPixelSize(18)
    desktop.setFont(font)
    desktop.ctx.translator.set_language(language)
    line = desktop.fontMetrics().height()
    window.resize(1130, 24 * line + 260)
    QApplication.processEvents()
    dock = window.exchange
    dock.show_tab(0)
    window.dock_host.resizeDocks([dock], [300], Qt.Orientation.Vertical)
    QApplication.processEvents()
    page = desktop.home
    actions = [b for b in page.findChildren(QPushButton) if b.isVisible()]
    assert len(actions) == 6 and max(b.height() for b in actions) < 4 * line
    assert not clipped_widgets(page)

    dock.collapse.click()
    QApplication.processEvents()
    assert dock.strip.isVisible() and max(b.height() for b in actions) >= 4 * line
    assert not clipped_widgets(page)
