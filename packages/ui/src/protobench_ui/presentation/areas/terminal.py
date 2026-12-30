"""Terminal area: quick buttons, send line, repeat, statistics (UX19, UX36-UX40)."""

from __future__ import annotations

from collections.abc import Callable
from functools import partial
from typing import TYPE_CHECKING

from PySide6.QtCore import Qt, Signal, QTimer, QObject, QEvent
from PySide6.QtGui import QKeyEvent, QShowEvent
from protobench_ui.application.settings import monitor
from protobench_observation.exchange import Exchange
from protobench_ui.application.terminal_commands import PreparedCommand, prepare_command
from protobench_transports.devices import ChannelKind
from protobench_ui.application.protocol_editor import Checked
from protobench_frames.model.types import Invalid
from protobench_core.validation import Issue
from protobench_engine.session import (
    ChannelSession,
    EventKind,
    SessionStateError,
    Transaction,
)
from protobench_engine.transport import ChannelState, StateChanged, PeersChanged, TxStatus
from protobench_ui.domain.terminal import CommandLine, ENDINGS, InputError
from protobench_ui.presentation.areas.quick import QuickButtons
import time
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QSpinBox,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from protobench_ui.presentation.context import UiContext

if TYPE_CHECKING:
    from protobench_ui.presentation.areas.exchange_feed import ExchangeFeed

MODES = ("hex", "text", "command")
TARGETS = ("all", "selected")
STATS: dict[str, dict[str, object]] = {
    "sent": {"bytes": 0, "frames": 0},
    "received": {"bytes": 0, "frames": 0},
    "crc_errors": {"n": 0},
    "timeouts": {"n": 0},
    "rate": {"rate": "0.0"},
}


