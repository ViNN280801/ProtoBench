"""Terminal area: quick buttons, send line, repeat, statistics (UX19, UX36-UX40)."""

from __future__ import annotations

from collections.abc import Callable

from PySide6.QtCore import Qt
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

from protobench.presentation.context import UiContext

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
    """Sending only: the byte log lives in the Exchange dock (UX19)."""

    def __init__(
        self,
        ctx: UiContext,
        parent: QWidget | None = None,
        on_not_implemented: Callable[[], None] | None = None,
    ) -> None:
        super().__init__(parent)
        self._ctx = ctx
        self._on_not_implemented = on_not_implemented
        self.setObjectName("terminal_area")
        self._quick_label = QLabel(self)
        self.quick_add = QToolButton(self)
        self.quick_add.setObjectName("terminal_quick_add")
        self.quick_add.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.quick_add.clicked.connect(self._not_implemented)
        quick = QHBoxLayout()
        quick.addWidget(self._quick_label)
        quick.addStretch(1)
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
        target_layout.addStretch(1)
        self.target_row.setVisible(False)

        self.mode = QComboBox(self)
        self.mode.setObjectName("terminal_mode")
        for mode in MODES:
            self.mode.addItem("", mode)
        self.line = QLineEdit(self)
        self.line.setObjectName("terminal_line")
        self.send = QPushButton(self)
        self.send.setObjectName("terminal_send")
        self.send.setDefault(True)
        self.send.setEnabled(False)
        send_row = QHBoxLayout()
        send_row.addWidget(self.mode)
        send_row.addWidget(self.line, 1)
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
        repeat_row.addWidget(self.repeat_toggle)

        self._stats: dict[str, QLabel] = {name: QLabel(self) for name in STATS}
        self.reset = QPushButton(self)
        self.reset.setObjectName("terminal_stats_reset")
        self.reset.clicked.connect(self._not_implemented)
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
        layout.addLayout(quick)
        layout.addWidget(self.target_row)
        layout.addLayout(send_row)
        layout.addWidget(self._not_connected)
        layout.addLayout(repeat_row)
        layout.addStretch(1)
        layout.addWidget(strip)
        self.mode.currentIndexChanged.connect(self._update_placeholder)
        self.retranslate()

    def set_server_mode(self, enabled: bool) -> None:
        """Show the "to: all / selected" combo (a TCP server channel, UX39)."""
        self.target_row.setVisible(enabled)

    def _not_implemented(self) -> None:
        if self._on_not_implemented is not None:
            self._on_not_implemented()

    def _on_repeat_clicked(self) -> None:
        # The repeat does not run in the skeleton: say so and release the button.
        self._not_implemented()
        self.repeat_toggle.setChecked(False)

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
        self._quick_label.setText(t("terminal.quick"))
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
        self._count_hint.setText(t("terminal.repeat.endless"))
        self._update_repeat_toggle()
        for name, label in self._stats.items():
            label.setText(t(f"terminal.stats.{name}", **STATS[name]))
        self.reset.setText(t("terminal.stats.reset"))
