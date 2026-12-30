"""Per-session capture controls. Save snapshots and continuous writers are independent."""

from __future__ import annotations
from collections import deque
from dataclasses import dataclass, replace
import time
from pathlib import Path

from PySide6.QtCore import QStandardPaths, QUrl, Qt
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QWidget,
    QToolButton,
    QFileDialog,
    QMenu,
    QHBoxLayout,
    QComboBox,
    QInputDialog,
)

from protobench_observation.exchange import Capture, Exchange, FORMATS, Progress, Record, Sink, MIB
from protobench_ui.application.settings import monitor
from protobench_ui.application.settings.keys import SettingKey
from protobench_transports.devices import ChannelKind
from protobench_ui.presentation import messages
from protobench_ui.presentation.context import UiContext
from protobench_ui.presentation.settings_window import PathLabel


_NO_PCAP = (ChannelKind.SERIAL, ChannelKind.USB, ChannelKind.HID)


@dataclass(frozen=True, slots=True)
class _Report:
    name: str
    fmt: str
    snapshot: bool
    progress: Progress


class CaptureControls(QWidget):
    def __init__(self, ctx: UiContext) -> None:
        super().__init__()
        self.ctx = ctx
        self.log: Exchange | None = None
        self.writers: dict[tuple[str, str, bool], Sink] = {}
        self.names: dict[str, str] = {}
        self._pending: list[tuple[_Report, Sink]] = []
        self._failures: deque[_Report] = deque(maxlen=32)
        self.format = QComboBox()
        for fmt in FORMATS:
            self.format.addItem("", fmt)
        self.format.setCurrentIndex(self.format.findData(ctx.settings.get(monitor.FORMAT)))
        self.format.currentIndexChanged.connect(self._on_format)
        self.toggle = QToolButton()
        self.toggle.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.toggle.clicked.connect(self._toggle)
        self.options = QToolButton()
        self.options.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self.menu = QMenu(self)
        self.options.setMenu(self.menu)
        self.status = PathLabel("", self)
        self.status.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.addWidget(self.format)
        row.addWidget(self.toggle)
        row.addWidget(self.options)
        row.addWidget(self.status, 1)
        self.retranslate()

    def _reset_capture(self) -> None:
        if self._pending or any(self._active(key) for key in self.writers):
            return
        self.format.setCurrentIndex(self.format.findData(monitor.FORMAT.default))
        for key in (monitor.FORMAT, monitor.FOLDER, monitor.SIZE, monitor.COUNT):
            self.ctx.settings.reset(key)

    def _on_format(self) -> None:
        self.ctx.settings.set(monitor.FORMAT, self.fmt)
        self.refresh()

    @property
    def fmt(self) -> str:
        return str(self.format.currentData())

    @property
    def folder(self) -> str:
        base = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.DocumentsLocation)
        return self.ctx.settings.get(monitor.FOLDER) or str(Path(base) / "ProtoBench Captures")

    def choose(self) -> bool:
        path = QFileDialog.getExistingDirectory(self, self.ctx.t("monitor.folder"), self.folder)
        if path:
            self.ctx.settings.set(monitor.FOLDER, path)
        return bool(path)

    def _limit(self, key: SettingKey[int], label: str, high: int) -> None:
        dlg = QInputDialog(self)
        t = self.ctx.t
        dlg.setWindowTitle(t("monitor.settings"))
        dlg.setInputMode(QInputDialog.InputMode.IntInput)
        dlg.setIntRange(1, high)
        dlg.setIntValue(self.ctx.settings.get(key))
        dlg.setLabelText(t(label))
        dlg.setOkButtonText(t("common.ok"))
        dlg.setCancelButtonText(t("common.cancel"))
        if dlg.exec():
            self.ctx.settings.set(key, dlg.intValue())
        dlg.deleteLater()

    def retranslate(self) -> None:
        t = self.ctx.t
        self.format.setAccessibleName(t("monitor.capture"))
        for i, fmt in enumerate(FORMATS):
            self.format.setItemText(i, t(f"monitor.fmt.{fmt}"))
        self.options.setIcon(self.ctx.icons.icon("settings"))
        self.options.setAccessibleName(t("monitor.settings"))
        self.options.setToolTip(t("monitor.settings"))
        self.menu.clear()
        self.menu.addAction(t("monitor.folder"), self.choose)
        self.menu.addAction(
            t("monitor.open_folder"),
            lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(self.folder)),
        )
        self.menu.addAction(
            t("monitor.segment"), lambda: self._limit(monitor.SIZE, "monitor.segment", 64)
        )
        self.menu.addAction(
            t("monitor.segments"), lambda: self._limit(monitor.COUNT, "monitor.segments", 10)
        )
        self.reset_defaults = self.menu.addAction(
            t("monitor.defaults_capture"), self._reset_capture
        )
        self.menu.addAction(t("monitor.stop_all"), self.stop)
        self.menu.addAction(t("monitor.reports"), self.show_reports)
        self.refresh()

    def show_reports(self) -> None:
        self.refresh()
        t = self.ctx.t
        messages.inform(
            self, t("monitor.reports"), self.summary, t("common.close"), details=self.details
        )

    def _active(self, key: tuple[str, str, bool]) -> bool:
        sink = self.writers.get(key)
        return sink is not None and not sink.wait(0)

    def _toggle(self) -> None:
        if self.log and self._active((self.log.session, self.fmt, False)):
            self.writers[self.log.session, self.fmt, False].stop()
        else:
            self.start()

    def start(self, snapshot: tuple[Record, ...] | None = None) -> None:
        factory = self.ctx.capture_factory
        log = self.log
        if not log or not factory:
            return
        fmt = self.fmt
        key = log.session, fmt, snapshot is not None
        if self._active(key) or snapshot == ():
            return
        t = self.ctx.t
        tls = any(r.tls for r in snapshot) if snapshot else log.tls
        if fmt == "pcapng" and (
            any(r.channel in _NO_PCAP for r in snapshot) if snapshot else log.channel in _NO_PCAP
        ):
            messages.inform(self, t("monitor.capture"), t("monitor.unsupported"), t("common.close"))
            return
        if snapshot and not self.choose():
            return
        if (
            messages.ask(
                self,
                t("monitor.save" if snapshot else "monitor.capture"),
                t("monitor.plaintext" if tls else "monitor.warning"),
                [(t("common.ok"), "accept"), (t("common.cancel"), "reject")],
                default=1,
                details=self.folder,
            )
            != 0
        ):
            return
        settings = self.ctx.settings
        spec = Capture(
            self.folder,
            log.session,
            fmt,
            settings.get(monitor.VIEW),
            settings.get(monitor.CLOCK),
            settings.get(monitor.PRECISION),
            tls,
            settings.get(monitor.SIZE) * MIB,
            settings.get(monitor.COUNT),
            channel=log.channel,
            snapshot=snapshot,
        )
        writer = factory(spec)
        self.writers[key] = writer
        if snapshot is None:
            log.set_sink(fmt, writer)
        self.refresh()

    def stop(self) -> None:
        if self.log:
            for (session, _, snapshot), sink in self.writers.items():
                if session == self.log.session and not snapshot:
                    sink.stop()

    @property
    def has_status(self) -> bool:
        return bool(self.writers or self._pending or self._failures)

    def close_sessions(self, sessions: set[str]) -> bool:
        pending = [key for key in self.writers if key[0] not in sessions]
        deadline = time.monotonic() + 0.5
        for key in pending:
            self.writers[key].stop()
        ok = True
        for key in pending:
            session, fmt, snapshot = key
            sink = self.writers.pop(key)
            finished = sink.wait(max(0.0, deadline - time.monotonic()))
            report = _Report(self.names.get(session, session), fmt, snapshot, sink.progress)
            if not finished:
                self._pending.append((report, sink))
                ok = False
            elif report.progress.state != "done":
                self._failures.appendleft(report)
                ok = False
        if pending:
            self.refresh()
        return ok

    def _closed_reports(self) -> list[_Report]:
        pending: list[tuple[_Report, Sink]] = []
        for report, sink in self._pending:
            if sink.wait(0):
                self._failures.appendleft(replace(report, progress=sink.progress))
            else:
                pending.append((report, sink))
        self._pending = pending
        return [
            replace(report, progress=replace(sink.progress, state="timeout"))
            for report, sink in pending
        ] + list(self._failures)

    def _describe(self, report: _Report) -> str:
        t = self.ctx.t
        return t(
            "monitor.status",
            session=report.name,
            format=(t("monitor.save") + " " if report.snapshot else "")
            + t(f"monitor.fmt.{report.fmt}"),
            state=t(f"monitor.state.{report.progress.state}"),
            seq=report.progress.confirmed,
        )

    def refresh(self) -> None:
        t = self.ctx.t
        sid = self.log.session if self.log else ""
        running = self._active((sid, self.fmt, False))
        self.reset_defaults.setEnabled(
            not self._pending and not any(self._active(key) for key in self.writers)
        )
        self.toggle.setIcon(self.ctx.icons.icon("stop" if running else "save-log"))
        self.toggle.setText(t("monitor.stop" if running else "monitor.start"))
        self.toggle.setEnabled(self.log is not None)
        rows: list[str] = []
        ordered = sorted(
            self.writers.items(),
            key=lambda pair: (
                pair[1].progress.state == "done",
                pair[0][0] != sid,
                pair[0][1] != self.fmt,
            ),
        )
        for (session, fmt, snapshot), sink in ordered:
            rows.append(
                self._describe(
                    _Report(self.names.get(session, session), fmt, snapshot, sink.progress)
                )
            )
        if self.log and self.log.channel in _NO_PCAP and self.fmt == "pcapng":
            rows.insert(0, t("monitor.unsupported"))
        closed = [self._describe(report) for report in self._closed_reports()]
        if closed:
            rows.insert(0, closed[0])
        self.summary = rows[0] if rows else t("monitor.idle", session=self.names.get(sid, sid))
        self.details = "\n".join(rows[1:] + closed[1:])
        label = "   /   ".join(rows) or self.summary
        if label == self.status.text():
            return
        self.status.setText(label)
        self.status.setAccessibleName(label)
        self.status.setToolTip(label)
