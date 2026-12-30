"""Transfer settings shared by the USB and HID connection forms."""

from __future__ import annotations

from typing import Any

from PySide6.QtCore import Signal
from PySide6.QtGui import QResizeEvent
from PySide6.QtWidgets import QWidget, QFormLayout, QComboBox, QSpinBox, QCheckBox, QLabel

from protobench_ui.application.transport.usb_settings import UsbSettingsFacade
from protobench_transports.usb_settings import (
    UsbSettings,
    HidSettings,
    USB_LIMITS,
    HID_LIMITS,
    REPORT_TYPES,
    TRANSFER_TYPES,
)
from protobench_ui.presentation.context import UiContext


class UsbEditor(QWidget):
    changed = Signal()

    def __init__(self, ctx: UiContext, platform: str, parent: QWidget, *, hid: bool) -> None:
        super().__init__(parent)
        self._ctx = ctx
        self._facade = UsbSettingsFacade(ctx.settings)
        self._platform = platform
        self._hid = hid
        self._loading = False
        self._form = QFormLayout(self)
        self._form.setContentsMargins(0, 0, 0, 0)
        self._form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)
        self.labels: dict[str, QLabel] = {}
        self.mode = QComboBox(self)
        self._row("report" if hid else "transfer", self.mode)
        for key in REPORT_TYPES if hid else TRANSFER_TYPES:
            self.mode.addItem(ctx.t(f"usb.mode.{key}"), key)
        self.mode.currentIndexChanged.connect(self._changed)
        self.spins: dict[str, QSpinBox] = {}
        limits = HID_LIMITS if hid else USB_LIMITS
        for key, (low, high) in limits.items():
            spin = QSpinBox(self)
            spin.setRange(low, high)
            if key in ("endpoint_in", "endpoint_out", "request_type", "request", "value", "index"):
                spin.setDisplayIntegerBase(16)
                spin.setPrefix(ctx.t("usb.hex"))
            self.spins[key] = spin
            self._row(key, spin)
            spin.valueChanged.connect(self._changed)
        self.detach = QCheckBox(self)
        self.detach.setObjectName("usb_detach")
        self.detach.setEnabled(platform == "linux")
        if hid:
            self.detach.hide()
        else:
            self._row("detach", self.detach)
            self.detach.toggled.connect(self._changed)
        self.hint = QLabel(self)
        self.hint.setWordWrap(True)
        self.hint.setProperty("role", "muted")
        self._form.addRow(self.hint)
        self.restore(self._facade.load_hid() if hid else self._facade.load_usb())
        self.retranslate()

    def _row(self, name: str, widget: QWidget) -> None:
        label = QLabel(self)
        label.setWordWrap(True)
        label.setBuddy(widget)
        widget.setObjectName(f"usb_{name}")
        self.labels[name] = label
        self._form.addRow(label, widget)

    def retranslate(self) -> None:
        t = self._ctx.t
        for key, label in self.labels.items():
            text = t(f"usb.field.{key}")
            label.setText(text)
            label.buddy().setAccessibleName(text)
            tip = t(f"usb.tip.{key}")
            label.setToolTip(tip)
            label.buddy().setToolTip(tip)
        for i in range(self.mode.count()):
            self.mode.setItemText(i, t(f"usb.mode.{self.mode.itemData(i)}"))
        if not self._hid and self._platform != "linux":
            self.detach.setToolTip(t("usb.error.detach"))
            self.labels["detach"].setToolTip(t("usb.error.detach"))
        self._sync()

    def _sync(self) -> None:
        t = self._ctx.t
        mode = self.mode.currentData()
        tips = [t(f"usb.hint.{mode}")]
        if not self._hid:
            control = mode == "control"
            for key in ("endpoint_in", "endpoint_out", "max_packet"):
                self.spins[key].setEnabled(not control)
            for key in ("request_type", "request", "value", "index", "length"):
                self.spins[key].setEnabled(control)
            if self._platform == "win32":
                tips.append(t("usb.error.winusb"))
            if self._platform != "linux":
                tips.append(t("usb.error.detach"))
        self.hint.setText("\n".join(tips))
        self._fit_hint()

    def resizeEvent(self, event: QResizeEvent) -> None:  # noqa: N802 - Qt override
        super().resizeEvent(event)
        self._fit_hint()

    def _fit_hint(self) -> None:
        # The scroll area uses the form's minimum height. Include all wrapped
        # lines of the full-width platform and transfer hints at this width.
        width = self.contentsRect().width()
        if width > 0:
            self.hint.setMinimumHeight(max(0, self.hint.heightForWidth(width)))

    def restore(self, value: UsbSettings | HidSettings) -> None:
        self._loading = True
        try:
            mode = value.report if isinstance(value, HidSettings) else value.transfer
            self.mode.setCurrentIndex(self.mode.findData(mode))
            if isinstance(value, UsbSettings):
                self.detach.setChecked(value.detach and self._platform == "linux")
            for name, spin in self.spins.items():
                spin.setValue(getattr(value, name))
        finally:
            self._loading = False
        self._sync()

    def value(self) -> UsbSettings | HidSettings:
        data: dict[str, Any] = {name: spin.value() for name, spin in self.spins.items()}
        if self._hid:
            return HidSettings(report=self.mode.currentData(), **data)
        return UsbSettings(transfer=self.mode.currentData(), detach=self.detach.isChecked(), **data)

    def _changed(self) -> None:
        if not self._loading:
            self._sync()
            self._facade.save(self.value())
            self.changed.emit()

    def request_key(self) -> str:
        value = self.value()
        if isinstance(value, HidSettings):
            return "usb.get_feature" if value.report == "feature" else ""
        if value.transfer == "control" and (value.request_type & 128 or not value.length):
            return "usb.send_control"
        return ""
