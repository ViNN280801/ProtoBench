"""Workbench editors and the observation inspector share panel gestures."""

import pytest
from PySide6.QtCore import QPoint
from PySide6.QtWidgets import QApplication

from protobench.application.settings import app_keys as keys
from protobench.presentation.desktop import Desktop
from protobench.presentation.panel_splitter import PanelSplitter
from qt.panel_gestures import drag, reset
from qt.test_desktop import desktop as desktop

pytestmark = pytest.mark.qt


@pytest.mark.parametrize("section", ("programs", "protocol", "observation"))
def test_workspace_splitters_have_limits_and_reset_the_local_preference(
    desktop: Desktop, section: str
) -> None:
    desktop.owner.resize(1800, 1000)
    desktop.nav[section].click()
    QApplication.processEvents()
    tab = desktop.tab
    split: PanelSplitter
    if section == "observation":
        observer = desktop.owner.observation
        assert observer is not None
        split, key = observer._split, keys.OBSERVATION_SPLIT
    elif section == "programs":
        split, key = tab.programs.splitter, keys.PROGRAM_SPLIT
    else:
        split, key = tab.protocol.splitter, keys.PROTOCOL_SPLIT
    before = split.sizes()[0]
    drag(split.handle(1), QPoint(-split.width(), 0))
    assert 0 < split.sizes()[0] < before
    assert desktop.ctx.settings.get(key) < key.default
    reset(split)
    assert desktop.ctx.settings.get(key) == key.default
    assert abs(split.sizes()[0] - before) <= split.width() // 100
    if section == "protocol":
        vertical = tab.protocol.body_splitter
        drag(vertical.handle(1), QPoint(0, -vertical.height()))
        assert min(vertical.sizes()) > 0
        reset(vertical)
        key = keys.PROTOCOL_BLOCK_SPLIT
        assert desktop.ctx.settings.get(key) == key.default
