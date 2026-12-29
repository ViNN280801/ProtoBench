"""Choose exactly one external device or a pair of dedicated monitoring inputs."""

from __future__ import annotations

from concurrent.futures import Future
from threading import Thread

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)
from protobench.application.observation import Source
from protobench.application.observation_external import External, Request, reason
from protobench.domain.devices import ChannelKind
from protobench.presentation.context import UiContext

_NETWORK = (ChannelKind.TCP_CLIENT, ChannelKind.TCP_SERVER, ChannelKind.UDP, ChannelKind.ETHERNET)


def _scan(ports: External, mode: str, result: Future[tuple[Source, ...]]) -> None:
    try:
        result.set_result(ports.choices(mode))
    except Exception as exc:
        result.set_exception(exc)


class InputDialog(QDialog):
    def __init__(
        self,
        ctx: UiContext,
        ports: External,
        occupied: set[str],
        parent: QWidget | None = None,
        *,
        kind: ChannelKind | None = None,
    ) -> None:
        super().__init__(parent)
        self._ctx = ctx
        self._ports = ports
        self._occupied = occupied
        self._choices: dict[str, Source] = {}
        self._scan_mode = ""
        self._task: Future[tuple[Source, ...]] | None = None
        self._poll = QTimer(self)
        self._poll.timeout.connect(self._finish)
        t = ctx.t
        self.setWindowTitle(t("observation.external"))
        layout = QVBoxLayout(self)
        head = QHBoxLayout()
        layout.addLayout(head)
        self.mode = QComboBox()
        for source in ("usb", "tap"):
            self.mode.addItem(t(f"observation.{source}"), source)
        for network in _NETWORK:
            self.mode.addItem(t(f"connection.kind.{network.value}"), network.value)
        if kind == ChannelKind.SERIAL:
            self.mode.setCurrentIndex(self.mode.findData("tap"))
        elif kind in _NETWORK:
            self.mode.setCurrentIndex(self.mode.findData(kind))
        self.refresh = QPushButton(t("observation.scan"))
        head.addWidget(self.mode, 1)
        head.addWidget(self.refresh)
        self.hint = QLabel()
        self.hint.setWordWrap(True)
        layout.addWidget(self.hint)
        self.search = QLineEdit()
        self.search.setClearButtonEnabled(True)
        self.search.setPlaceholderText(t("observation.find"))
        layout.addWidget(self.search)
        self.form = QFormLayout()
        layout.addLayout(self.form)
        self.first = QComboBox()
        self.second = QComboBox()
        for combo in (self.first, self.second):
            combo.setSizeAdjustPolicy(
                QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon
            )
            combo.setPlaceholderText(t("observation.choose"))
        self.first_label = QLabel()
        self.peer_label = QLabel()
        self.number_label = QLabel()
        self.peer = QLineEdit()
        self.number = QSpinBox()
        self.framing = QComboBox()
        self.framing.addItems(
            [f"{bits}{p}{stop}" for bits in (8, 7) for p in "NEO" for stop in (1, 2)]
        )
        self.vendor = QLineEdit()
        self.vendor.setMaxLength(128)
        self.vendor.setPlaceholderText(t("observation.optional"))
        self.form.addRow(self.first_label, self.first)
        self.form.addRow(t("observation.line_tx"), self.second)
        self.form.addRow(self.peer_label, self.peer)
        self.form.addRow(self.number_label, self.number)
        self.form.addRow(t("observation.framing"), self.framing)
        self.form.addRow(t("device.prop.manufacturer"), self.vendor)
        self.confirm = QCheckBox(t("observation.confirm_tap"))
        layout.addWidget(self.confirm)
        self.status = QLabel()
        self.status.setWordWrap(True)
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        layout.addWidget(self.status)
        buttons = QHBoxLayout()
        layout.addLayout(buttons)
        self.start = QPushButton(t("observation.start"))
        cancel = QPushButton(t("common.cancel"))
        buttons.addStretch(1)
        buttons.addWidget(self.start)
        buttons.addWidget(cancel)
        self.start.clicked.connect(self.accept)
        cancel.clicked.connect(self.reject)
        self.refresh.clicked.connect(self._reload)
        self.mode.currentIndexChanged.connect(self._change)
        self.search.textChanged.connect(self._populate)
        self.first.currentIndexChanged.connect(self._validate)
        self.second.currentIndexChanged.connect(self._validate)
        self.peer.textChanged.connect(self._validate)
        self.confirm.toggled.connect(self._validate)
        self.resize(self.fontMetrics().horizontalAdvance("0") * 86, self.sizeHint().height())
        self._change()

    def _change(self) -> None:
        mode = self.mode.currentData()
        t = self._ctx.t
        tap = mode == "tap"
        mac = mode == ChannelKind.ETHERNET
        self.hint.setText(
            t(
                "observation.tap_hint"
                if tap
                else "observation.usb_hint"
                if mode == "usb"
                else "observation.network_hint"
            )
        )
        self.first_label.setText(t("observation.line_rx" if tap else "observation.source"))
        self.peer_label.setText(t("observation.mac" if mac else "observation.ip"))
        self.number_label.setText(
            t("observation.baud" if tap else "observation.ethertype" if mac else "observation.port")
        )
        self.number.setDisplayIntegerBase(16 if mac else 10)
        self.number.setPrefix("0x" if mac else "")
        self.number.setRange(0x600 if mac else 1, 4_000_000 if tap else 65535)
        self.number.setValue(115200 if tap else 0x88B5 if mac else 502)
        self.form.setRowVisible(self.second, tap)
        self.form.setRowVisible(self.framing, tap)
        self.form.setRowVisible(self.peer, mode in _NETWORK)
        self.form.setRowVisible(self.number, mode != "usb")
        self.form.setRowVisible(self.vendor, mode != "usb")
        self.confirm.setVisible(tap)
        self.peer.clear()
        self.search.clear()
        self.vendor.clear()
        self._reload()

    def _reload(self) -> None:
        self._choices.clear()
        self._populate()
        self.confirm.setChecked(False)
        self.refresh.setEnabled(False)
        self.status.setText(self._ctx.t("observation.scanning"))
        if self._task is None:
            self._scan_mode = self.mode.currentData()
            self._task = Future()
            Thread(
                target=_scan,
                args=(self._ports, self._scan_mode, self._task),
                name="observation-list",
                daemon=True,
            ).start()
            self._poll.start(50)

    def _finish(self) -> None:
        if self._task is None or not self._task.done():
            return
        self._poll.stop()
        result, self._task = self._task, None
        if self.mode.currentData() != self._scan_mode:
            self._reload()
            return
        self.refresh.setEnabled(True)
        try:
            items = result.result()
        except Exception as exc:
            self.status.setText(self._ctx.t(reason(exc, self._scan_mode)))
            return
        self._choices = {
            s.session: s
            for s in items
            if self._scan_mode != "tap" or s.session not in self._occupied
        }
        self.status.setText(self._ctx.t("observation.no_devices") if not self._choices else "")
        self._populate()

    def _populate(self) -> None:
        query = self.search.text().strip().casefold()
        for combo in (self.first, self.second):
            combo.clear()
            for key, s in self._choices.items():
                title = " · ".join(
                    x for x in (s.name, s.protocol, s.manufacturer, s.serial, s.address) if x
                )
                if query in title.casefold():
                    combo.addItem(title, key)
            combo.setCurrentIndex(-1)
        self._validate()

    def _validate(self) -> None:
        mode = self.mode.currentData()
        a, b = self.first.currentData(), self.second.currentData()
        valid = bool(a)
        if mode == "tap":
            valid = bool(a or b) and a != b and self.confirm.isChecked()
        elif mode in _NETWORK:
            valid = valid and bool(self.peer.text().strip())
        if self._choices:
            text = ""
            if mode == "tap" and bool(a) != bool(b):
                text = self._ctx.t("observation.one_way")
            if mode == "usb" and a in self._choices and self._choices[a].coverage == "metadata":
                text = self._ctx.t("observation.mouse")
            self.status.setText(text)
        self.start.setEnabled(valid)

    def request(self) -> Request:
        mode = self.mode.currentData()
        first = self._choices.get(self.first.currentData())
        second = self._choices.get(self.second.currentData()) if mode == "tap" else None
        target = first or second
        assert target is not None
        return Request(
            mode,
            target,
            second if first else None,
            first is None,
            self.peer.text().strip(),
            self.number.value(),
            self.framing.currentText(),
            self.vendor.text().strip(),
        )
