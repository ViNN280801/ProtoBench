"""Plots area: lazy pyqtgraph stacked plots, live series, settings panel and templates.

``PlotsArea.__init__`` and ``retranslate`` load NO pyqtgraph and NO numpy: pyqtgraph widgets
are created only by ``add_plot_widget`` (or the ``plots_add`` button / ``add_default_plot``
action) after first paint. Persistence goes exclusively through ``ctx.settings``.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from dataclasses import replace as dc_replace
from pathlib import Path
import weakref
from typing import Any

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QCloseEvent, QUndoStack
import shiboken6
from PySide6.QtWidgets import (
    QFrame,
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

from protobench.application.plot_series import PullResult, PlotSeriesController
from protobench.application.plot_templates import (
    PlotTemplateStore,
    SaveResult,
    template_file_path,
)
from protobench.domain.plot_settings import CurveSettings, PlotSettings
from protobench.domain.validation import Issue
from protobench.presentation.context import UiContext
from protobench.presentation.plots.panel import PlotSettingsPanel
from protobench.presentation.plots.undo import PlotSettingsCommand

REFRESH_INTERVAL_MS = 50


class PlotsArea(QWidget):
    """Stacked plots with a shared X axis and a right-side undoable settings panel."""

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

        self.add_plot = QToolButton(self)
        self.add_plot.setObjectName("plots_add")
        self.export = QToolButton(self)
        self.export.setObjectName("plots_export")
        self.export.setEnabled(False)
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
            self.export,
            self.cursor_toggle,
            self.follow_button,
            self.settings_toggle,
        ):
            button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
            button.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.add_plot.clicked.connect(self.add_default_plot)
        self.cursor_toggle.toggled.connect(self._on_cursor_toolbar_toggled)
        self.follow_button.clicked.connect(self.resume_auto_scroll)
        bar = QHBoxLayout()
        bar.addWidget(self.add_plot)
        bar.addWidget(self.export)
        bar.addWidget(self.cursor_toggle)
        bar.addWidget(self.follow_button)
        bar.addStretch(1)
        bar.addWidget(self.settings_toggle)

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
        self.action.clicked.connect(self._not_implemented)
        inner = QVBoxLayout(self.card)
        inner.addWidget(self._title)
        inner.addWidget(self._hint)
        inner.addWidget(self.action, 0, Qt.AlignmentFlag.AlignLeft)
        card_page = QWidget(self)
        card_outer = QVBoxLayout(card_page)
        card_outer.addStretch(1)
        card_outer.addWidget(self.card, 0, Qt.AlignmentFlag.AlignHCenter)
        card_outer.addStretch(2)

        self._canvas_host = QWidget(self)
        self.canvas_layout = QVBoxLayout(self._canvas_host)
        self.plots_scroll = QScrollArea(self)
        self.plots_scroll.setWidgetResizable(True)
        self.plots_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.plots_scroll.setWidget(self._canvas_host)
        self._center_stack = QStackedWidget(self)
        self._center_stack.addWidget(card_page)
        self._center_stack.addWidget(self.plots_scroll)

        self.series = PlotSeriesController()
        self.templates = PlotTemplateStore(ctx.settings)
        self.template_dir: Path = Path(ctx.settings_path).parent / "plot-templates"
        self.last_issues: tuple[Issue, ...] = ()
        self.undo_stack = QUndoStack(self)
        self.settings_panel = PlotSettingsPanel(
            ctx, self.commit_settings, self._request_second_y, self
        )
        self.settings_panel.setVisible(False)
        self.settings_toggle.toggled.connect(self._on_settings_toggled)

        self._canvases: list[Any] = []
        self._active_canvas: Any | None = None
        self._standalone_settings = PlotSettings()
        self._timer = QTimer(self)
        self._timer.setInterval(REFRESH_INTERVAL_MS)
        self._timer.timeout.connect(self.flush)
        self._dirty = False
        self._shutdown_done = False
        self._unsub: Callable[[], None] | None = ctx.translator.subscribe(
            _weak_retranslate_listener(self)
        )
        self.destroyed.connect(self._on_qt_destroyed)

        body = QHBoxLayout()
        body.addWidget(self._center_stack, 1)
        body.addWidget(self.settings_panel)
        layout = QVBoxLayout(self)
        layout.addLayout(bar)
        layout.addLayout(body, 1)

        self.retranslate()
        self._refresh_template_list()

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

    def add_default_plot(self) -> Any:
        """Toolbar action: add a plot item with a default live series (no lazy load before)."""
        index = len(self._canvases)
        return self.add_plot_widget(self._default_plot_settings(index))

    def add_plot_widget(self, settings: PlotSettings | None = None) -> Any:
        """Create a pyqtgraph plot canvas now (lazy load happens here, after first paint).

        Multiple canvases are stacked vertically and share the first plot's X axis (UX65).
        """
        from protobench.presentation.plots.canvas import PlotCanvas

        model = (
            settings if settings is not None else self._default_plot_settings(len(self._canvases))
        )
        canvas = PlotCanvas(
            self._ctx,
            model,
            self.series,
            parent=self._canvas_host,
            on_auto_scroll_change=self._sync_follow_button,
        )
        self._canvases.append(canvas)
        self._active_canvas = canvas
        self.settings_panel.ensure_built()
        self.canvas_layout.addWidget(canvas.widget)
        canvas.widget.setVisible(True)
        if len(self._canvases) > 1:
            canvas.vb.setXLink(self._canvases[0].vb)
        self._sync_series_from_canvases()
        self._center_stack.setCurrentIndex(1)
        self.cursor_toggle.setEnabled(True)
        self.cursor_toggle.setToolTip(self._ctx.t("plots.cursor"))
        self.follow_button.setEnabled(True)
        self.settings_panel.sync_from_settings(canvas.settings)
        self._sync_chrome_from_settings()
        if not self._timer.isActive():
            self._timer.start()
        self._dirty = True
        return canvas

    def _on_settings_toggled(self, visible: bool) -> None:
        if visible:
            self.settings_panel.ensure_built()
        self.settings_panel.setVisible(visible)

    def commit_settings(self, settings: PlotSettings) -> None:
        """Apply settings to the active plot and push exactly one undo command (UX67)."""
        target = self._active_canvas
        before = self.settings
        label = self._ctx.t("plots.undo_edit")

        def apply_snap(snap: PlotSettings, tgt: Any | None = target) -> None:
            self._apply_snapshot(tgt, snap)

        self.undo_stack.push(PlotSettingsCommand(label, before, settings, apply_snap))

    def apply_settings_no_undo(self, settings: PlotSettings) -> None:
        """Apply settings to the active plot without recording an undo step (programmatic)."""
        self._apply_snapshot(self._active_canvas, settings)

    def set_plot_settings(self, settings: PlotSettings, canvas: Any | None = None) -> None:
        """Apply settings to a chosen (or the active) plot as one undoable edit."""
        target = canvas if canvas is not None else self._active_canvas
        if target is None:
            self._standalone_settings = settings
            self.settings_panel.sync_from_settings(settings)
            return
        before = target.settings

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
        answer = QMessageBox.warning(
            self,
            self._ctx.t("plots.secondary_y_warning_title"),
            self._ctx.t("plots.secondary_y_warning_text"),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        return answer == QMessageBox.StandardButton.Yes

    def ingest_series_samples(self, samples: Iterable[tuple[float, Mapping[str, object]]]) -> int:
        """Feed live ``(t, fields)`` samples into series controllers and schedule repaint."""
        added = 0
        for t, fields in samples:
            added += self.series.ingest_fields(t, fields)
        if added:
            self._dirty = True
            if self._canvases and not self._timer.isActive():
                self._timer.start()
        return added

    def ingest_values(self, series_id: str, values: Iterable[tuple[float, float]]) -> int:
        """Feed precomputed ``(t, value)`` points into one series."""
        added = self.series.ingest_values(series_id, values)
        if added:
            self._dirty = True
            if self._canvases and not self._timer.isActive():
                self._timer.start()
        return added

    def pull_from_store(
        self, store: Any, key: tuple[str, str], series_id: str, **kwargs: Any
    ) -> PullResult:
        result = self.series.pull_from_store(store, key, series_id, **kwargs)
        if result.appended:
            self._dirty = True
            if self._canvases and not self._timer.isActive():
                self._timer.start()
        return result

    def flush(self) -> None:
        """Repaint dirty canvases from retained series buffers (coalesced timer slot)."""
        if self._shutdown_done:
            return
        self._dirty = False
        for canvas in self._canvases:
            canvas.refresh_data()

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
        self.settings_panel.template_name_edit.setText(name)
        self._refresh_template_list()
        return result

    def load_template(self, name: str) -> bool:
        """Restore a named template from settings onto a plot (creating one if needed)."""
        result = self.templates.load(name)
        self.last_issues = result.issues
        if not result.ok:
            return False
        return self.apply_template_settings(result.settings)

    def load_template_file(self, path: Path | str) -> bool:
        from protobench.application.plot_templates import load_template_file

        result = load_template_file(path)
        self.last_issues = result.issues
        if not result.ok:
            return False
        return self.apply_template_settings(result.settings)

    def apply_template_settings(self, model: PlotSettings) -> bool:
        self._sync_model_series(model)
        if self._active_canvas is None:
            self.add_plot_widget(model)
        else:
            self.set_plot_settings(model)
        self.settings_panel.template_name_edit.setText(model.name)
        self._refresh_template_list()
        return True

    def shutdown(self) -> None:
        """Stop timers and undo stack and disconnect live proxies before destruction."""
        if self._shutdown_done:
            return
        self._shutdown_done = True
        self._timer.stop()
        unsub = self._unsub
        self._unsub = None
        if callable(unsub):
            unsub()
        self.undo_stack.clear()
        for canvas in self._canvases:
            canvas.close_plot()
        try:
            self.templates.save_last_look(self.settings)
        except Exception:
            pass

    def _on_qt_destroyed(self) -> None:
        """C++ object is being destroyed (incl. SessionTab close): pure-Python cleanup only."""
        self._shutdown_done = True
        unsub, self._unsub = self._unsub, None
        if callable(unsub):
            try:
                unsub()
            except Exception:
                pass
        try:
            self._timer.stop()
        except Exception:
            pass
        for canvas in self._canvases:
            try:
                canvas.mouse_proxy.disconnect()
            except Exception:
                pass

    def closeEvent(self, event: QCloseEvent) -> None:
        self.shutdown()
        super().closeEvent(event)

    def retranslate(self) -> None:
        """Every chrome string in the current language; user titles/names are kept."""
        if self._shutdown_done or not shiboken6.isValid(self):
            return
        t = self._ctx.t
        icons = self._ctx.icons
        self.add_plot.setText(t("plots.add"))
        self.add_plot.setIcon(icons.icon("add-series"))
        self.add_plot.setToolTip(t("plots.add_tip"))
        self.export.setText(t("plots.export"))
        self.export.setIcon(icons.icon("export-data"))
        self.export.setToolTip(t("plots.export_disabled_tip"))
        self.cursor_toggle.setText(t("plots.cursor"))
        self.cursor_toggle.setIcon(icons.icon("cursor"))
        self.cursor_toggle.setToolTip(
            t("plots.no_plots_reason") if not self._canvases else t("plots.cursor")
        )
        self.follow_button.setText(t("plots.follow"))
        self.follow_button.setToolTip(t("plots.follow_tip"))
        self.settings_toggle.setText(t("plots.settings"))
        self.settings_toggle.setToolTip(t("plots.settings_tip"))
        self._title.setText(t("plots.empty.title"))
        self._hint.setText(t("plots.empty.hint"))
        self.action.setText(t("plots.empty.action"))
        self.settings_panel.setAccessibleName(t("plots.settings"))
        self.settings_panel.setToolTip(t("plots.settings_hint"))
        self.settings_panel.retranslate()

    def _not_implemented(self) -> None:
        if self._on_not_implemented is not None:
            self._on_not_implemented()

    def _default_plot_settings(self, index: int) -> PlotSettings:
        from protobench.domain.plot_settings import parse_plot_settings

        tree = self._standalone_settings.to_dict()
        tree["name"] = ""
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
        res = parse_plot_settings(tree)
        return res.settings if res.ok else PlotSettings()

    def _apply_snapshot(self, target: Any | None, snap: PlotSettings) -> None:
        if target is None or target not in self._canvases:
            self._standalone_settings = snap
            if self._active_canvas is None:
                self.settings_panel.sync_from_settings(snap)
            return
        target.apply_settings(snap)
        self._sync_series_from_canvases()
        self._dirty = True
        if target is self._active_canvas:
            self.settings_panel.sync_from_settings(snap)
            self._sync_chrome_from_settings()
        self.flush()

    def _sync_model_series(self, model: PlotSettings) -> None:
        for curve in model.curves:
            self.series.add_series(curve)

    def _sync_series_from_canvases(self) -> None:
        combined: dict[str, CurveSettings] = {}
        for canvas in self._canvases:
            for c in canvas.settings.curves:
                combined[c.id] = c
        if combined:
            first = self._canvases[0].settings
            model = dc_replace(first, curves=tuple(combined.values()))
            self.series.configure_from_settings(model)

    def _on_cursor_toolbar_toggled(self, checked: bool) -> None:
        if self._active_canvas is None:
            return
        for canvas in self._canvases:
            d = canvas.settings.to_dict()
            d["cursor_readout"] = bool(checked)
            self.set_plot_settings(PlotSettings.from_dict(d), canvas)
        self._sync_chrome_from_settings()

    def _sync_chrome_from_settings(self) -> None:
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


def _weak_retranslate_listener(area: PlotsArea) -> Callable[[str], None]:
    """Translator listener that never keeps a deleted PlotsArea alive."""
    ref = weakref.ref(area)

    def _call(_lang: str) -> None:
        target = ref()
        if target is not None and shiboken6.isValid(target):
            target.retranslate()

    return _call