class TerminalArea(QWidget):
    """Send commands with an optional preview of the session log."""

    exchange_requested = Signal()

    def __init__(
        self,
        ctx: UiContext,
        parent: QWidget | None = None,
        on_not_implemented: Callable[[], None] | None = None,
    ) -> None:
        super().__init__(parent)
        self._ctx = ctx
        del on_not_implemented
        self.setObjectName("terminal_area")
        self._workspace = False
        self.feed: ExchangeFeed | None = None
        self._quick_label = QLabel(self)
        self._quick_label.setProperty("role", "heading")
        self.quick_add = QToolButton(self)
        self.quick_add.setObjectName("terminal_quick_add")
        self.quick_add.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.buttons = QuickButtons(ctx, self._transmit, self.current)
        self.quick_add.clicked.connect(lambda: self.buttons.edit())
        quick = QHBoxLayout()
        quick.addWidget(self._quick_label)
        quick.addStretch(1)
        self._options = QToolButton(self)
        self._options.setObjectName("terminal_options")
        self._options.setProperty("role", "pill")
        self.quick_add.setProperty("role", "pill")
        self._options.setCheckable(True)
        self._options.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self._options.setVisible(False)
        self._options.toggled.connect(self._show_options)
        quick.addWidget(self._options)
        quick.addWidget(self.quick_add)

        self._target_label = QLabel(self)
        self.target = QComboBox(self)
        self.target.setObjectName("terminal_target")
        for target in TARGETS:
            self.target.addItem("", target)
        self.target_row = QWidget(self)
        target_layout = QHBoxLayout(self.target_row)
        target_layout.setContentsMargins(0, 0, 0, 0)
        target_layout.addWidget(self._target_label)
        target_layout.addWidget(self.target)
        self.peer = QComboBox(self.target_row)
        target_layout.addWidget(self.peer, 1)
        self.target_row.setVisible(False)

        self.mode = QComboBox(self)
        self.mode.setObjectName("terminal_mode")
        for mode in MODES:
            self.mode.addItem("", mode)
        self.line = QLineEdit(self)
        self.line.setObjectName("terminal_line")
        self.send = QPushButton(self)
        self.send.setObjectName("terminal_send")
        self.send.setProperty("role", "send")
        self.ending = QComboBox(self)
        for key in ENDINGS:
            self.ending.addItem("", key)
        self.ending.setCurrentIndex(self.ending.findData(ctx.settings.get(monitor.ENDING)))
        self.mode.setCurrentIndex(self.mode.findData(ctx.settings.get(monitor.MODE)))
        self.send.setEnabled(False)
        send_row = QHBoxLayout()
        self._modes: dict[str, QPushButton] = {}
        self._selector = QFrame(self)
        self._selector.setProperty("role", "segmented")
        self._selector.hide()
        send_row.addWidget(self.mode)
        send_row.addWidget(self._selector)
        send_row.addWidget(self.line, 1)
        send_row.addWidget(self.ending)
        send_row.addWidget(self.send)
        self._not_connected = QLabel(self)
        self._not_connected.setProperty("role", "muted")
        self._not_connected.setWordWrap(True)

        self.repeat = QCheckBox(self)
        self.repeat.setObjectName("terminal_repeat")
        self.period = QSpinBox(self)
        self.period.setObjectName("terminal_period")
        self.period.setRange(1, 3_600_000)
        self.period.setValue(1000)
        self.count = QSpinBox(self)
        self.count.setObjectName("terminal_count")
        self.count.setRange(0, 1_000_000)
        self._count_label = QLabel(self)
        self._count_hint = QLabel(self)
        self._count_hint.setProperty("role", "muted")
        self.repeat_toggle = QPushButton(self)
        self.repeat_toggle.setObjectName("terminal_repeat_toggle")
        self.repeat_toggle.setCheckable(True)
        self.repeat_toggle.toggled.connect(self._update_repeat_toggle)
        self.repeat_toggle.clicked.connect(self._on_repeat_clicked)
        repeat_row = QHBoxLayout()
        for widget in (self.repeat, self.period, self._count_label, self.count, self._count_hint):
            repeat_row.addWidget(widget)
        repeat_row.addStretch(1)
        self._repeat_actions = QHBoxLayout()
        self.defaults = QPushButton(self)
        self.defaults.setObjectName("terminal_defaults")
        self.defaults.clicked.connect(self._reset_defaults)
        self._repeat_actions.addStretch(1)
        self._repeat_actions.addWidget(self.defaults)
        self._repeat_actions.addWidget(self.repeat_toggle)
        self._repeat_controls = QVBoxLayout()
        self._repeat_controls.addLayout(repeat_row)
        self._repeat_controls.addLayout(self._repeat_actions)
        self._repeat_controls.setDirection(QVBoxLayout.Direction.LeftToRight)

        self._stats: dict[str, QLabel] = {name: QLabel(self) for name in STATS}
        self.reset = QPushButton(self)
        self.reset.setObjectName("terminal_stats_reset")
        self.reset.clicked.connect(self.reset_stats)
        strip = QFrame(self)
        strip.setObjectName("terminal_stats")
        strip.setFrameShape(QFrame.Shape.StyledPanel)
        strip_layout = QHBoxLayout(strip)
        strip_layout.setContentsMargins(6, 2, 6, 2)
        for label in self._stats.values():
            strip_layout.addWidget(label)
        strip_layout.addStretch(1)
        strip_layout.addWidget(self.reset)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)  # the session page around it has the margins
        self._layout = layout
        self._command_card = QFrame(self)
        command_layout = QVBoxLayout(self._command_card)
        command_layout.setContentsMargins(0, 0, 0, 0)
        command_layout.addWidget(self.target_row)
        command_layout.addLayout(send_row)
        command_layout.addWidget(self._not_connected)
        self._quick_card = QFrame(self)
        quick_layout = QVBoxLayout(self._quick_card)
        quick_layout.setContentsMargins(0, 0, 0, 0)
        quick_layout.addLayout(quick)
        quick_layout.addWidget(self.buttons)
        self._repeat_card = QFrame(self)
        repeat_layout = QVBoxLayout(self._repeat_card)
        repeat_layout.setContentsMargins(0, 0, 0, 0)
        repeat_layout.addLayout(self._repeat_controls)
        repeat_layout.addWidget(strip)
        layout.addWidget(self._quick_card)
        layout.addWidget(self._command_card)
        layout.addWidget(self._repeat_card)
        layout.addStretch(1)
        self.channel: ChannelSession | None = None
        self.log = Exchange("standalone")
        self._history: list[CommandLine] = []
        self._cursor = 0
        self._draft = CommandLine("hex", "")
        self._busy = False
        self._protocol: Callable[[], Checked | None] = lambda: None
        self._preview_key: tuple[Checked, ChannelKind, str] | None = None
        self._request: PreparedCommand | None = None
        self._request_error: Issue | None = None
        self._repeat_request: PreparedCommand | None = None
        self._timer = QTimer(self)
        self._timer.setTimerType(Qt.TimerType.PreciseTimer)
        self._timer.timeout.connect(self._tick)
        self._rate_start = time.monotonic()
        self._prev_rx = self._prev_tx = 0
        self.rx_rate = self.tx_rate = 0.0
        self._status = QTimer(self)
        self._status.timeout.connect(self.refresh)
        self.period.setValue(ctx.settings.get(monitor.PERIOD))
        self.count.setValue(ctx.settings.get(monitor.TIMES_SENT))
        self.period.valueChanged.connect(
            lambda: ctx.settings.set(monitor.PERIOD, self.period.value())
        )
        self.count.valueChanged.connect(
            lambda: ctx.settings.set(monitor.TIMES_SENT, self.count.value())
        )
        self.mode.currentIndexChanged.connect(self._update_placeholder)
        self.mode.currentIndexChanged.connect(self._on_mode)
        self.ending.currentIndexChanged.connect(self._on_mode)
        self.line.textChanged.connect(self._validate)
        self.line.installEventFilter(self)
        self.target.currentIndexChanged.connect(self._validate)
        self.peer.currentIndexChanged.connect(self._validate)
        self.repeat.clicked.connect(self._on_repeat_check)
        self.line.returnPressed.connect(self.send.click)
        self.send.clicked.connect(self._send_current)
        self.retranslate()

    def set_workspace(self, enabled: bool) -> None:
        """Arrange the existing send controls as cards, without changing the draft."""
        if enabled == self._workspace:
            return
        self._workspace = enabled
        if enabled and self.feed is None:
            from protobench_ui.presentation.areas.exchange_feed import ExchangeFeed

            self.feed = ExchangeFeed(self._ctx, self)
            self.feed.expand.clicked.connect(self.exchange_requested.emit)
            self._layout.addWidget(self.feed, 1)
            buttons = QHBoxLayout(self._selector)
            buttons.setContentsMargins(2, 2, 2, 2)
            buttons.setSpacing(1)
            for mode in ("text", "hex", "command"):
                button = QPushButton(self._selector)
                button.setObjectName("send_mode_" + mode)
                button.setProperty("role", "segment")
                button.setCheckable(True)
                button.setAutoExclusive(True)
                button.clicked.connect(partial(self.mode.setCurrentIndex, self.mode.findData(mode)))
                buttons.addWidget(button)
                self._modes[mode] = button
        line = self.fontMetrics().height()
        for frame in (self._quick_card, self._command_card, self._repeat_card):
            frame.setProperty("role", "card" if enabled else None)
            frame.style().unpolish(frame)
            frame.style().polish(frame)
            x, y = (line, line * 2 // 3) if enabled else (0, 0)
            layout = frame.layout()
            assert layout is not None
            layout.setContentsMargins(x, y, x, y)
        self._layout.insertWidget(0, self._command_card if enabled else self._quick_card)
        self._layout.setStretch(3, 0 if enabled else 1)
        self._layout.setSpacing(line * 3 // 4 if enabled else -1)
        self._selector.setVisible(enabled)
        self.mode.setVisible(not enabled)
        self._options.setVisible(enabled)
        self._repeat_controls.setDirection(
            QVBoxLayout.Direction.TopToBottom if enabled else QVBoxLayout.Direction.LeftToRight
        )
        if self.feed is not None:
            self.feed.setVisible(enabled)
        if self.repeat.isChecked():
            self._options.setChecked(True)
        self._show_options()
        self.retranslate()

    def _show_options(self) -> None:
        if self._workspace and self.repeat.isChecked() and not self._options.isChecked():
            self._options.setChecked(True)
        self._repeat_card.setVisible(not self._workspace or self._options.isChecked())

    def showEvent(self, event: QShowEvent) -> None:  # noqa: N802
        super().showEvent(event)
        if self.feed is not None and self._workspace:
            self.feed.refresh(self.log)

    def bind_protocol(self, provider: Callable[[], Checked | None]) -> None:
        self._protocol = provider
        self._validate()

    def set_server_mode(self, enabled: bool) -> None:
        """Show the "to: all / selected" combo (a TCP server channel, UX39)."""
        self.target_row.setVisible(enabled)

    def bind(self, channel: ChannelSession | None, log: Exchange) -> None:
        self.channel = channel
        self.log = log
        if channel is not None:
            self.destroyed.connect(
                channel.subscribe(frozenset({EventKind.STATE, EventKind.PEERS}), self._event)
            )
            self._status.start(200)
        self._validate()

    def _event(self, event: object) -> None:
        if isinstance(event, PeersChanged):
            peer = self.peer.currentText()
            self.peer.clear()
            self.peer.addItems(event.peers)
            if peer:
                self.peer.setCurrentIndex(self.peer.findText(peer))
        if isinstance(event, StateChanged):
            if event.state != ChannelState.OPEN:
                self._stop()
                self.peer.clear()
            elif self.channel and self.channel.target_required:
                self.target.setCurrentIndex(1)
        self._validate()

    def current(self) -> CommandLine:
        return CommandLine(
            str(self.mode.currentData()), self.line.text(), str(self.ending.currentData())
        )

    def _on_mode(self) -> None:
        line = self.current()
        self._ctx.settings.set(monitor.MODE, line.mode)
        self._ctx.settings.set(monitor.ENDING, line.ending)
        self._validate()

    def _reason(self) -> str:
        if self.channel is None or self.channel.state != ChannelState.OPEN:
            return "terminal.not_connected"
        if self._busy:
            return "monitor.sending"
        if not self.channel.manual_allowed:
            return "channel.error.session_busy"
        if not self.target_row.isHidden():
            if not self.peer.count():
                return "network.error.no_clients"
            if self.target.currentIndex() == 1 and not self.peer.currentText():
                return "network.error.peer_required"
            if self.channel.target_required and self.target.currentIndex() == 0:
                return "network.error.peer_required"
        return ""

    def _command_preview(self, text: str) -> tuple[int, str]:
        checked = self._protocol()
        if checked is None or checked.protocol is None or not checked.protocol.commands:
            self._request = None
            self._preview_key = None
            return 0, self._ctx.t("terminal.command_protocol")
        key = self._preview_key
        if key is None or key[0] is not checked or key[1:] != (self.log.channel, text):
            self._preview_key = checked, self.log.channel, text
            self._request = None
            self._request_error = None
            try:
                self._request = prepare_command(
                    checked.protocol, self.log.channel, text, compiler=checked.compiler
                )
            except Invalid as exc:
                self._request_error = exc.problem
        if self._request_error is not None:
            return 0, self._ctx.issue_text(self._request_error)
        assert self._request is not None
        return self._request.size, ""

    def _preview(self, line: CommandLine) -> tuple[int, str]:
        if line.mode == "command":
            return self._command_preview(line.text)
        self._request = None
        self._preview_key = None
        try:
            return len(line.data()), ""
        except InputError as exc:
            return 0, self._ctx.t(
                "monitor.bad_hex" if line.mode == "hex" else "monitor.bad_escape",
                position=exc.offset + 1,
            )

    def _validate(self) -> None:
        t = self._ctx.t
        line = self.current()
        self.ending.setVisible(line.mode == "text")
        if self._modes:
            self._modes[line.mode].setChecked(True)
        self.peer.setEnabled(self.target.currentIndex() == 1)
        reason = self._reason()
        n, error = self._preview(line)
        if self._timer.isActive() and self._repeat_request is not self._request:
            self._stop()
            return
        valid = n > 0 and not error
        raw = line.mode != "command"
        self.quick_add.setEnabled(raw and valid and len(line.text) <= 1900)
        self.quick_add.setToolTip(t("terminal.quick_add_tip" if raw else "terminal.command_quick"))
        self.send.setEnabled(valid and not reason and not self._timer.isActive())
        self.buttons.setEnabled(raw and not self._timer.isActive())
        self.repeat_toggle.setEnabled(self._timer.isActive() or self.send.isEnabled())
        hint = error or (t(reason) if reason else t("monitor.length", n=n))
        if self._workspace and not error and reason == "terminal.not_connected":
            hint = t("workspace.disconnected")
        self._not_connected.setText(hint)
        self.send.setToolTip(
            t("terminal.send_reason") if reason == "terminal.not_connected" else hint
        )
        if bool(self.line.property("invalid")) != bool(error):
            self.line.setProperty("invalid", bool(error))
            self.line.style().unpolish(self.line)
            self.line.style().polish(self.line)

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if (
            watched is self.line
            and isinstance(event, QKeyEvent)
            and event.type() == QEvent.Type.KeyPress
        ):
            if event.key() in (Qt.Key.Key_Up, Qt.Key.Key_Down) and self._history:
                if self._cursor == len(self._history):
                    self._draft = self.current()
                step = -1 if event.key() == Qt.Key.Key_Up else 1
                self._cursor = max(0, min(len(self._history), self._cursor + step))
                line = (
                    self._draft
                    if self._cursor == len(self._history)
                    else self._history[self._cursor]
                )
                self.mode.setCurrentIndex(self.mode.findData(line.mode))
                self.ending.setCurrentIndex(self.ending.findData(line.ending))
                self.line.setText(line.text)
                return True
        return super().eventFilter(watched, event)

    def _transmit(self, line: CommandLine) -> None:
        if self.channel is None or self._reason():
            self._stop()
            return
        target = (
            self.peer.currentText()
            if not self.target_row.isHidden() and self.target.currentIndex()
            else None
        )
        try:
            if line.mode == "command":
                request = self._request
                key = self._preview_key
                if (
                    request is None
                    or key is None
                    or key[0].protocol is None
                    or self._protocol() is not key[0]
                    or key[1:] != (self.log.channel, line.text)
                    or (self._timer.isActive() and request is not self._repeat_request)
                ):
                    self._stop()
                    return
                tx = self.channel.send_manual_command(
                    key[0].protocol,
                    request.command_id,
                    request.params,
                    channel=key[1],
                    target=target,
                    compiler=key[0].compiler,
                )
            else:
                tx = self.channel.send_manual(line.data(), target)
        except Invalid as exc:
            self._request_error = exc.problem
            self._request = None
            self._stop()
            return
        except SessionStateError:
            self._stop()
            return
        self._busy = True
        if not self._history or self._history[-1] != line:
            self._history.append(line)
            del self._history[:-100]
        self._cursor = len(self._history)
        tx.on_done(self._done)
        self._validate()

    def _done(self, tx: Transaction) -> None:
        self._busy = False
        if tx.status not in (TxStatus.SENT, TxStatus.ANSWERED):
            self._stop()
        self._validate()

    def _send_current(self) -> None:
        if self.repeat.isChecked():
            self.repeat_toggle.click()
        else:
            self._transmit(self.current())

    def _on_repeat_check(self, checked: bool) -> None:
        if not checked:
            self._stop()

    def _on_repeat_clicked(self) -> None:
        if not self.repeat_toggle.isChecked() or self._reason():
            self._stop()
            return
        self._remaining = self.count.value()
        self._command = self.current()
        self._repeat_request = self._request
        self._destination = self.peer.currentText()
        self.repeat.setChecked(True)
        self._show_options()
        for w in self._locked():
            w.setEnabled(False)
        self._timer.start(self.period.value())
        self._tick()

    def _reset_defaults(self) -> None:
        if self._timer.isActive():
            return
        self.repeat.setChecked(False)
        self.mode.setCurrentIndex(self.mode.findData(monitor.MODE.default))
        self.ending.setCurrentIndex(self.ending.findData(monitor.ENDING.default))
        self.period.setValue(monitor.PERIOD.default)
        self.count.setValue(monitor.TIMES_SENT.default)
        # Another session may have changed shared defaults without editing this tab.
        for key in (monitor.MODE, monitor.ENDING, monitor.PERIOD, monitor.TIMES_SENT):
            self._ctx.settings.reset(key)

    def _locked(self) -> tuple[QWidget, ...]:
        return (
            self.period,
            self.count,
            self.line,
            self.mode,
            self._selector,
            self.ending,
            self.target_row,
            self.defaults,
        )

    def _tick(self) -> None:
        if self._busy:
            return
        if self.target.currentIndex() and self.peer.currentText() != self._destination:
            self._stop()
            return
        self._transmit(self._command)
        if self._remaining:
            self._remaining -= 1
            if not self._remaining:
                self._stop()

    def _stop(self) -> None:
        self._timer.stop()
        self._repeat_request = None
        self.repeat_toggle.setChecked(False)
        self.repeat.setChecked(False)
        for w in self._locked():
            w.setEnabled(True)
        self._validate()

    def reset_stats(self) -> None:
        self.log.reset_stats()
        self._prev_rx = self._prev_tx = 0
        self.rx_rate = self.tx_rate = 0.0
        self._rate_start = time.monotonic()
        self.refresh()

    def refresh(self) -> None:
        self._validate()
        if self.feed is not None and self._workspace and self.isVisible():
            self.feed.refresh(self.log)
        stats = self.log.stats
        now = time.monotonic()
        dt = now - self._rate_start
        if dt >= 1:
            self.rx_rate = (stats.rx_bytes - self._prev_rx) / (1024 * dt)
            self.tx_rate = (stats.tx_bytes - self._prev_tx) / (1024 * dt)
            self._prev_rx, self._prev_tx = stats.rx_bytes, stats.tx_bytes
            self._rate_start = now
        t = self._ctx.t
        self._stats["sent"].setText(
            t("terminal.stats.sent", bytes=stats.tx_bytes, frames=stats.tx_frames)
        )
        self._stats["received"].setText(
            t("terminal.stats.received", bytes=stats.rx_bytes, frames=stats.rx_frames)
        )
        self._stats["crc_errors"].setText(t("monitor.errors", n=stats.errors))
        self._stats["timeouts"].setText(t("terminal.stats.timeouts", n=stats.timeouts))
        self._stats["rate"].setText(t("terminal.stats.rate", rate=f"{self.rx_rate:.1f}"))

    def shutdown(self) -> None:
        self._stop()
        self._status.stop()

    def _update_repeat_toggle(self) -> None:
        t = self._ctx.t
        checked = self.repeat_toggle.isChecked()
        self.repeat_toggle.setText(
            t("terminal.repeat.stop" if checked else "terminal.repeat.start")
        )
        self.repeat_toggle.setIcon(self._ctx.icons.icon("stop" if checked else "send-repeat"))

    def _update_placeholder(self) -> None:
        mode = self.mode.currentData()
        if isinstance(mode, str):
            self.line.setPlaceholderText(self._ctx.t(f"terminal.placeholder.{mode}"))

    def retranslate(self) -> None:
        """Every text in the current language."""
        t = self._ctx.t
        self._quick_label.setText(t("workspace.quick" if self._workspace else "terminal.quick"))
        self._options.setText(t("workspace.repeat"))
        self._options.setIcon(self._ctx.icons.icon("settings"))
        self._selector.setAccessibleName(t("terminal.mode.label"))
        for mode, button in self._modes.items():
            button.setText(t(f"terminal.mode.{mode}"))
        if self.feed is not None:
            self.feed.retranslate()
        self.quick_add.setText(t("terminal.quick_add"))
        self.quick_add.setIcon(self._ctx.icons.icon("quick-send"))
        self.quick_add.setToolTip(t("terminal.quick_add_tip"))
        self._target_label.setText(t("terminal.target.label"))
        self.target.setAccessibleName(t("terminal.target.label"))
        for index, target in enumerate(TARGETS):
            self.target.setItemText(index, t(f"terminal.target.{target}"))
        for index, mode in enumerate(MODES):
            self.mode.setItemText(index, t(f"terminal.mode.{mode}"))
        self.mode.setAccessibleName(t("terminal.mode.label"))
        self.line.setAccessibleName(t("terminal.line"))
        self._update_placeholder()
        self.send.setText(t("terminal.send"))
        self.send.setIcon(self._ctx.icons.icon("send"))
        self.send.setToolTip(t("terminal.send_reason"))
        self._not_connected.setText(t("terminal.not_connected"))
        self.repeat.setText(t("terminal.repeat.every"))
        self.period.setSuffix(t("terminal.repeat.ms"))
        self.period.setAccessibleName(t("terminal.repeat.period"))
        self._count_label.setText(t("terminal.repeat.times"))
        self.count.setAccessibleName(t("terminal.repeat.count"))
        self._count_label.setBuddy(self.count)
        self._count_hint.setText(t("terminal.repeat.endless"))
        self.count.setAccessibleDescription(self._count_hint.text())
        self._update_repeat_toggle()
        for name, label in self._stats.items():
            label.setText(t(f"terminal.stats.{name}", **STATS[name]))
        self.defaults.setText(t("common.reset_defaults"))
        self.defaults.setToolTip(t("terminal.defaults_tip"))
        self.reset.setText(t("terminal.stats.reset"))
        self.ending.setAccessibleName(t("monitor.ending"))
        self.peer.setAccessibleName(t("exchange.column.client"))
        for i, key in enumerate(ENDINGS):
            self.ending.setItemText(i, t(f"monitor.end.{key}"))
        self.refresh()
