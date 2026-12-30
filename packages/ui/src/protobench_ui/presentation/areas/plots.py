"""Plots area: lazy pyqtgraph stacked plots, live series, settings panel and templates.

``PlotsArea.__init__`` and ``retranslate`` load NO pyqtgraph and NO numpy: pyqtgraph widgets
are created only by ``add_plot_widget`` (or the ``plots_add`` button / ``add_default_plot``
action) after first paint. Persistence goes exclusively through ``ctx.settings``.
"""

from __future__ import annotations

from collections.abc import Callable, Hashable, Iterable, Mapping
from contextlib import ExitStack
from dataclasses import replace as dc_replace
from pathlib import Path
import time
import weakref
from typing import TYPE_CHECKING, Any, cast
import zlib

from PySide6.QtCore import Qt, QTimer, QObject, QEvent, Signal
from PySide6.QtGui import QCloseEvent, QShowEvent, QUndoStack
import shiboken6
from PySide6.QtWidgets import (
    QAbstractButton,
    QComboBox,
    QFileDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QStackedWidget,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from protobench_ui import lazy
from protobench_ui.presentation.areas.workspace_cards import CardCaption, WorkspaceCard
from protobench_ui.application.plot_series import (
    PlotSeriesHub,
    PullResult,
    document_alignment_defaults,
    document_series_expressions,
    plot_settings_from_document,
    role_series_from_document,
)
from protobench_ui.domain.plot_settings import AxisSettings, CurveSettings, PlotSettings
from protobench_ui.application.plot_templates import (
    PlotTemplateStore,
    SaveResult,
    load_template_file,
    save_template_file,
    template_file_path,
)
from protobench_ui.application.settings.app_keys import PLOT_SPLIT
from protobench_core.validation import Issue
from protobench_ui.presentation.context import UiContext
from protobench_ui.presentation.panel_splitter import WorkspaceColumns
from protobench_ui.presentation.plots.exchange import (
    EXCHANGE_PREFIX,
    ExchangeFields,
    exchange_curve,
)
from protobench_ui.presentation.plots.panel import PlotSettingsPanel
from protobench_ui.presentation.plots.undo import PlotSettingsCommand

if TYPE_CHECKING:
    from protobench_ui.application.export_layouts import PlotSeriesSource
    from protobench_engine.run_recording import RunRecordingJob
    from protobench_ui.application.protocol_editor import Checked
    from protobench_ui.presentation.plots.live_dialog import LivePlotDialog
    from protobench_storage.experiment import ExperimentDocument
    from protobench_ui.presentation.program_tab.live_series import RunPlotSource

REFRESH_INTERVAL_MS = 50


class PlotsArea(QWidget):
    """Stacked plots with a shared X axis and a right-side undoable settings panel.

    Default active plot after ``add_plot_widget`` is the newly added canvas so immediate
    edits affect the plot just added; clicking or focusing any plot canvas switches the
    settings panel target to that plot (UX67).
    """

    terminal_requested = Signal()

    def __init__(
        self,
        ctx: UiContext,
        parent: QWidget | None = None,
        on_not_implemented: Callable[[], None] | None = None,
    ) -> None:
        super().__init__(parent)
        self._ctx = ctx
        self._on_not_implemented = on_not_implemented
        self.setObjectName("plots_area")

        self.live_dialog: LivePlotDialog | None = None
        self._checked_protocol: Checked | None = None
        self.live_button = QToolButton(self)
        self.live_button.setObjectName("plots_live")
        self.live_button.clicked.connect(self.open_live_plot)
        self.add_plot = QToolButton(self)
        self.add_plot.setObjectName("plots_add")
        self.export = QToolButton(self)
        self.export.setObjectName("plots_export")
        self.export.setEnabled(True)
        self.cursor_toggle = QToolButton(self)
        self.cursor_toggle.setObjectName("plots_cursor")
        self.cursor_toggle.setCheckable(True)
        self.cursor_toggle.setEnabled(False)
        self.follow_button = QToolButton(self)
        self.follow_button.setObjectName("plots_follow")
        self.follow_button.setEnabled(False)
        self.settings_toggle = QToolButton(self)
        self.settings_toggle.setObjectName("plots_settings_toggle")
        self.settings_toggle.setCheckable(True)
        for button in (
            self.add_plot,
            self.live_button,
            self.export,
            self.cursor_toggle,
            self.follow_button,
            self.settings_toggle,
        ):
            button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
            button.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.add_plot.clicked.connect(self._on_empty_action)
        self.export.clicked.connect(self.open_export_dialog)
        self.cursor_toggle.toggled.connect(self._on_cursor_toolbar_toggled)
        self.follow_button.clicked.connect(self.resume_auto_scroll)
        bar = QHBoxLayout()
        bar.addWidget(self.live_button)
        bar.addWidget(self.add_plot)
        bar.addWidget(self.export)
        bar.addWidget(self.cursor_toggle)
        bar.addWidget(self.follow_button)
        bar.addStretch(1)
        bar.addWidget(self.settings_toggle)

        self._exchange = ExchangeFields()
        self._source_row = QWidget(self)
        source_layout = QHBoxLayout(self._source_row)
        source_layout.setContentsMargins(0, 0, 0, 0)
        self._source_label = QLabel(self._source_row)
        self.field_combo = QComboBox(self._source_row)
        self.field_combo.setObjectName("plots_source")
        self.field_combo.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon
        )
        self.field_combo.setMinimumContentsLength(8)
        self._source_label.setBuddy(self.field_combo)
        self.remove_button = QPushButton(self._source_row)
        self.remove_button.setObjectName("plots_remove")
        self.remove_button.clicked.connect(self._remove_active_plot)
        source_layout.addWidget(self._source_label)
        source_layout.addWidget(self.field_combo, 1)
        source_layout.addWidget(self.remove_button)

        self.card = QFrame(self)
        self.card.setObjectName("plots_empty")
        self.card.setProperty("role", "card")
        self.card.setFrameShape(QFrame.Shape.StyledPanel)
        self._title = QLabel(self.card)
        font = self._title.font()
        font.setPointSizeF(font.pointSizeF() * 1.4)
        font.setBold(True)
        self._title.setFont(font)
        self._hint = QLabel(self.card)
        self._hint.setWordWrap(True)
        self._hint.setProperty("role", "muted")
        self._hint.setTextFormat(Qt.TextFormat.PlainText)
        self.action = QPushButton(self.card)
        self.action.setObjectName("plots_empty_action")
        self.action.clicked.connect(self._on_empty_action)
        inner = QGridLayout(self.card)
        inner.addWidget(self._title, 0, 0)
        inner.addWidget(self.action, 0, 1, Qt.AlignmentFlag.AlignRight)
        inner.addWidget(self._hint, 1, 0, 1, 2)
        card_page = QWidget(self)
        # The center column gives Qt the actual width for measuring the wrapped hint.
        card_outer = QGridLayout(card_page)
        card_outer.setContentsMargins(0, 0, 0, 0)
        card_outer.addWidget(self.card, 1, 1)
        card_outer.setColumnStretch(0, 1)
        card_outer.setColumnStretch(2, 1)
        card_outer.setRowStretch(0, 1)
        card_outer.setRowStretch(2, 2)

        self._canvas_host = WorkspaceCard(self)
        self.canvas_layout = self._canvas_host.body
        self._metrics: list[tuple[CardCaption, CardCaption]] = []
        self.plots_scroll = QScrollArea(self)
        self.plots_scroll.setWidgetResizable(True)
        self.plots_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.plots_scroll.setWidget(self._canvas_host)
        self._center_stack = QStackedWidget(self)
        self._center_stack.addWidget(card_page)
        self._center_stack.addWidget(self.plots_scroll)

        self._shutdown_done = False
        self._run_source: RunPlotSource | None = None
        self._pending_run_plot: PlotSettings | None = None
        self._canvases: list[Any] = []
        self._active_canvas: Any | None = None
        self._export_dialogs: list[Any] = []
        self._active_export_threads: set[Any] = set()
        self.last_export_dialog: Any | None = None
        self._standalone_settings = PlotSettings()
        self._pending_last_look: PlotSettings | None = None
        self._auto_restore_started = False
        self._restore_timer: QTimer | None = None
        self._first_painted_signal: Any | None = None
        self.series = PlotSeriesHub()
        self.series.on_change = self._on_series_data_changed
        self.templates = PlotTemplateStore(ctx.settings)
        self.template_dir: Path = Path(ctx.settings_path).parent / "plot-templates"
        self.last_issues: tuple[Issue, ...] = ()
        self.undo_stack = QUndoStack(self)
        self.settings_panel = PlotSettingsPanel(
            ctx, self.commit_settings, self._request_second_y, self
        )
        self.settings_panel.bind_callbacks(
            save_template=self._on_panel_save_template,
            apply_template=self._on_panel_apply_template,
            save_template_file=self.save_template_to_file_dialog,
            load_template_file=self.load_template_from_file_dialog,
        )
        self.settings_panel.setVisible(False)
        self.settings_toggle.toggled.connect(self._on_settings_toggled)
        self._timer = QTimer(self)
        self._timer.setInterval(REFRESH_INTERVAL_MS)
        self._timer.timeout.connect(self._tick)
        self._dirty = False
        # Qt can delete the parent without sending the area a close event.
        # Keep the destroyed receiver independent of the dying QWidget.
        self._subscriptions = ExitStack()
        self._subscriptions.callback(self._on_qt_destroyed)
        self._subscriptions.callback(ctx.translator.subscribe(_weak_retranslate_listener(self)))
        self.destroyed.connect(self._subscriptions.close)

        self._body = body = QHBoxLayout()
        body.addWidget(self._center_stack, 1)
        body.addWidget(self.settings_panel)
        layout = QVBoxLayout(self)
        layout.addLayout(bar)
        layout.addWidget(self._source_row)
        layout.addLayout(body, 1)
        self._main_layout = layout

        self.retranslate()
        self._refresh_template_list()
        self._load_initial_last_look()

    def show_workspace(self) -> None:
        if self._metrics:
            return
        self._canvas_host.expand()
        split = WorkspaceColumns(self, self._ctx, PLOT_SPLIT, (24, 20))
        split.setObjectName("plots_splitter")
        split.addWidget(self._center_stack)
        split.addWidget(self.settings_panel)
        self.settings_panel.setVisible(self.settings_toggle.isChecked())
        self._body.addWidget(split)
        self.add_plot.hide()
        self.export.hide()
        for button in (
            self.live_button,
            self.cursor_toggle,
            self.follow_button,
            self.settings_toggle,
        ):
            button.setProperty("role", "pill")
        self._metrics_host = QWidget(self)
        row = QHBoxLayout(self._metrics_host)
        row.setContentsMargins(0, 0, 0, 0)
        for _ in range(3):
            card = WorkspaceCard(self._metrics_host)
            card.expand()
            title = CardCaption(card, role="muted")
            value = CardCaption(card, role="eyebrow")
            font = value.font()
            font.setPointSizeF(font.pointSizeF() * 1.35)
            value.setFont(font)
            card.body.setSpacing(0)
            card.body.addWidget(title)
            card.body.addWidget(value)
            self._metrics.append((title, value))
            row.addWidget(card, 1)
        self._main_layout.addWidget(self._metrics_host)
        self._update_source_row()
        self._plot_palette()
        self._update_readouts()

    def _plot_palette(self) -> None:
        """Inherit the canvas and axes from the surrounding page, retaining custom ticks."""
        if not self._metrics:
            return
        colors = self._ctx.themes.theme.colors
        for canvas in self._canvases:
            canvas.widget.setBackground(colors["base"])
            for side in ("bottom", "left", "right"):
                axis = canvas.plot_item.getAxis(side)
                axis.setPen(colors["border"])
                axis.setTextPen(canvas.settings.fonts.ticks.color or colors["window_text"])
            title = canvas.plot_item.titleLabel
            title.setText(
                title.text, color=canvas.settings.fonts.title.color or colors["window_text"]
            )
            if canvas.legend is not None:
                ink = canvas.settings.fonts.legend.color or colors["window_text"]
                for _, text in canvas.legend.items:
                    text.setText(text.text, color=ink)

    def _update_readouts(self) -> None:
        """Read the first visible series from the active plotted dataset only."""
        if not self._metrics:
            return
        canvas = self._active_canvas
        if canvas is not None:
            for curve in canvas.settings.curves:
                if not curve.visible:
                    continue
                item = canvas.curves.get(curve.id)
                if item is None:
                    continue
                xs, ys = item.getOriginalDataset()
                if xs is None or ys is None or not len(xs) or not len(ys):
                    continue
                # Import only when a real graph is already showing samples.
                fmax = lazy.numpy().fmax

                x_axis = canvas.settings.x
                t = self._ctx.t
                entries = (
                    (curve.title or curve.id, ys[-1], curve.unit),
                    (t("workspace.maximum"), fmax.reduce(ys), curve.unit),
                    (x_axis.title or t("plots.axis_time"), xs[-1], x_axis.unit),
                )
                for (caption, label), (title, value, unit) in zip(
                    self._metrics, entries, strict=True
                ):
                    caption.set_caption(title)
                    label.set_caption(f"{value:.7g} {unit}".strip())
                self._metrics_host.show()
                return
        self._metrics_host.hide()

    @property
    def canvases(self) -> tuple[Any, ...]:
        return tuple(self._canvases)

    @property
    def plot_widgets(self) -> tuple[Any, ...]:
        return tuple(c.widget for c in self._canvases)

    @property
    def settings(self) -> PlotSettings:
        if self._active_canvas is not None:
            active: PlotSettings = self._active_canvas.settings
            return active
        return self._standalone_settings

    def _load_initial_last_look(self) -> None:
        """Restore last-used look settings data only (never creates pyqtgraph widgets)."""
        res = self.templates.load_last_look()
        if res.ok:
            self._standalone_settings = res.settings
            self._pending_last_look = res.settings
            return
        if res.found and res.issues:
            self.last_issues = res.issues
            self.settings_panel.show_issues(res.issues)
            return
        named = self.templates.load_last()
        if named.ok:
            self._standalone_settings = named.settings
            self._pending_last_look = named.settings

    def restore_last_look(self) -> bool:
        """Explicitly apply pending last-used look, creating a canvas if none exists."""
        if self._shutdown_done or self._pending_last_look is None:
            return False
        model = self._pending_last_look
        self._pending_last_look = None
        resolved, issues = self.templates.resolve(model)
        if issues:
            self.last_issues = issues
            self.settings_panel.show_issues(issues)
        return self.apply_template_settings(resolved)

    def _deferred_restore_last_look(self) -> None:
        if not self._shutdown_done and self._pending_last_look is not None and not self._canvases:
            self.restore_last_look()

    def _cancel_restore_connection(self) -> None:
        signal, self._first_painted_signal = self._first_painted_signal, None
        if signal is not None:
            try:
                signal.disconnect(self._on_window_first_painted)
            except (RuntimeError, TypeError):
                pass

    def _schedule_restore_timer(self) -> None:
        if self._shutdown_done or self._restore_timer is not None:
            return
        timer = QTimer(self)
        timer.setSingleShot(True)
        timer.timeout.connect(self._restore_canvas_after_paint)
        self._restore_timer = timer
        timer.start(0)

    def _on_window_first_painted(self) -> None:
        self._cancel_restore_connection()
        self._schedule_restore_timer()

    def _restore_canvas_after_paint(self) -> None:
        timer, self._restore_timer = self._restore_timer, None
        if timer is not None:
            timer.stop()
        if not shiboken6.isValid(self):
            return
        self._deferred_restore_last_look()

    def _cancel_deferred_restore(self) -> None:
        self._cancel_restore_connection()
        timer, self._restore_timer = self._restore_timer, None
        if timer is not None:
            timer.stop()
            timer.deleteLater()

    def showEvent(self, event: QShowEvent) -> None:  # noqa: N802 - Qt override
        super().showEvent(event)
        if not self._shutdown_done and self._pending_run_plot is not None:
            self._open_run_plot()
        if (
            self._auto_restore_started
            or self._pending_last_look is None
            or not self._pending_last_look.curves
            or any(exchange_curve(c) for c in self._pending_last_look.curves)
            or self._canvases
            or self._shutdown_done
        ):
            return
        self._auto_restore_started = True
        win = self.window()
        signal = getattr(win, "first_painted", None)
        if signal is not None and not getattr(win, "_painted", False):
            self._first_painted_signal = signal
            signal.connect(self._on_window_first_painted)
        else:
            self._schedule_restore_timer()

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if not self._shutdown_done and event.type() in (
            QEvent.Type.MouseButtonPress,
            QEvent.Type.FocusIn,
        ):
            for canvas in self._canvases:
                try:
                    hit = watched is canvas.widget or watched is canvas.widget.viewport()
                except RuntimeError:
                    hit = False
                if hit:
                    self.set_active_plot(canvas)
                    break
        return super().eventFilter(watched, event)

    def _update_source_row(self) -> None:
        t = self._ctx.t
        ready = self.field_combo.count() > 0
        self._source_row.setVisible(ready or bool(self._canvases and self._metrics))
        self._source_label.setVisible(ready)
        self.field_combo.setVisible(ready)
        self.remove_button.setVisible(bool(self._canvases))
        if ready:
            self._title.setText(t("plot_input.pick"))
            self._hint.setText(t("plot_input.guide"))
            self.action.setText(t("plot_input.draw"))
        elif self._metrics:
            self._title.setText(t("plot_input.no_data"))
            self._hint.setText(t("plot_input.first_reply"))
            self.action.setText(t("plot_input.terminal"))
        else:
            self._title.setText(t("plots.empty.title"))
            self._hint.setText(t("plots.empty.hint"))
            self.action.setText(t("plots.empty.action"))

    def open_live_plot(self) -> None:
        """A separate view keeps the normal plot controls, export and history independent."""
        if self._shutdown_done:
            return
        if self.live_dialog is None:
            from protobench_ui.presentation.plots.live_dialog import LivePlotDialog

            self.live_dialog = LivePlotDialog(self._ctx, self, REFRESH_INTERVAL_MS)
            self.live_dialog.finished.connect(self._live_closed)
            self._refresh_live_sources()
        self.live_dialog.showNormal()
        self.live_dialog.raise_()
        self.live_dialog.activateWindow()

    def close_live_plot(self) -> None:
        if self.live_dialog is not None:
            self.live_dialog.reject()

    def _live_closed(self) -> None:
        self.live_dialog = None

    def set_live_protocol(self, checked: Checked | None) -> None:
        self._checked_protocol = checked
        self._refresh_live_sources()

    def _refresh_live_sources(self) -> None:
        if self.live_dialog is not None:
            from protobench_ui.presentation.plots.live_sources import live_inputs

            self.live_dialog.set_sources(
                live_inputs(self._exchange, self._run_source, self._checked_protocol),
                self.field_combo.currentData(),
            )

    def _refresh_sources(self) -> None:
        current = self.field_combo.currentData()
        self.field_combo.clear()
        if self._run_source is not None:
            for series in self._run_source.series:
                label = self._ctx.t(
                    "plot_input.program", title=series.title or series.id, series=series.id
                )
                self.field_combo.addItem(label, series.id)
        for command, field in self._exchange.keys:
            self._add_field_choice(command, field)
        if current is not None:
            for i in range(self.field_combo.count()):
                if self.field_combo.itemData(i) == current:
                    self.field_combo.setCurrentIndex(i)
                    break
        self._update_source_row()

    def _add_field_choice(self, command: str, field: str) -> None:
        label = self._ctx.t("plot_input.exchange", command=command, field=field)
        self.field_combo.addItem(label, (command, field))

    def receive_fields(self, command: str, fields: Mapping[str, object], timestamp_ns: int) -> None:
        """Buffer decoded numeric replies in this tab without opening a plot or polling."""
        if self._shutdown_done:
            return
        new = self._exchange.receive(command, fields, timestamp_ns)
        if new:
            for key in new:
                self._add_field_choice(*key)
            self._update_source_row()
            self._refresh_live_sources()

    def reset_fields(self) -> None:
        """Drop reply data on a protocol switch. Keep unrelated program plots intact."""
        if self._shutdown_done:
            return
        self._exchange = ExchangeFields()
        self._checked_protocol = None
        for canvas in self.canvases:
            curves = canvas.settings.curves
            others = tuple(c for c in curves if not exchange_curve(c))
            if len(others) != len(curves):
                if others:
                    self._apply_snapshot(canvas, dc_replace(canvas.settings, curves=others))
                else:
                    self.remove_plot(canvas)
        self._refresh_sources()
        self._refresh_live_sources()

    def _remove_active_plot(self) -> None:
        if self._active_canvas is not None:
            self.remove_plot(self._active_canvas)

    def _on_empty_action(self) -> None:
        if not self.field_combo.count() and self._metrics:
            self.terminal_requested.emit()
            return
        canvas = self.add_default_plot()
        self.plots_scroll.ensureWidgetVisible(canvas.widget)
        canvas.widget.setFocus()

    def _time_axis(self) -> AxisSettings:
        return AxisSettings(
            title=self._ctx.t("plots.axis_time"), unit=self._ctx.t("plot_input.seconds")
        )

    def _selected_plot(self, index: int) -> PlotSettings:
        selected = self.field_combo.currentData()
        if isinstance(selected, (tuple, list)):
            command, field = cast(tuple[str, str], selected)
            curve = CurveSettings(
                id=f"{command}.{field}"[:128],
                field=field,
                title=field,
                source=EXCHANGE_PREFIX + command,
                role_title=command,
                color_slot=index % 8,
                marker="o",
            )
            return PlotSettings(
                title_text=self.field_combo.currentText(),
                x=self._time_axis(),
                left_y=AxisSettings(title=field),
                curves=(curve,),
            )
        return self._default_plot_settings(index)

    def add_default_plot(self) -> Any:
        """Toolbar action: add a plot item with a default live series (no lazy load before)."""
        index = len(self._canvases)
        return self.add_plot_widget(self._selected_plot(index))

    def add_plot_widget(self, settings: PlotSettings | None = None) -> Any:
        """Create a pyqtgraph plot canvas now (lazy load happens here, after first paint).

        Multiple canvases are stacked vertically and share the first plot's X axis (UX65).
        Each canvas gets its own ``PlotSeriesController`` (curve ids never collide).
        """
        from protobench_ui.presentation.plots.canvas import PlotCanvas

        self._pending_last_look = None
        raw_model = (
            settings if settings is not None else self._default_plot_settings(len(self._canvases))
        )
        model, ref_issues = self.templates.resolve(raw_model)
        if ref_issues:
            self.last_issues = ref_issues
            self.settings_panel.show_issues(ref_issues)
        controller = self.series.create_controller()
        controller.configure_from_settings(model)
        canvas = PlotCanvas(
            self._ctx,
            model,
            controller,
            parent=self._canvas_host,
            on_auto_scroll_change=self._sync_follow_button,
            fit_initial_time=bool(self._metrics),
        )
        self._canvases.append(canvas)
        self._update_source_row()
        self._active_canvas = canvas
        self.settings_panel.ensure_built()
        self.canvas_layout.addWidget(canvas.widget)
        canvas.widget.setVisible(True)
        canvas.widget.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        canvas.widget.installEventFilter(self)
        canvas.widget.viewport().installEventFilter(self)
        if len(self._canvases) > 1:
            canvas.vb.setXLink(self._canvases[0].vb)
        self._center_stack.setCurrentIndex(1)
        self.cursor_toggle.setEnabled(True)
        self.cursor_toggle.setToolTip(self._ctx.t("plots.cursor"))
        self.follow_button.setEnabled(True)
        self.settings_panel.sync_from_settings(canvas.settings)
        self._sync_chrome_from_settings()
        if not self._timer.isActive():
            self._timer.start()
        self._dirty = True
        self.flush()
        self._save_last_look_safe()
        return canvas

    def remove_plot(self, canvas: Any) -> bool:
        """Remove a plot canvas, detach its series controller and clean scene items."""
        if canvas not in self._canvases:
            return False
        self._canvases.remove(canvas)
        self._exchange.detach(canvas.series)
        self._update_source_row()
        if self._run_source is not None:
            self._run_source.detach(canvas.series, canvas.settings)
        self.series.remove_controller(canvas.series)
        canvas.close_plot()
        try:
            canvas.widget.removeEventFilter(self)
            canvas.widget.viewport().removeEventFilter(self)
            self.canvas_layout.removeWidget(canvas.widget)
            canvas.widget.setVisible(False)
            canvas.widget.deleteLater()
        except RuntimeError:
            pass
        try:
            canvas.setParent(None)
        except RuntimeError:
            pass
        if self._active_canvas is canvas:
            self._active_canvas = self._canvases[-1] if self._canvases else None
        if self._canvases:
            try:
                self._canvases[0].vb.setXLink(None)
                for other in self._canvases[1:]:
                    other.vb.setXLink(self._canvases[0].vb)
            except RuntimeError:
                pass
        if self._active_canvas is None:
            self.settings_panel.sync_from_settings(self._standalone_settings)
            self.cursor_toggle.setEnabled(False)
            self._center_stack.setCurrentIndex(0)
        else:
            self.settings_panel.sync_from_settings(self._active_canvas.settings)
        self._sync_chrome_from_settings()
        self._dirty = True
        self.flush()
        return True

    def remove_plot_widget(self, canvas: Any) -> bool:
        """Alias of ``remove_plot`` for widget-oriented callers."""
        return self.remove_plot(canvas)

    def _on_settings_toggled(self, visible: bool) -> None:
        if visible:
            self.settings_panel.ensure_built()
        self.settings_panel.setVisible(visible)

    def commit_settings(self, settings: PlotSettings, merge_key: str | None = None) -> None:
        """Apply settings to the active plot and push undo (spin merges coalesce)."""
        target = self._active_canvas
        before = self.settings
        if settings == before:
            return
        label = self._ctx.t("plots.undo_edit")
        command_id = -1
        if merge_key is not None:
            raw = f"{id(target)}|{merge_key}".encode("utf-8")
            command_id = (zlib.crc32(raw) & 0x7FFFFFFF) or 1

        def apply_snap(snap: PlotSettings, tgt: Any | None = target) -> None:
            self._apply_snapshot(tgt, snap)

        self.undo_stack.push(
            PlotSettingsCommand(label, before, settings, apply_snap, command_id=command_id)
        )

    def apply_settings_no_undo(self, settings: PlotSettings) -> None:
        """Apply settings to the active plot without recording an undo step (programmatic)."""
        self._apply_snapshot(self._active_canvas, settings)

    def set_plot_settings(self, settings: PlotSettings, canvas: Any | None = None) -> None:
        """Apply settings to a chosen (or the active) plot as one undoable edit."""
        target = canvas if canvas is not None else self._active_canvas
        if target is None:
            before = self._standalone_settings
            if before == settings:
                return
            command = PlotSettingsCommand(
                self._ctx.t("plots.undo_edit"),
                before,
                settings,
                lambda snap: self._apply_snapshot(None, snap),
            )
            self.undo_stack.push(command)
            return
        before = target.settings
        if before == settings:
            return

        def apply_snap(snap: PlotSettings, tgt: Any = target) -> None:
            self._apply_snapshot(tgt, snap)

        self.undo_stack.push(
            PlotSettingsCommand(self._ctx.t("plots.undo_edit"), before, settings, apply_snap)
        )

    def set_active_plot(self, canvas: Any) -> None:
        if canvas in self._canvases:
            self._active_canvas = canvas
            self.settings_panel.sync_from_settings(canvas.settings)
            self._sync_chrome_from_settings()

    def enable_secondary_y_axis(self, canvas: Any | None = None, *, confirm: bool = False) -> bool:
        """Explicit UX66 second-Y opt-in with warning unless ``confirm=True`` is passed."""
        target = canvas if canvas is not None else self._active_canvas
        if target is None:
            return False
        if target.settings.second_y_enabled:
            return True
        if not confirm and not self._confirm_second_y():
            self.settings_panel.sync_from_settings(target.settings)
            return False
        d = target.settings.to_dict()
        d["second_y_enabled"] = True
        d["second_y_confirmed"] = True
        self.set_plot_settings(PlotSettings.from_dict(d), target)
        self._active_canvas = target
        self.settings_panel.sync_from_settings(target.settings)
        return True

    def _request_second_y(self, enabled: bool, curve_id: str | None = None) -> None:
        target = self._active_canvas
        if target is None:
            return
        d = target.settings.to_dict()
        if not enabled:
            d["second_y_enabled"] = False
            self.set_plot_settings(PlotSettings.from_dict(d), target)
            return
        if not self._confirm_second_y():
            return
        d["second_y_enabled"] = True
        d["second_y_confirmed"] = True
        if curve_id is not None:
            for c in d["curves"]:
                if c["id"] == curve_id:
                    c["axis"] = "right"
        self.set_plot_settings(PlotSettings.from_dict(d), target)

    def _confirm_second_y(self) -> bool:
        t = self._ctx.t
        box = QMessageBox(
            QMessageBox.Icon.Warning,
            t("plots.secondary_y_warning_title"),
            t("plots.secondary_y_warning_text"),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            self,
        )
        box.setTextFormat(Qt.TextFormat.PlainText)
        yes_btn = cast("QAbstractButton | None", box.button(QMessageBox.StandardButton.Yes))
        no_btn = cast("QAbstractButton | None", box.button(QMessageBox.StandardButton.No))
        assert yes_btn is not None and no_btn is not None
        yes_btn.setText(t("plots.yes"))
        no_btn.setText(t("plots.no"))
        box.setDefaultButton(QMessageBox.StandardButton.No)
        box.setEscapeButton(QMessageBox.StandardButton.No)
        box.exec()
        accepted = box.clickedButton() is yes_btn
        box.deleteLater()
        return bool(accepted)

    def _on_series_data_changed(self) -> None:
        if self._shutdown_done:
            return
        self._dirty = True
        if self._canvases and not self._timer.isActive():
            self._timer.start()

    def ingest_series_samples(self, samples: Iterable[tuple[float, Mapping[str, object]]]) -> int:
        """Feed live ``(t, fields)`` samples into per-canvas series and schedule repaint."""
        if self._shutdown_done:
            return 0
        added = 0
        for t, fields in samples:
            added += self.series.ingest_fields(t, fields)
        return added

    def set_role_choices(
        self,
        roles: Iterable[tuple[str, str]],
        series_by_role: Mapping[str, Iterable[tuple[str, str]]],
        series_expressions: Mapping[str, str] | None = None,
    ) -> None:
        """Set role, per-role series and optional expression choices for panel chooser."""
        self.settings_panel.set_role_choices(roles, series_by_role, series_expressions)

    def bind_recording(self, document: ExperimentDocument, job: RunRecordingJob) -> None:
        """Share the in-memory series with existing and future plots in this tab."""
        if self._shutdown_done:
            return
        from protobench_ui.presentation.program_tab.live_series import RunPlotSource

        if self._run_source is not None:
            for canvas in self._canvases:
                self._run_source.detach(canvas.series, canvas.settings)
        self._run_source = RunPlotSource(document, job)
        self._refresh_sources()
        self._refresh_live_sources()
        roles, sources = role_series_from_document(document)
        self.set_role_choices(roles, sources, document_series_expressions(document))
        self.settings_panel.set_document_defaults(document_alignment_defaults(document))
        self._dirty = True
        self._pending_run_plot = self._declared_run_plot(document)
        if self._pending_run_plot is not None and self.isVisible():
            self._open_run_plot()

    def _declared_run_plot(self, document: ExperimentDocument) -> PlotSettings | None:
        """Select a simple run-time binding, leaving explicit X-Y layouts to the editor."""
        for binding in document.plots:
            if (
                binding.x.time != "run"
                or binding.x.series
                or len(binding.y) != 1
                or binding.y[0].axis != "left"
                or binding.template
                or binding.style
            ):
                continue
            model = plot_settings_from_document(document, binding)
            if not model.curves or model.derived_series:
                continue
            curve = model.curves[0]
            return dc_replace(
                model,
                title_text=model.title_text or curve.title,
                x=self._time_axis(),
                left_y=AxisSettings(title=curve.title[:128], unit=curve.unit),
                curves=(dc_replace(curve, marker="o"),),
            )
        return None

    def _open_run_plot(self) -> None:
        model, self._pending_run_plot = self._pending_run_plot, None
        if model is None:
            return
        signal = model.curves[0]
        for canvas in self._canvases:
            if canvas.settings.x_mode == "time" and any(
                curve.source == signal.source and curve.field == signal.field
                for curve in canvas.settings.curves
            ):
                self.set_active_plot(canvas)
                self.flush()
                self.plots_scroll.ensureWidgetVisible(canvas.widget)
                return
        canvas = self.add_plot_widget(model)
        self.plots_scroll.ensureWidgetVisible(canvas.widget)

    def set_role_series_from_document(self, doc: Any) -> None:
        """Populate role/series chooser and doc alignment defaults from document."""
        roles, series_map = role_series_from_document(doc)
        self.set_role_choices(roles, series_map, document_series_expressions(doc))
        defaults = document_alignment_defaults(doc)
        self.settings_panel.set_document_defaults(defaults)
        if self._active_canvas is None or not defaults:
            return
        d = self._active_canvas.settings.to_dict()
        changed = False
        if d.get("alignment_method") in (None, "auto") and "alignment_method" in defaults:
            d["alignment_method"] = defaults["alignment_method"]
            changed = True
        for key in ("max_gap_ms", "max_row_skew_ms"):
            if d.get(key) is None and key in defaults:
                d[key] = defaults[key]
                changed = True
        if changed:
            self.apply_settings_no_undo(PlotSettings.from_dict(d))

    def add_aligned_plot(
        self, settings: PlotSettings, data: Mapping[Hashable, Iterable[object]]
    ) -> Any:
        """Create a plot canvas (explicit action) and feed full source samples for alignment."""
        canvas = self.add_plot_widget(settings)
        canvas.set_series_data(data)
        return canvas

    def render_run_overlay(
        self,
        y_series: str,
        runs: Mapping[str, Mapping[str, Iterable[object]]],
        *,
        x_series: str = "",
        method: str = "auto",
        same_record_step: bool = False,
        title: str = "",
    ) -> Any:
        """Overlay one series across distinct run ids without mixing buffers (D17).

        Each curve gets ``source = run_id`` (W29 ``SeriesKey`` 2-tuple first element) and a
        localized legend label carrying the run id. For an X-Y overlay (``x_series`` set)
        each run's X series is aligned to that same run's Y base series only.
        """
        curves: list[CurveSettings] = []
        flat: dict[Hashable, Iterable[object]] = {}
        for idx, (run_id, fields) in enumerate(runs.items()):
            label = self._ctx.t("plots.overlay_label", title=y_series, run=run_id)
            curves.append(
                CurveSettings(
                    id=f"overlay_{idx}",
                    title=y_series,
                    legend_text=label,
                    field=y_series,
                    source=run_id,
                    color_slot=idx % 8,
                    marker="o",
                    end_label=False,
                )
            )
            for fname, samples in fields.items():
                flat[(run_id, fname)] = samples
        model = PlotSettings(
            title_text=title or self._ctx.t("plots.default_title"),
            x_mode="series" if x_series else "time",
            x_series=x_series,
            alignment_method=method,
            same_record_step=same_record_step,
            auto_scroll=False,
            auto_scroll_window_s=30.0,
            curves=tuple(curves),
        )
        return self.add_aligned_plot(model, flat)

    def ingest_values(self, series_id: str, values: Iterable[tuple[float, float]]) -> int:
        """Feed precomputed ``(t, value)`` points into matching series."""
        if self._shutdown_done:
            return 0
        return self.series.ingest_values(series_id, values)

    def pull_from_store(
        self, store: Any, key: tuple[str, str], series_id: str, **kwargs: Any
    ) -> PullResult:
        if self._shutdown_done:
            return PullResult(0, 0, False)
        result = self.series.pull_from_store(store, key, series_id, **kwargs)
        if result.appended:
            self._on_series_data_changed()
        return result

    def _tick(self) -> None:
        if self.isVisible() or not self._metrics:
            self.flush()
            return
        # Retain samples from both sources while other tools are on screen.
        for canvas in self._canvases:
            if self._pull_samples(canvas):
                self._dirty = True

    def _pull_samples(self, canvas: Any) -> bool:
        source = self._run_source
        received = self._exchange.pull(canvas.series, canvas.settings)
        recorded = source is not None and source.pull(canvas.series, canvas.settings)
        return received or recorded

    def flush(self) -> None:
        """Repaint dirty canvases from retained series buffers (coalesced timer slot)."""
        if self._shutdown_done:
            return
        dirty, self._dirty = self._dirty, False
        for canvas in list(self._canvases):
            if self._pull_samples(canvas) or dirty:
                canvas.refresh_data()
                if canvas is self._active_canvas:
                    self._update_readouts()

    def pause_auto_scroll(self) -> None:
        for canvas in self._canvases:
            canvas.pause_auto_scroll()
        self._sync_follow_button()

    def resume_auto_scroll(self) -> None:
        for canvas in self._canvases:
            canvas.resume_auto_scroll()
        self._sync_follow_button()

    def set_cursor_readout(self, enabled: bool) -> None:
        """Enable or disable cursor read-out on all live plot canvases (undoable)."""
        for canvas in self._canvases:
            d = canvas.settings.to_dict()
            d["cursor_readout"] = bool(enabled)
            self.set_plot_settings(PlotSettings.from_dict(d), canvas)
        self._sync_chrome_from_settings()

    def save_template_as(self, name: str) -> SaveResult:
        """Save active plot settings to both settings facade and a JSON template file."""
        model = dc_replace(self.settings, name=name)
        path = template_file_path(self.template_dir, name)
        result = self.templates.save_both(model, name, path, overwrite=True)
        self.last_issues = result.issues
        self.settings_panel.show_issues(result.issues)
        if result.ok:
            self.settings_panel.template_name_edit.setText(name)
            self._save_last_look_safe()
        self._refresh_template_list()
        return result

    def save_template_to_file_dialog(self) -> bool:
        """Open Save As dialog (translated filter) and write current look to chosen JSON."""
        t = self._ctx.t
        raw_name = self.settings_panel.template_name_edit.text() or "template"
        default_path = self.template_dir / f"{raw_name}.json"
        chosen, _filter = QFileDialog.getSaveFileName(
            self,
            t("plots.template_save_file_title"),
            str(default_path),
            t("plots.template_file_filter"),
        )
        if not chosen:
            return False
        target = Path(chosen)
        if target.suffix.lower() != ".json":
            target = Path(f"{chosen}.json")
        return self.save_template_to_file(target)

    def save_template_to_file(self, path: Path | str) -> bool:
        """Write current settings as canonical JSON template file with typed issues."""
        result = save_template_file(path, self.settings)
        self.last_issues = result.issues
        self.settings_panel.show_issues(result.issues)
        return result.ok

    def load_template_from_file_dialog(self) -> bool:
        """Open Open dialog (translated filter) and load chosen JSON template file."""
        t = self._ctx.t
        chosen, _filter = QFileDialog.getOpenFileName(
            self,
            t("plots.template_load_file_title"),
            str(self.template_dir),
            t("plots.template_file_filter"),
        )
        if not chosen:
            return False
        return self.load_template_file(chosen)

    def load_template(self, name: str) -> bool:
        """Restore a named template from settings onto a plot (creating one if needed)."""
        result = self.templates.load(name)
        self.last_issues = result.issues
        self.settings_panel.show_issues(result.issues)
        if not result.ok:
            return False
        self.templates.mark_last_used(name)
        return self.apply_template_settings(result.settings)

    def load_template_file(self, path: Path | str) -> bool:
        result = load_template_file(path)
        self.last_issues = result.issues
        self.settings_panel.show_issues(result.issues)
        if not result.ok:
            return False
        return self.apply_template_settings(result.settings)

    def apply_template_settings(self, model: PlotSettings) -> bool:
        self._pending_last_look = None
        resolved, ref_issues = self.templates.resolve(model)
        if ref_issues:
            self.last_issues = ref_issues
            self.settings_panel.show_issues(ref_issues)
            return False
        model = resolved
        if self._active_canvas is None:
            self.add_plot_widget(model)
        else:
            self.set_plot_settings(model)
        self.settings_panel.template_name_edit.setText(model.name)
        self._refresh_template_list()
        self._save_last_look_safe()
        return True

    def _on_panel_save_template(self) -> None:
        self.save_template_as(self.settings_panel.template_name_edit.text())

    def _on_panel_apply_template(self) -> None:
        panel = self.settings_panel
        name = panel.template_combo.currentText() or panel.template_name_edit.text()
        if not name:
            return
        self.load_template(name)

    def shutdown(self) -> None:
        """Stop timers and undo stack and disconnect live proxies before destruction."""
        if self._shutdown_done:
            return
        self._shutdown_done = True
        self.close_live_plot()
        self._run_source = None
        self._exchange = ExchangeFields()
        self._shutdown_export_dialogs()
        self._join_export_workers_bounded(3.5)
        self._cancel_deferred_restore()
        self._timer.stop()
        self._subscriptions.close()
        # An unopened tab must not overwrite the shared preference with its defaults.
        if self._canvases:
            self._save_last_look_safe()
        self.undo_stack.clear()
        for canvas in self._canvases:
            canvas.close_plot()
        self.series.clear()

    def _shutdown_export_dialogs(self) -> None:
        from protobench_ui.presentation.plots.export_dialog import ExportDialog

        dialogs: list[Any] = list(self._export_dialogs)
        for child in self.findChildren(ExportDialog):
            if all(child is not d for d in dialogs):
                dialogs.append(child)
        for dlg in dialogs:
            try:
                if shiboken6.isValid(dlg):
                    dlg.cleanup()
                    dlg.close()
            except Exception:
                pass
        self._export_dialogs.clear()

    def _join_export_workers_bounded(self, budget_s: float) -> None:
        workers = list(self._active_export_threads)
        for w in workers:
            if shiboken6.isValid(w) and w.isRunning():
                w.cancel()
        deadline = time.monotonic() + budget_s
        for w in workers:
            if shiboken6.isValid(w) and w.isRunning():
                remaining_ms = int((deadline - time.monotonic()) * 1000)
                if remaining_ms <= 0:
                    break
                w.wait(remaining_ms)

    def _on_qt_destroyed(self) -> None:
        """Release external callbacks when Qt deletes the parent without a close event."""
        if self._shutdown_done:
            return
        self._shutdown_done = True
        for dialog in tuple(self._export_dialogs):
            if shiboken6.isValid(dialog):
                dialog.cleanup()
        self._join_export_workers_bounded(3.5)
        for canvas in self._canvases:
            canvas.detach_observers()

    def closeEvent(self, event: QCloseEvent) -> None:
        self.shutdown()
        super().closeEvent(event)

    def retranslate(self) -> None:
        """Every chrome string in the current language; user titles/names are kept."""
        if self._shutdown_done or not shiboken6.isValid(self):
            return
        t = self._ctx.t
        icons = self._ctx.icons
        self._plot_palette()
        self._update_readouts()
        self.live_button.setText(t("live_plot.open"))
        self.live_button.setIcon(icons.icon("run"))
        self.live_button.setToolTip(t("live_plot.title"))
        if self.live_dialog is not None:
            self.live_dialog.retranslate()
        self.add_plot.setText(t("plots.add"))
        self.add_plot.setIcon(icons.icon("add-series"))
        self.add_plot.setToolTip(t("plots.add_tip"))
        self.export.setText(t("plots.export"))
        self.export.setIcon(icons.icon("export-data"))
        self.export.setToolTip(t("plots.export_tip"))
        self.cursor_toggle.setText(t("plots.cursor"))
        self.cursor_toggle.setIcon(icons.icon("cursor"))
        self.cursor_toggle.setToolTip(
            t("plots.no_plots_reason") if not self._canvases else t("plots.cursor")
        )
        self.follow_button.setText(t("plots.follow"))
        self.follow_button.setToolTip(t("plots.follow_tip"))
        self.settings_toggle.setText(t("plots.settings"))
        self.settings_toggle.setToolTip(t("plots.settings_tip"))
        self._source_label.setText(t("plot_input.source"))
        self.field_combo.setAccessibleName(t("plot_input.source"))
        self.remove_button.setText(t("plot_input.remove"))
        self.remove_button.setToolTip(t("plot_input.remove_tip"))
        self._refresh_sources()
        self.settings_panel.setAccessibleName(t("plots.settings"))
        self.settings_panel.setToolTip(t("plots.settings_hint"))
        self.settings_panel.retranslate()

    def _not_implemented(self) -> None:
        if self._on_not_implemented is not None:
            self._on_not_implemented()

    def _default_plot_settings(self, index: int) -> PlotSettings:
        from protobench_ui.domain.plot_settings import parse_plot_settings

        tree = self._standalone_settings.to_dict()
        tree["name"] = ""
        tree["template_ref"] = ""
        tree["title_text"] = tree["title_text"] or self._ctx.t("plots.default_title")
        tree["x"]["title"] = tree["x"]["title"] or self._ctx.t("plots.axis_time")
        tree["left_y"]["title"] = tree["left_y"]["title"] or self._ctx.t("plots.axis_value")
        marker = ("o", "s", "d", "t", "x")[index % 5]
        tree["curves"] = [
            {
                "id": f"series_{index + 1}",
                "title": self._ctx.t("plots.default_series"),
                "role_title": "",
                "legend_text": "",
                "source_kind": "field",
                "field": "I",
                "expression": "",
                "scale": 1.0,
                "offset": 0.0,
                "axis": "left",
                "unit": "",
                "color": "",
                "color_slot": index % 8,
                "width": 1.6,
                "style": "solid",
                "marker": marker,
                "marker_size": 6.0,
                "visible": True,
                "smoothing": False,
                "end_label": True,
            }
        ]
        if self._run_source is not None and self._run_source.series:
            choices = self._run_source.series
            selected = self.field_combo.currentData()
            series = next(
                (item for item in choices if item.id == selected), choices[index % len(choices)]
            )
            role = series.source.role if series.source is not None else ""
            tree.update(role=role, x_mode="time", x_series="", x_source="")
            tree["x"]["unit"] = self._ctx.t("plot_input.seconds")
            tree["title_text"] = series.title or series.id
            tree["left_y"]["title"] = series.title or series.id
            tree["left_y"]["unit"] = series.unit
            tree["curves"][0].update(
                id=series.id,
                field=series.id,
                title=series.title or series.id,
                unit=series.unit,
                source=role,
                role_title=role,
            )
        res = parse_plot_settings(tree)
        return res.settings if res.ok else PlotSettings()

    def _save_last_look_safe(self) -> None:
        try:
            self.templates.save_last_look(self.settings)
        except Exception:
            pass

    def _apply_snapshot(self, target: Any | None, snap: PlotSettings) -> None:
        if target is None or target not in self._canvases:
            self._standalone_settings = snap
            if self._active_canvas is None:
                self.settings_panel.sync_from_settings(snap)
            self._save_last_look_safe()
            return
        target.apply_settings(snap)
        self._sync_series_from_canvases()
        self._dirty = True
        if target is self._active_canvas:
            self.settings_panel.sync_from_settings(snap)
            self._sync_chrome_from_settings()
        self.flush()
        self._save_last_look_safe()

    def _sync_model_series(self, model: PlotSettings) -> None:
        if self._active_canvas is not None:
            self._active_canvas.series.configure_from_settings(model)

    def _sync_series_from_canvases(self) -> None:
        for canvas in self._canvases:
            canvas.series.configure_from_settings(canvas.settings)

    def _on_cursor_toolbar_toggled(self, checked: bool) -> None:
        if self._active_canvas is None:
            return
        for canvas in self._canvases:
            d = canvas.settings.to_dict()
            d["cursor_readout"] = bool(checked)
            self.set_plot_settings(PlotSettings.from_dict(d), canvas)
        self._sync_chrome_from_settings()

    def _sync_chrome_from_settings(self) -> None:
        self._plot_palette()
        self._update_readouts()
        model = self.settings
        self.cursor_toggle.blockSignals(True)
        self.cursor_toggle.setChecked(model.cursor_readout)
        self.cursor_toggle.blockSignals(False)
        self._sync_follow_button()

    def _sync_follow_button(self) -> None:
        if self._active_canvas is None:
            self.follow_button.setEnabled(False)
            return
        c = self._active_canvas
        self.follow_button.setEnabled(c.auto_scroll_paused or not c.settings.auto_scroll)

    def _refresh_template_list(self) -> None:
        self.settings_panel.refresh_templates(self.templates.names())

    @staticmethod
    def _read_export_series_points(ctrl: Any, sid: str) -> tuple[tuple[float, float], ...]:
        # ctrl.points returns a tuple built in one C call; retry custom iterables on race.
        for attempt in range(8):
            try:
                out = tuple(ctrl.points(sid))
            except (RuntimeError, ValueError):
                if attempt == 7:
                    raise
                continue
            if len(out) >= 50_000:
                # Yield GIL after long C-level allocation so the GUI loop is not starved.
                time.sleep(0.005)
            return out
        return ()

    @staticmethod
    def build_plot_export_source(
        curve_meta: Iterable[tuple[str, str, str]],
        extra_ids: Iterable[str],
        points: Mapping[str, Iterable[tuple[float, float]]],
        *,
        title: str,
        dropped_samples: int = 0,
    ) -> PlotSeriesSource:
        """Pure packing of curve metadata and per-series points into a plot export source."""
        from protobench_ui.application.export_layouts import build_plot_export_source

        return build_plot_export_source(
            curve_meta,
            extra_ids,
            points,
            title=title,
            dropped_samples=dropped_samples,
        )

    def collect_plot_export_data(self, canvas: Any | None = None) -> PlotSeriesSource:
        """Snapshot full stored controller buffers once for export (never screen-decimated)."""
        target = canvas or self._active_canvas or (self._canvases[0] if self._canvases else None)
        model = target.settings if target is not None else self.settings
        ctrl = target.series if target is not None else self.series
        curve_meta: list[tuple[str, str, str]] = []
        points: dict[str, tuple[tuple[float, float], ...]] = {}
        for curve in model.curves:
            sid = curve.id
            curve_meta.append(
                (sid, curve.unit or model.left_y.unit, curve.role_title or curve.field)
            )
            points[sid] = self._read_export_series_points(ctrl, sid)
        extra_ids: list[str] = []
        for sid in ctrl.series_ids():
            if sid not in points:
                extra_ids.append(sid)
                points[sid] = self._read_export_series_points(ctrl, sid)
        return self.build_plot_export_source(
            curve_meta,
            extra_ids,
            points,
            title=model.title_text,
            dropped_samples=int(getattr(ctrl, "dropped_samples", 0) or 0),
        )

    def export_dialog(
        self,
        *,
        preset: str = "plot",
        run_dir: Path | str | None = None,
        data_root: Path | str | None = None,
        modal: bool = False,
        initial_segment: str | None = None,
        plot_source: Any = None,
    ) -> Any:
        """Create and show (or exec when ``modal=True``) the modal export dialog."""
        from protobench_ui.presentation.plots.export_dialog import ExportDialog

        canvas = self._active_canvas or (self._canvases[0] if self._canvases else None)
        plot_item = canvas.plot_item if canvas is not None else None
        dlg = ExportDialog(
            self._ctx,
            plot_area=self,
            plot_item=plot_item,
            plot_source=plot_source,
            source_preset=preset,
            run_dir=run_dir,
            data_root=data_root,
            initial_segment=initial_segment,
            parent=self,
        )
        self._export_dialogs.append(dlg)
        self.last_export_dialog = dlg
        dlg_ref = weakref.ref(dlg)

        def _drop_dialog(*_args: object) -> None:
            obj = dlg_ref()
            if obj is not None:
                self._export_dialogs[:] = [d for d in self._export_dialogs if d is not obj]
            else:
                self._export_dialogs[:] = [d for d in self._export_dialogs if shiboken6.isValid(d)]

        dlg.finished.connect(_drop_dialog)
        dlg.destroyed.connect(_drop_dialog)
        if modal:
            dlg.exec()
        else:
            dlg.show()
        return dlg

    def open_export_dialog(self) -> Any:
        """Toolbar export button slot: open modal-mode export dialog non-blockingly."""
        return self.export_dialog(preset="plot", modal=False)

    def export_image(
        self,
        target: Path | str,
        *,
        image_format: str = "png",
        background: str = "print",
        canvas: Any | None = None,
    ) -> Any:
        """Export one plot image (PNG/SVG/PDF) synchronously on the GUI thread."""
        from protobench_ui.presentation.plots.export_render import render_plot_image

        chosen = canvas or self._active_canvas or (self._canvases[0] if self._canvases else None)
        if chosen is None:
            raise ValueError("no plot canvas to export")
        return render_plot_image(
            chosen.plot_item,
            target,
            image_format=image_format,
            background=background,
        )

    def export_data(
        self,
        target: Path | str,
        *,
        format: str = "csv",
        options: Any = None,
        run_dir: Path | str | None = None,
        data_root: Path | None = None,
        progress: Any = None,
        cancel_check: Any = None,
    ) -> Any:
        """Synchronous data export helper (caller/worker thread I/O)."""
        from protobench_ui.application.export_xlsx import export_plot_data, export_run_data

        if run_dir is not None:
            return export_run_data(
                target,
                run_dir,
                format=format,
                options=options,
                data_root=data_root,
                progress=progress,
                cancel_check=cancel_check,
            )
        if data_root is not None and Path(target).parent.resolve() == Path(data_root).resolve():
            raise ValueError("refuse data_root root destination")
        source = self.collect_plot_export_data()
        return export_plot_data(
            target,
            source,
            format=format,
            options=options,
            progress=progress,
            cancel_check=cancel_check,
        )


def _weak_retranslate_listener(area: PlotsArea) -> Callable[[str], None]:
    """Translator listener that never keeps a deleted PlotsArea alive."""
    ref = weakref.ref(area)

    def _call(_lang: str) -> None:
        target = ref()
        if target is not None and shiboken6.isValid(target):
            target.retranslate()

    return _call
