from __future__ import annotations

import pytest
from PySide6.QtWidgets import QApplication
from pytestqt.qtbot import QtBot

from protobench.presentation.context import UiContext

pytestmark = pytest.mark.qt


def test_lagoon_roundtrip_reuses_fusion_and_restores_native_controls(
    qtbot: QtBot, ui_ctx: UiContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    from PySide6.QtWidgets import QSpinBox

    app = QApplication.instance()
    assert isinstance(app, QApplication)
    spin = QSpinBox()
    qtbot.addWidget(spin)
    spin.show()
    original = spin.sizeHint()
    ui_ctx.themes.apply("lagoon")
    lagoon = spin.sizeHint()
    assert lagoon.width() > original.width()

    def unexpected_replacement(*_args: object) -> None:
        pytest.fail("Replacing Fusion triggers an extra global style pass")

    monkeypatch.setattr(app, "setStyle", unexpected_replacement)
    ui_ctx.themes.apply("light")
    assert spin.sizeHint() == original
    ui_ctx.themes.apply("lagoon")
    assert spin.sizeHint() == lagoon
