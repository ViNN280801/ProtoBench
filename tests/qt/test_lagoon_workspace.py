"""The compact catalog and exchange preview share the desktop workspace."""

from __future__ import annotations

import pytest
from PySide6.QtWidgets import QApplication, QToolButton

from protobench.presentation.connection.device_catalog import DeviceCatalog
from qt.layout_probe import clipped_widgets
from qt.test_embedded_catalog import embedded as embedded

pytestmark = pytest.mark.qt


def test_inline_summary_leaves_room_for_examples(embedded: DeviceCatalog) -> None:
    page = embedded
    page.resize(1140, 480)
    QApplication.processEvents()
    assert page.devices.width() >= page.detail_scroll.width() * 1.8
    assert not page.detail_scroll.horizontalScrollBar().isVisible()
    assert not page.detail_scroll.verticalScrollBar().isVisible()
    assert page.preview.isVisible()
    assert page.protocol.mapTo(page.card, page.protocol.rect().topLeft()).y() > (
        page.preview.mapTo(page.card, page.preview.rect().bottomLeft()).y()
    )
    second = page.findChild(QToolButton, "catalog_example_2")
    assert second is not None and second.isVisible()
    second.click()
    page.parameters.click()
    QApplication.processEvents()
    assert page.bits.isVisible() and page.program.currentIndex() == 2
    assert not page.detail_scroll.horizontalScrollBar().isVisible()
    assert not clipped_widgets(page)
