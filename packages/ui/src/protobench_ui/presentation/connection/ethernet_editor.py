"""Ethernet settings. Edits are inert until an explicit connection."""

from __future__ import annotations

from typing import Any

from PySide6.QtCore import Signal
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QFormLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QSpinBox,
    QWidget,
)

from protobench_ui.application.transport.ethernet_settings import EthernetSettingsFacade
from protobench_transports.ethernet_settings import EthernetSettings, LIMITS, TEXT
from protobench_ui.presentation.context import UiContext


class EthernetEditor(QWidget):
    changed = Signal()

    def __init__(self, ctx: UiContext, parent: QWidget) -> None:
        super().__init__(parent)
        self._ctx = ctx
        self._facade = EthernetSettingsFacade(ctx.settings)
        self._loading = False
        self._issue = ""
        self._form = QFormLayout(self)
        self._form.setContentsMargins(0, 0, 0, 0)
        self._form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)
        self.banner = QLabel(self)
        self.banner.setWordWrap(True)
        self._form.addRow(self.banner)
        self.copy = QPushButton(self)
        self.copy.clicked.connect(self._copy)
        self._form.addRow(self.copy)
        self.labels: dict[str, QLabel] = {}
        self.fields: dict[str, QLineEdit | QSpinBox | QCheckBox] = {}
        for name in (
            "destination",
            "source",
            "ether_type",
            "vlan",
            "vlan_id",
            "priority",
            "padding",
            "filter_type",
            "receive_source",
            "promiscuous",
            "bpf",
        ):
            self._row(name)
            if name == "priority":
                self.vlan_help = QLabel(self)
                self.vlan_help.setWordWrap(True)
                self.vlan_help.setProperty("role", "muted")
                self._form.addRow(self.vlan_help)
        self.hint = QLabel(self)
        self.hint.setWordWrap(True)
        self.hint.setProperty("role", "muted")
        self._form.addRow(self.hint)
        self.restore(self._facade.load())
        self.retranslate()

    def _row(self, name: str) -> None:
        field: QLineEdit | QSpinBox | QCheckBox
        if name in TEXT:
            field = QLineEdit(self)
            field.textChanged.connect(self._changed)
        elif name in LIMITS:
            field = QSpinBox(self)
            field.setRange(*LIMITS[name])
            if name == "ether_type":
                field.setDisplayIntegerBase(16)
            field.valueChanged.connect(self._changed)
        else:
            field = QCheckBox(self)
            field.toggled.connect(self._changed)
        field.setObjectName("ethernet_" + name)
        self.fields[name] = field
        label = QLabel(self)
        label.setBuddy(field)
        label.setWordWrap(True)
        self.labels[name] = label
        self._form.addRow(label, field)

    def retranslate(self) -> None:
        t = self._ctx.t
        for key, label in self.labels.items():
            field = self.fields[key]
            title = t(f"ethernet.field.{key}")
            field.setAccessibleName(title)
            label.setText(title)
            if isinstance(field, QLineEdit):
                field.setPlaceholderText(t(f"ethernet.empty.{key}"))
        self.vlan_help.setText(t("ethernet.enable_vlan"))
        self._sync()
        self.hint.setText(t("ethernet.hint"))
        self.copy.setText(t("ethernet.copy"))
        self.diagnostic(self._issue)

    def _copy(self) -> None:
        QApplication.clipboard().setText(self.banner.text())

    def diagnostic(self, key: str) -> None:
        self._issue = key
        show = key in (
            "ethernet.error.linux",
            "ethernet.error.win32",
            "ethernet.error.darwin",
            "ethernet.error.driver",
            "ethernet.error.interface",
        )
        self.banner.setVisible(show)
        self.copy.setVisible(show)
        self.banner.setText(self._ctx.t(key) if show else "")

    def restore(self, value: EthernetSettings) -> None:
        self._loading = True
        try:
            for name, field in self.fields.items():
                data = getattr(value, name)
                if isinstance(field, QLineEdit):
                    field.setText(data)
                elif isinstance(field, QCheckBox):
                    field.setChecked(data)
                else:
                    field.setValue(data)
        finally:
            self._loading = False
        self._sync()

    def value(self) -> EthernetSettings:
        data: dict[str, Any] = {}
        for name, field in self.fields.items():
            if isinstance(field, QLineEdit):
                data[name] = field.text().strip()
            elif isinstance(field, QCheckBox):
                data[name] = field.isChecked()
            else:
                data[name] = field.value()
        return EthernetSettings(**data)

    def _sync(self) -> None:
        vlan = self.fields["vlan"]
        assert isinstance(vlan, QCheckBox)
        self.vlan_help.setVisible(not vlan.isChecked())
        for name, field in self.fields.items():
            help_text = self._ctx.t(f"ethernet.help.{name}")
            if name in ("vlan_id", "priority"):
                field.setEnabled(vlan.isChecked())
                self.labels[name].setEnabled(vlan.isChecked())
                if not vlan.isChecked():
                    help_text += " " + self.vlan_help.text()
            field.setToolTip(help_text)
            field.setAccessibleDescription(help_text)
            self.labels[name].setToolTip(help_text)

    def _changed(self) -> None:
        if self._loading:
            return
        self._sync()
        try:
            self._facade.save(self.value())
        except ValueError:
            pass
        self.changed.emit()
