"""A3: USB / HID descriptor serial strings must not render as HTML in device tooltips.

PS 14.9 / plan 7.1 / AD 10 markup rule. Full-scale measured on base c865be5 (PySide6 6.9.3):
- ATK-usb-serial-1: PyusbDiscovery.describe with cached UsbStrings.serial containing
  "<font color='#ff0000'>QZLEG7</font>" puts the raw serial into Prop(serial_number).
  short_key() (device_text.py:134) embeds it via device.short_serial into entry_lines
  second line; DeviceComboModel.data (connection_panel.py:170-171) returns `second`
  unescaped for Qt.ToolTipRole. QToolTip renders an AutoText QLabel with 104 red pixels.
- ATK-hid-serial-1: HidapiDiscovery.describe with entry serial_number carrying the same
  string also puts it in Prop(serial_number) and the same DeviceComboModel ToolTipRole
  second line (serial need not be usable_serial for the property and second line).
Fix compatibility: escaping `second` in DeviceComboModel or escaping tooltip strings
with html.escape renders 0 red pixels; returning plain-text tooltips also gives 0.
"""

from __future__ import annotations

import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QComboBox

from security.a3_widgets import tooltip_red_pixels
from security.make_a3_usb_strings import entry_for, hid_serial_info, usb_serial_info
from protobench.domain.devices import DeviceInfo
from protobench.presentation.connection.connection_panel import DeviceComboModel
from protobench.presentation.connection.device_text import entry_lines
from protobench.presentation.context import UiContext

pytestmark = pytest.mark.security


def _tooltip_red_count(info: DeviceInfo, ctx: UiContext) -> tuple[int, str]:
    entry = entry_for(info)
    main, second = entry_lines(ctx, entry, False)
    combo = QComboBox()
    try:
        model = DeviceComboModel(combo)
        model.set_rows(((entry.identity, main, second, True, True),))
        raw_tip = model.data(model.index(0, 0), int(Qt.ItemDataRole.ToolTipRole))
        if raw_tip is None or raw_tip == "":
            return 0, ""
        assert isinstance(raw_tip, str), f"unexpected tooltip type {type(raw_tip)!r}"
        results = tooltip_red_pixels(raw_tip, combo)
        reds = -1 if results is None else sum(results)
        return reds, raw_tip
    finally:
        combo.deleteLater()
        QApplication.processEvents()


@pytest.mark.xfail(
    strict=True, reason="ATK-usb-serial-1: USB serial string renders HTML in tooltip"
)
def test_usb_serial_combo_tooltip_renders_literal_not_html(
    qapp: QApplication, ui_ctx: UiContext
) -> None:
    reds, tip = _tooltip_red_count(usb_serial_info(), ui_ctx)
    assert reds == 0, (
        f"USB serial descriptor tooltip rendered HTML markup ({reds} red pixels) "
        f"via DeviceComboModel ToolTipRole; tooltip={tip!r} (limit 0)"
    )


@pytest.mark.xfail(
    strict=True, reason="ATK-hid-serial-1: HID serial string renders HTML in tooltip"
)
def test_hid_serial_combo_tooltip_renders_literal_not_html(
    qapp: QApplication, ui_ctx: UiContext
) -> None:
    reds, tip = _tooltip_red_count(hid_serial_info(), ui_ctx)
    assert reds == 0, (
        f"HID serial descriptor tooltip rendered HTML markup ({reds} red pixels) "
        f"via DeviceComboModel ToolTipRole; tooltip={tip!r} (limit 0)"
    )
