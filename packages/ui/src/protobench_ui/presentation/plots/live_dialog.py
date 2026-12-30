"""Modeless, per-session preview and live view of one numeric signal over time."""

from __future__ import annotations

from dataclasses import replace
from enum import Enum, auto

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QColor, QIcon, QPixmap
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from protobench_ui.application.plot_series import PlotSeriesController
from protobench_ui.domain.plot_settings import (
    AxisSettings,
    GridLineStyle,
    GridSettings,
    LegendSettings,
    MARKER_SHAPES,
    PEN_STYLES,
    PlotSettings,
    palette_for,
)
from protobench_ui.presentation.areas.workspace_cards import CardCaption, WorkspaceCard
from protobench_ui.presentation.context import UiContext
from protobench_ui.presentation.plots.live_canvas import LiveCanvas
from protobench_ui.presentation.plots.live_sources import HISTORY_LIMIT, LiveHistories, LiveInput


class _State(Enum):
    PREVIEW = auto()
    RUNNING = auto()
    PAUSED = auto()
    STOPPED = auto()


class LivePlotDialog(QDialog):
    """Configuration is local to this view. The normal plot and its undo stack stay intact."""

    def __init__(self, ctx: UiContext, parent: QWidget, interval_ms: int) -> None:
        super().__init__(parent)
        self.setObjectName("live_plot")
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self._ctx = ctx
        self._state = _State.PREVIEW
        self._choices: list[LiveInput] = []
        self._input: LiveInput | None = None
        self._histories = LiveHistories()
        self._trace = PlotSeriesController(HISTORY_LIMIT)
        self._updating = False
        self._skipped = 0
        self.timer = QTimer(self)
        self.timer.setInterval(interval_ms)
        self.timer.timeout.connect(self.refresh)
        self.finished.connect(self._release)
        self._build()
        self.retranslate()
        self._wire()
        em = self.fontMetrics().height()
        available = self.screen().availableGeometry()
        self.resize(
            min(60 * em, available.width() * 9 // 10), min(31 * em, available.height() * 9 // 10)
        )

    def _build(self) -> None:
        self.state_label = QLabel(self)
        self.state_label.setProperty("role", "chip")
        self.guide = QLabel(self)
        self.guide.setWordWrap(True)
        self.guide.setTextFormat(Qt.TextFormat.PlainText)
        self.guide.setProperty("role", "muted")
        head = QHBoxLayout()
        head.addWidget(self.state_label)
        head.addWidget(self.guide, 1)

        self.options = QScrollArea(self)
        self.options.setFrameShape(QFrame.Shape.NoFrame)
        self.options.setWidgetResizable(True)
        form_card = WorkspaceCard(self.options)
        form_card.expand()
        self.options.setWidget(form_card)
        self.options.viewport().setAutoFillBackground(False)
        form_card.setAutoFillBackground(False)
        self.source = QComboBox(form_card)
        self.source.setMinimumContentsLength(12)
        self.source.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon
        )
        self._source_label = QLabel(form_card)
        self._source_label.setProperty("role", "heading")
        self._source_label.setBuddy(self.source)
        form_card.body.addWidget(self._source_label)
        form_card.body.addWidget(self.source)
        self.seconds = QSpinBox(form_card)
        self.seconds.setRange(0, 86400)
        self.seconds.setValue(30)
        self.stroke = QComboBox(form_card)
        self.width_box = QSpinBox(form_card)
        self.width_box.setRange(1, 8)
        self.width_box.setValue(2)
        self.color = QComboBox(form_card)
        self.marker = QComboBox(form_card)
        self.grid = QCheckBox(form_card)
        self.grid.setChecked(True)
        self.reset = QPushButton(form_card)
        self._labels: dict[str, QLabel] = {}
        form = QFormLayout()
        form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)
        for key, widget in (
            ("live_plot.window", self.seconds),
            ("live_plot.stroke", self.stroke),
            ("live_plot.width", self.width_box),
            ("live_plot.color", self.color),
            ("plots.lbl_curve_marker", self.marker),
        ):
            label = QLabel(form_card)
            label.setBuddy(widget)
            self._labels[key] = label
            form.addRow(label, widget)
        form_card.body.addLayout(form)
        form_card.body.addWidget(self.grid)
        form_card.body.addStretch(1)
        form_card.body.addWidget(self.reset)
        chart = WorkspaceCard(self)
        chart.expand()
        self.readout = CardCaption(chart, role="heading")
        self.canvas = LiveCanvas(self._ctx, self._trace, parent=chart)
        self.empty = QLabel(chart)
        self.empty.setWordWrap(True)
        self.empty.setTextFormat(Qt.TextFormat.PlainText)
        self.empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        chart.body.addWidget(self.readout)
        chart.body.addWidget(self.empty, 1)
        chart.body.addWidget(self.canvas.widget, 1)
        body = QHBoxLayout()
        body.addWidget(self.options)
        body.addWidget(chart, 1)
        self.follow = QPushButton(self)
        self.primary = QPushButton(self)
        self.primary.setProperty("role", "send")
        self.dismiss = QPushButton(self)
        for button in (self.follow, self.reset, self.primary, self.dismiss):
            button.setAutoDefault(False)
        foot = QHBoxLayout()
        foot.addWidget(self.follow)
        foot.addStretch(1)
        foot.addWidget(self.dismiss)
        foot.addWidget(self.primary)
        layout = QVBoxLayout(self)
        layout.addLayout(head)
        layout.addLayout(body, 1)
        layout.addLayout(foot)

    def _wire(self) -> None:
        self.primary.clicked.connect(self._advance)
        self.dismiss.clicked.connect(self._dismiss)
        self.reset.clicked.connect(self._reset)
        self.follow.clicked.connect(self.canvas.resume_auto_scroll)
        self.source.currentIndexChanged.connect(self._select)
        self.grid.toggled.connect(self._render)
        self.seconds.valueChanged.connect(self._render)
        self.width_box.valueChanged.connect(self._render)
        for combo in (self.stroke, self.marker, self.color):
            combo.currentIndexChanged.connect(self._render)

    def set_sources(self, choices: list[LiveInput], preferred: object = None) -> None:
        """Preserve the current selection, never switch an active view to a different run."""
        if self._state is _State.STOPPED:
            return
        current = self._input
        if current is not None and current not in choices and self._state is not _State.PREVIEW:
            self._stop()
            return
        self._histories.retain(choices)
        self._choices = choices
        self._updating = True
        self.source.clear()
        for i, item in enumerate(choices):
            self.source.addItem(item.label(self._ctx))
            if item == current or (current is None and item.key == preferred):
                self.source.setCurrentIndex(i)
        if choices and self.source.currentIndex() < 0:
            self.source.setCurrentIndex(0)
        self._updating = False
        self._select()

    def _select(self) -> None:
        if self._updating:
            return
        index = self.source.currentIndex()
        selected = self._choices[index] if index >= 0 else None
        if selected != self._input:
            running = self._state is _State.RUNNING
            if running and self._input is not None:
                self._histories.pull(self._input)
                self._histories.stop()
            self._input = selected
            self._trace = (
                self._histories.select(selected, running=running)
                if selected
                else PlotSeriesController()
            )
            self._skipped = self._histories.skipped(selected) if selected else 0
            self._render()
        elif (
            self._state is _State.PREVIEW
            and selected
            and self._trace.last_x(selected.curve.id) is None
        ):
            self.refresh()
        self._controls()

    def _advance(self) -> None:
        if self._input is None or self._state is _State.STOPPED:
            return
        if self._state is _State.RUNNING:
            self._freeze()
            self._state = _State.PAUSED
        else:
            if self._state is _State.PREVIEW:
                self._histories.start(self._input)
            self._histories.pull(self._input)
            self._skipped = self._histories.skipped(self._input)
            self._state = _State.RUNNING
            self._render()
            self.timer.start()
        self._controls()

    def _freeze(self) -> None:
        if self._input is not None:
            self._histories.pull(self._input)
            self._skipped = self._histories.skipped(self._input)
        # Continue draining the bounded source into the original history while paused.
        snapshot = PlotSeriesController(HISTORY_LIMIT)
        for curve in self.canvas.settings.curves:
            snapshot.add_series(curve)
            snapshot.ingest_values(curve.id, self._trace.points(curve.id))
        self.canvas.bind_time_series(
            snapshot, self.canvas.settings, fit_all=not self.seconds.value()
        )

    def _dismiss(self) -> None:
        if self._state in (_State.PREVIEW, _State.STOPPED):
            self.reject()
        else:
            self._stop()

    def _stop(self) -> None:
        self.timer.stop()
        if self._state is _State.RUNNING:
            self._freeze()
        self._state = _State.STOPPED
        self._histories.stop()
        self._histories.retain([])
        self._controls()

    def _release(self) -> None:
        self.timer.stop()
        self._state = _State.STOPPED
        self._histories.stop()
        self._histories.retain([])
        self.canvas.close_plot()

    def refresh(self) -> None:
        if self._input is None or self._state is _State.STOPPED:
            return
        if not self._histories.pull(self._input):
            return
        if self._state is not _State.PAUSED:
            self.canvas.refresh_data()
            self._readout()
        skipped = self._histories.skipped(self._input)
        if self._skipped != skipped:
            self._skipped = skipped
            self._controls()

    def _reset(self) -> None:
        self._updating = True
        self.seconds.setValue(30)
        self.stroke.setCurrentIndex(0)
        self.width_box.setValue(2)
        self.color.setCurrentIndex(0)
        self.marker.setCurrentIndex(0)
        self.grid.setChecked(True)
        self._updating = False
        self._render()

    def _render(self) -> None:
        if self._updating or self._input is None:
            return
        t = self._ctx.t
        curve = replace(
            self._input.curve,
            style=PEN_STYLES[self.stroke.currentIndex()],
            marker=MARKER_SHAPES[self.marker.currentIndex()],
            color_slot=self.color.currentIndex(),
            width=float(self.width_box.value()),
            end_label=False,
        )
        settings = PlotSettings(
            curves=(curve,),
            title_text=self._input.label(self._ctx),
            title_visible=False,
            x=AxisSettings(title=t("plots.axis_time"), unit=t("plot_input.seconds")),
            left_y=AxisSettings(title=curve.title[:128], unit=curve.unit),
            auto_scroll_window_s=float(self.seconds.value() or 30),
            max_points=HISTORY_LIMIT,
            grid=GridSettings(
                major=GridLineStyle(
                    visible=self.grid.isChecked(), color=self._ctx.themes.theme.colors["border"]
                )
            ),
            legend=LegendSettings(visible=False),
        )
        series = (
            self._trace if self._state in (_State.PREVIEW, _State.RUNNING) else self.canvas.series
        )
        self.canvas.bind_time_series(series, settings, fit_all=not self.seconds.value())
        self._readout()

    def _readout(self) -> None:
        t = self._ctx.t
        self.empty.setVisible(self._input is None)
        self.canvas.widget.setVisible(self._input is not None)
        self.readout.setVisible(self._input is not None)
        if self._input is None:
            return
        curve = self._input.curve
        xs, ys = self.canvas.curves[curve.id].getOriginalDataset()
        if xs is None or not len(xs):
            text = (
                t("live_plot.waiting")
                if self._state is not _State.STOPPED
                else t("live_plot.no_samples")
            )
        else:
            text = t(
                "live_plot.readout",
                title=curve.title,
                value=f"{ys[-1]:.7g} {curve.unit}".strip(),
                time=f"{xs[-1]:.5g}",
                count=len(xs),
            )
        self.readout.set_caption(text)

    def _controls(self) -> None:
        t = self._ctx.t
        state, action, hint, dismiss = {
            _State.PREVIEW: (
                "live_plot.preview",
                "live_plot.start",
                "live_plot.setup",
                "common.cancel",
            ),
            _State.RUNNING: (
                "live_plot.live",
                "live_plot.pause",
                "live_plot.running",
                "live_plot.stop",
            ),
            _State.PAUSED: (
                "live_plot.paused",
                "live_plot.resume",
                "live_plot.frozen",
                "live_plot.stop",
            ),
            _State.STOPPED: (
                "live_plot.done",
                "live_plot.start",
                "live_plot.finished",
                "common.close",
            ),
        }[self._state]
        self.state_label.setText(t(state))
        message = t(hint)
        if self._skipped:
            message = t("live_plot.skipped", count=self._skipped) + " " + message
        self.guide.setText(message)
        self.primary.setText(t(action))
        self.dismiss.setText(t(dismiss))
        self.primary.setVisible(self._state is not _State.STOPPED)
        self.primary.setEnabled(self._input is not None)
        self.follow.setVisible(self._input is not None)
        self.source.setEnabled(
            bool(self._choices) and self._state in (_State.PREVIEW, _State.RUNNING)
        )
        self.source.setToolTip(self.source.currentText())
        self._readout()

    def retranslate(self) -> None:
        t = self._ctx.t
        self.setWindowTitle(t("live_plot.title"))
        self._source_label.setText(t("plot_input.source"))
        self.source.setPlaceholderText(t("plot_input.no_data"))
        self.empty.setText(t("plot_input.first_reply"))
        self.seconds.setSuffix(t("live_plot.seconds"))
        self.seconds.setSpecialValueText(t("live_plot.available"))
        self.seconds.setToolTip(t("live_plot.limit", count=HISTORY_LIMIT))
        self.grid.setText(t("plots.lbl_major_grid"))
        self.reset.setText(t("common.reset_defaults"))
        self.reset.setToolTip(t("plots.reset_defaults_tip"))
        self.follow.setText(t("plots.follow"))
        self.follow.setToolTip(t("plots.follow_tip"))
        for key, label in self._labels.items():
            label.setText(t(key))
        self._updating = True
        for i, source in enumerate(self._choices):
            self.source.setItemText(i, source.label(self._ctx))
        for combo, keys, default in (
            (self.stroke, PEN_STYLES, 0),
            (self.marker, MARKER_SHAPES, 0),
        ):
            current = combo.currentIndex()
            combo.clear()
            for option in keys:
                combo.addItem(
                    t("plots.style_" + option)
                    if combo is self.stroke
                    else t("plots.marker_" + option)
                )
            combo.setCurrentIndex(current if current >= 0 else default)
        selected = self.color.currentIndex()
        self.color.clear()
        theme = self._ctx.themes.theme
        for i, value in enumerate(palette_for(theme.scheme == "dark")):
            swatch = QPixmap(self.color.iconSize())
            swatch.fill(QColor(value))
            self.color.addItem(QIcon(swatch), t("plots.palette_slot", n=i + 1))
        self.color.setCurrentIndex(max(0, selected))
        self._updating = False
        self.canvas.widget.setBackground(theme.colors["base"])
        for side in ("bottom", "left"):
            axis = self.canvas.plot_item.getAxis(side)
            axis.setPen(theme.colors["border"])
            axis.setTextPen(theme.colors["window_text"])
        self._render()
        self._controls()
