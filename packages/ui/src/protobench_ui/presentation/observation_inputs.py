"""Choose exactly one external device or a pair of dedicated monitoring inputs."""

from __future__ import annotations

from concurrent.futures import Future
from threading import Thread

from PySide6.QtCore import QSignalBlocker, Qt, QTimer
from PySide6.QtGui import QResizeEvent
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
from protobench_observation.observation import Source
from protobench_ui.application.observation_external import External, Request, reason
from protobench_transports.devices import ChannelKind
from protobench_ui.presentation.context import UiContext

_NETWORK = (ChannelKind.TCP_CLIENT, ChannelKind.TCP_SERVER, ChannelKind.UDP, ChannelKind.ETHERNET)


def _scan(ports: External, mode: str, result: Future[tuple[Source, ...]]) -> None:
    try:
        result.set_result(ports.choices(mode))
    except Exception as exc:
        result.set_exception(exc)


def _title(source: Source) -> str:
    # System names can already include both the numeric ID and the product name.
    identity = ":".join(filter(None, (source.vid, source.pid)))
    parts = (
        source.name,
        source.protocol,
        source.manufacturer,
        source.model if source.model not in source.name else "",
        identity if identity not in source.name else "",
        source.serial,
        source.address,
    )
    return " · ".join(dict.fromkeys(filter(None, parts)))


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
        self._reserved: tuple[str, ...] = ()
        self._notice = "observation.scanning"
        self._scan_mode = ""
        self._task: Future[tuple[Source, ...]] | None = None
        self._poll = QTimer(self)
        self._poll.timeout.connect(self._finish)
        layout = QVBoxLayout(self)
        head = QHBoxLayout()
        layout.addLayout(head)
        self.mode = QComboBox()
        for source in ("usb", "tap"):
            self.mode.addItem("", source)
        for network in _NETWORK:
            self.mode.addItem("", network.value)
        if kind == ChannelKind.SERIAL:
            self.mode.setCurrentIndex(self.mode.findData("tap"))
        elif kind in _NETWORK:
            self.mode.setCurrentIndex(self.mode.findData(kind))
        self.refresh = QPushButton()
        head.addWidget(self.mode, 1)
        head.addWidget(self.refresh)
        self.hint = QLabel()
        self.hint.setWordWrap(True)
        layout.addWidget(self.hint)
        self.search = QLineEdit()
        self.search.setClearButtonEnabled(True)
        layout.addWidget(self.search)
        self.form = QFormLayout()
        layout.addLayout(self.form)
        self.first = QComboBox()
        self.second = QComboBox()
        for combo in (self.first, self.second):
            combo.setSizeAdjustPolicy(
                QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon
            )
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
        self.second_label = QLabel()
        self.framing_label = QLabel()
        self.vendor_label = QLabel()
        self.form.addRow(self.first_label, self.first)
        self.form.addRow(self.second_label, self.second)
        self.form.addRow(self.peer_label, self.peer)
        self.form.addRow(self.number_label, self.number)
        self.form.addRow(self.framing_label, self.framing)
        self.form.addRow(self.vendor_label, self.vendor)
        self.confirm = QCheckBox()
        layout.addWidget(self.confirm)
        self.availability = QLabel()
        self.availability.setWordWrap(True)
        layout.addWidget(self.availability)
        self.status = QLabel()
        self.status.setWordWrap(True)
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        layout.addWidget(self.status)
        buttons = QHBoxLayout()
        layout.addLayout(buttons)
        self.start = QPushButton()
        self.cancel = QPushButton()
        buttons.addStretch(1)
        buttons.addWidget(self.start)
        buttons.addWidget(self.cancel)
        self.start.clicked.connect(self.accept)
        self.cancel.clicked.connect(self.reject)
        self.refresh.clicked.connect(self._reload)
        self.mode.currentIndexChanged.connect(self._change)
        self.search.textChanged.connect(self._populate)
        self.first.currentIndexChanged.connect(self._validate)
        self.second.currentIndexChanged.connect(self._validate)
        self.peer.textChanged.connect(self._validate)
        self.confirm.toggled.connect(self._validate)
        self.destroyed.connect(ctx.translator.subscribe(lambda _: self._translate()))
        self._translate()
        self._change()
        self.resize(self.fontMetrics().horizontalAdvance("0") * 86, self.sizeHint().height())

    def _translate(self) -> None:
        t = self._ctx.t
        self.setWindowTitle(t("observation.external"))
        for index in range(self.mode.count()):
            name = self.mode.itemData(index)
            key = f"connection.kind.{name}" if name in _NETWORK else f"observation.{name}"
            self.mode.setItemText(index, t(key))
        self.refresh.setText(t("observation.scan"))
        self.search.setPlaceholderText(t("observation.find"))
        self.search.setAccessibleName(t("observation.find"))
        for combo in (self.first, self.second):
            combo.setPlaceholderText(t("observation.choose"))
        self.second_label.setText(t("observation.line_tx"))
        self.framing_label.setText(t("observation.framing"))
        self.vendor_label.setText(t("device.prop.manufacturer"))
        self.vendor.setPlaceholderText(t("observation.optional"))
        self.confirm.setText(t("observation.confirm_tap"))
        self.start.setText(t("observation.start"))
        self.cancel.setText(t("common.cancel"))
        self._mode_labels()
        self._validate()

    def _mode_labels(self) -> None:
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

    def _change(self) -> None:
        self._mode_labels()
        mode = self.mode.currentData()
        tap = mode == "tap"
        mac = mode == ChannelKind.ETHERNET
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
        self._reserved = ()
        self._notice = "observation.scanning"
        self._populate()
        self.confirm.setChecked(False)
        self.refresh.setEnabled(False)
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
            self._notice = reason(exc, self._scan_mode)
            self._validate()
            return
        self._notice = ""
        occupied: set[str] = self._occupied if self._scan_mode == "tap" else set()
        self._reserved = tuple(_title(s).casefold() for s in items if s.session in occupied)
        self._choices = {s.session: s for s in items if s.session not in occupied}
        self._populate()

    def _populate(self) -> None:
        query = self.search.text().strip().casefold()
        rows: list[tuple[str, str]] = []
        for key, source in self._choices.items():
            title = _title(source)
            if query in title.casefold() or (
                source.vid and source.pid and query in f"{source.vid}/{source.pid}".casefold()
            ):
                rows.append((title, key))
        for combo in (self.first, self.second):
            with QSignalBlocker(combo):
                combo.clear()
                for title, key in rows:
                    combo.addItem(title, key)
                combo.setCurrentIndex(-1)
        self._validate()

    def _empty_reason(self) -> str:
        query = self.search.text().strip().casefold()
        if any(query in name for name in self._reserved):
            return "observation.occupied"
        if self._choices or self._reserved:
            return "observation.no_match"
        if self._scan_mode == "usb":
            return "observation.no_devices"
        if self._scan_mode == "tap":
            return "observation.no_ports"
        return "observation.no_interfaces"

    def _validate(self) -> None:
        t = self._ctx.t
        mode = self.mode.currentData()
        a, b = self.first.currentData(), self.second.currentData()
        valid = bool(a)
        if mode == "tap":
            valid = bool(a or b) and a != b and self.confirm.isChecked()
        elif mode in _NETWORK:
            valid = valid and bool(self.peer.text().strip())
        self.start.setEnabled(valid)
        summary = ""
        message = self._notice
        if not message:
            summary = t("observation.available", shown=self.first.count(), total=len(self._choices))
            if self._reserved:
                summary += " · " + t("observation.reserved", count=len(self._reserved))
            if not self.first.count():
                message = self._empty_reason()
            elif mode == "tap" and bool(a) != bool(b):
                message = "observation.one_way"
            elif mode == "usb" and a in self._choices and self._choices[a].coverage == "metadata":
                message = "observation.mouse"
        self.availability.setText(summary)
        self.status.setText(t(message) if message else "")
        # Before the initial resize the dialog still has a provisional width.
        if self.isVisible():
            self._fit()

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        self._fit()

    def _fit(self) -> None:
        # The form needs its full height even when a hint or a scan result wraps.
        self.setMinimumHeight(max(0, self.heightForWidth(self.width())))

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
