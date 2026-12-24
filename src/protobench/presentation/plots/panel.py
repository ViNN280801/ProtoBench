"""Right-side sectioned plot settings panel (UX67): live edits, single undo per commit.

Pure Qt widgets: constructing or toggling this panel never imports pyqtgraph or numpy.
All text goes through ``ctx.t`` and ``retranslate``; no fixed pixel widths are used.
"""

from __future__ import annotations

from collections.abc import Callable

from typing import Any

from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFormLayout,
    QFrame,
    QGroupBox,
    QLineEdit,
    QLabel,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from protobench.domain.plot_settings import (
    LEGEND_POSITIONS,
    MARKER_SHAPES,
    PEN_STYLES,
    PlotSettings,
    PlotSettingsError,
    display_legend_label,
)
from protobench.presentation.context import UiContext

_FONT_TARGETS = ("title", "axis_title", "ticks", "legend")
_FONT_LABEL_KEYS = {
    "title": "plots.font_target_title",
    "axis_title": "plots.font_target_axis",
    "ticks": "plots.font_target_ticks",
    "legend": "plots.font_target_legend",
}


def _combo_data(combo: QComboBox) -> str:
    value = combo.currentData()
    return value if isinstance(value, str) else ""


class PlotSettingsPanel(QFrame):
    """Sectioned live settings editor for the active plot."""

    def __init__(
        self,
        ctx: UiContext,
        on_commit: Callable[[PlotSettings], None],
        on_second_y_requested: Callable[[bool, str | None], None],
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._ctx = ctx
        self._on_commit = on_commit
        self._on_second_y_requested = on_second_y_requested
        self._settings = PlotSettings()
        self._loading = False
        self._built = False
        self._template_names: tuple[str, ...] = ()
        self._boxes: list[tuple[QGroupBox, str]] = []
        self._labels: list[tuple[QLabel, str]] = []

        self.setObjectName("plots_settings")
        self.setFrameShape(QFrame.Shape.StyledPanel)
        self._outer = QVBoxLayout(self)

    def __getattr__(self, name: str) -> Any:
        """Build inner controls lazily when external code accesses a control attribute."""
        if name.startswith("_"):
            raise AttributeError(name)
        if not self.__dict__.get("_built", False):
            self.ensure_built()
        return super().__getattribute__(name)

    def ensure_built(self) -> None:
        """Create inner sections once (on panel open, plot add or control access)."""
        if self._built:
            return
        self._built = True
        self.title_edit = QLineEdit(self)
        self.title_visible = QCheckBox(self)
        self.x_title = QLineEdit(self)
        self.x_unit = QLineEdit(self)
        self.y_title = QLineEdit(self)
        self.y_unit = QLineEdit(self)
        self.right_y_title = QLineEdit(self)
        self.x_scale = QComboBox(self)
        self.y_scale = QComboBox(self)
        self.x_range_mode = QComboBox(self)
        self.y_range_mode = QComboBox(self)
        self.second_y_check = QCheckBox(self)

        self.major_grid = QCheckBox(self)
        self.minor_grid = QCheckBox(self)
        self.minor_spacing_mode = QComboBox(self)
        self.minor_spacing_value = self._spin(0.001, 1_000_000.0, 4)

        self.font_family_edits: dict[str, QLineEdit] = {}
        self.font_size_spins: dict[str, QDoubleSpinBox] = {}
        self.font_bold_checks: dict[str, QCheckBox] = {}
        self.font_italic_checks: dict[str, QCheckBox] = {}

        self.legend_visible = QCheckBox(self)
        self.legend_frame = QCheckBox(self)
        self.legend_bg = QCheckBox(self)
        self.legend_pos = QComboBox(self)

        self.auto_scroll = QCheckBox(self)
        self.auto_window = self._spin(0.1, 86_400_000.0, 1)
        self.pan_enabled = QCheckBox(self)
        self.zoom_enabled = QCheckBox(self)
        self.cursor_readout = QCheckBox(self)
        self.export_bg = QComboBox(self)

        self.curve_combo = QComboBox(self)
        self.curve_visible = QCheckBox(self)
        self.curve_end_label = QCheckBox(self)
        self.curve_axis = QComboBox(self)
        self.curve_marker = QComboBox(self)
        self.curve_style = QComboBox(self)
        self.curve_width = self._spin(0.1, 20.0, 2)
        self.curve_color_combo = QComboBox(self)

        self.template_name_edit = QLineEdit(self)
        self.template_combo = QComboBox(self)
        self.template_save_button = QPushButton(self)
        self.template_load_button = QPushButton(self)

        scroll = QScrollArea(self)
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        content = QWidget(scroll)
        layout = QVBoxLayout(content)
        self._title_group(layout)
        self._axes_group(layout)
        self._grid_group(layout)
        self._fonts_group(layout)
        self._signals_group(layout)
        self._legend_group(layout)
        self._view_group(layout)
        self._export_group(layout)
        self._template_group(layout)
        layout.addStretch(1)
        scroll.setWidget(content)

        self._outer.addWidget(scroll, 1)
        self._wire_signals()
        self.retranslate()
        self.sync_from_settings(self._settings)
        self.refresh_templates(self._template_names)

    def _spin(self, lo: float, hi: float, decimals: int) -> QDoubleSpinBox:
        spin = QDoubleSpinBox(self)
        spin.setRange(lo, hi)
        spin.setDecimals(decimals)
        return spin

    def _box_into(self, layout: QVBoxLayout, key: str) -> QGroupBox:
        box = QGroupBox()
        box.setObjectName(f"plots_group_{key.rsplit(chr(46), 1)[-1]}")
        self._boxes.append((box, key))
        layout.addWidget(box)
        return box

    def _row(self, form: QFormLayout, key: str, widget: QWidget) -> None:
        label = QLabel()
        self._labels.append((label, key))
        form.addRow(label, widget)

    def _title_group(self, layout: QVBoxLayout) -> None:
        form = QFormLayout(self._box_into(layout, "plots.sec_title"))
        self._row(form, "plots.lbl_title", self.title_edit)
        self._row(form, "plots.lbl_title_visible", self.title_visible)

    def _axes_group(self, layout: QVBoxLayout) -> None:
        form = QFormLayout(self._box_into(layout, "plots.sec_axes"))
        self._row(form, "plots.lbl_axis_x", self.x_title)
        self._row(form, "plots.lbl_x_unit", self.x_unit)
        self._row(form, "plots.lbl_axis_y", self.y_title)
        self._row(form, "plots.lbl_y_unit", self.y_unit)
        self._row(form, "plots.lbl_right_axis", self.right_y_title)
        self._row(form, "plots.lbl_axis_scale", self.x_scale)
        self._row(form, "plots.lbl_axis_scale", self.y_scale)
        self._row(form, "plots.lbl_range_mode", self.x_range_mode)
        self._row(form, "plots.lbl_range_mode", self.y_range_mode)
        self._row(form, "plots.lbl_second_y", self.second_y_check)

    def _grid_group(self, layout: QVBoxLayout) -> None:
        form = QFormLayout(self._box_into(layout, "plots.sec_grid"))
        self._row(form, "plots.lbl_major_grid", self.major_grid)
        self._row(form, "plots.lbl_minor_grid", self.minor_grid)
        self._row(form, "plots.lbl_range_mode", self.minor_spacing_mode)
        self._row(form, "plots.lbl_minor_grid", self.minor_spacing_value)

    def _fonts_group(self, layout: QVBoxLayout) -> None:
        outer = QVBoxLayout(self._box_into(layout, "plots.sec_fonts"))
        for target in _FONT_TARGETS:
            sub = QGroupBox(self)
            self._boxes.append((sub, _FONT_LABEL_KEYS[target]))
            form = QFormLayout(sub)
            family = QLineEdit(self)
            size = self._spin(4.0, 72.0, 1)
            bold = QCheckBox(self)
            italic = QCheckBox(self)
            self.font_family_edits[target] = family
            self.font_size_spins[target] = size
            self.font_bold_checks[target] = bold
            self.font_italic_checks[target] = italic
            self._row(form, "plots.lbl_font_family", family)
            self._row(form, "plots.lbl_font_size", size)
            self._row(form, "plots.lbl_bold", bold)
            self._row(form, "plots.lbl_italic", italic)
            outer.addWidget(sub)

    def _signals_group(self, layout: QVBoxLayout) -> None:
        form = QFormLayout(self._box_into(layout, "plots.sec_signals"))
        self._row(form, "plots.lbl_curve", self.curve_combo)
        self._row(form, "plots.lbl_curve_color", self.curve_color_combo)
        self._row(form, "plots.lbl_curve_marker", self.curve_marker)
        self._row(form, "plots.lbl_curve_style", self.curve_style)
        self._row(form, "plots.lbl_curve_width", self.curve_width)
        self._row(form, "plots.lbl_curve_axis", self.curve_axis)
        self._row(form, "plots.lbl_curve_visible", self.curve_visible)
        self._row(form, "plots.lbl_curve_end_label", self.curve_end_label)

    def _legend_group(self, layout: QVBoxLayout) -> None:
        form = QFormLayout(self._box_into(layout, "plots.sec_legend"))
        self._row(form, "plots.lbl_legend_visible", self.legend_visible)
        self._row(form, "plots.lbl_legend_frame", self.legend_frame)
        self._row(form, "plots.lbl_legend_bg", self.legend_bg)
        self._row(form, "plots.lbl_legend_pos", self.legend_pos)

    def _view_group(self, layout: QVBoxLayout) -> None:
        form = QFormLayout(self._box_into(layout, "plots.sec_view"))
        self._row(form, "plots.lbl_auto_scroll", self.auto_scroll)
        self._row(form, "plots.lbl_auto_scroll_window", self.auto_window)
        self._row(form, "plots.lbl_pan", self.pan_enabled)
        self._row(form, "plots.lbl_zoom", self.zoom_enabled)
        self._row(form, "plots.cursor", self.cursor_readout)

    def _export_group(self, layout: QVBoxLayout) -> None:
        form = QFormLayout(self._box_into(layout, "plots.sec_export"))
        self._row(form, "plots.lbl_export_bg", self.export_bg)

    def _template_group(self, layout: QVBoxLayout) -> None:
        form = QFormLayout(self._box_into(layout, "plots.sec_template"))
        self._row(form, "plots.lbl_template", self.template_name_edit)
        self._row(form, "plots.sec_template", self.template_combo)
        form.addRow(self.template_save_button)
        form.addRow(self.template_load_button)

    def _wire_signals(self) -> None:
        for edit in (
            self.title_edit,
            self.x_title,
            self.x_unit,
            self.y_title,
            self.y_unit,
            self.right_y_title,
        ):
            edit.editingFinished.connect(self.commit_now)
        for edit in self.font_family_edits.values():
            edit.editingFinished.connect(self.commit_now)
        for check in (
            self.title_visible,
            self.major_grid,
            self.minor_grid,
            self.legend_visible,
            self.legend_frame,
            self.legend_bg,
            self.auto_scroll,
            self.pan_enabled,
            self.zoom_enabled,
            self.cursor_readout,
        ):
            check.toggled.connect(self._on_simple_signal)
        for spin in (self.minor_spacing_value, self.auto_window, *self.font_size_spins.values()):
            spin.valueChanged.connect(self._on_simple_signal)
        for combo in (
            self.x_scale,
            self.y_scale,
            self.x_range_mode,
            self.y_range_mode,
            self.minor_spacing_mode,
            self.legend_pos,
            self.export_bg,
        ):
            combo.currentIndexChanged.connect(self._on_simple_signal)
        self.second_y_check.toggled.connect(self._on_second_y_toggled)
        self.curve_combo.currentIndexChanged.connect(self._on_curve_selected)
        for check in (self.curve_visible, self.curve_end_label):
            check.toggled.connect(self._on_curve_signal)
        self.curve_width.valueChanged.connect(self._on_curve_signal)
        for combo in (self.curve_axis, self.curve_marker, self.curve_style, self.curve_color_combo):
            combo.currentIndexChanged.connect(self._on_curve_signal)
        self.template_combo.currentTextChanged.connect(self._on_template_selected)

    def commit_now(self) -> None:
        """Public commit of current panel widget values as at most one undo edit."""
        if not self._built or self._loading:
            return
        d = self._settings.to_dict()
        self._collect_simple(d)
        self._commit_tree(d)

    def sync_from_settings(self, settings: PlotSettings) -> None:
        """Update widgets from ``settings`` without emitting edit commits."""
        self._settings = settings
        if not self._built:
            return
        self._loading = True
        try:
            self.title_edit.setText(settings.title_text)
            self.title_visible.setChecked(settings.title_visible)
            self.x_title.setText(settings.x.title)
            self.x_unit.setText(settings.x.unit)
            self.y_title.setText(settings.left_y.title)
            self.y_unit.setText(settings.left_y.unit)
            self.right_y_title.setText(settings.right_y.title)
            self._select_data(self.x_scale, settings.x.scale)
            self._select_data(self.y_scale, settings.left_y.scale)
            self._select_data(self.x_range_mode, settings.x.range_mode)
            self._select_data(self.y_range_mode, settings.left_y.range_mode)
            self.second_y_check.setChecked(settings.second_y_enabled)
            self.major_grid.setChecked(settings.grid.major.visible)
            self.minor_grid.setChecked(settings.grid.minor.visible)
            self._select_data(self.minor_spacing_mode, settings.grid.minor.spacing)
            self.minor_spacing_value.setValue(settings.grid.minor.spacing_value)
            fonts = {
                "title": settings.fonts.title,
                "axis_title": settings.fonts.axis_title,
                "ticks": settings.fonts.ticks,
                "legend": settings.fonts.legend,
            }
            for key, f in fonts.items():
                self.font_family_edits[key].setText(f.family)
                self.font_size_spins[key].setValue(f.size)
                self.font_bold_checks[key].setChecked(f.weight == "bold")
                self.font_italic_checks[key].setChecked(f.italic)
            self.legend_visible.setChecked(settings.legend.visible)
            self.legend_frame.setChecked(settings.legend.frame)
            self.legend_bg.setChecked(settings.legend.background)
            self._select_data(self.legend_pos, settings.legend.position)
            self.auto_scroll.setChecked(settings.auto_scroll)
            self.auto_window.setValue(settings.auto_scroll_window_s)
            self.pan_enabled.setChecked(settings.pan_enabled)
            self.zoom_enabled.setChecked(settings.zoom_enabled)
            self.cursor_readout.setChecked(settings.cursor_readout)
            self._select_data(self.export_bg, settings.export_background)
            self._sync_curve_combo()
            self._sync_curve_widgets()
        finally:
            self._loading = False

    def refresh_templates(self, names: tuple[str, ...]) -> None:
        self._template_names = names
        if not self._built:
            return
        current = self.template_combo.currentText()
        self._loading = True
        try:
            self.template_combo.blockSignals(True)
            self.template_combo.clear()
            for name in names:
                self.template_combo.addItem(name)
            if current and current in names:
                self.template_combo.setCurrentText(current)
            self.template_combo.blockSignals(False)
            if not self.template_name_edit.text() and self.template_combo.count():
                self.template_name_edit.setText(self.template_combo.currentText())
            self.template_load_button.setEnabled(bool(names))
            self.template_load_button.setToolTip(
                "" if names else self._ctx.t("plots.no_templates_reason")
            )
        finally:
            self._loading = False

    def retranslate(self) -> None:
        """Switch all chrome labels and option names to the current language."""
        if not self._built:
            return
        t = self._ctx.t
        for box, key in self._boxes:
            box.setTitle(t(key))
        for label, key in self._labels:
            label.setText(t(key))
        scale_opts = [("linear", t("plots.scale_linear")), ("log", t("plots.scale_log"))]
        range_opts = [
            ("auto", t("plots.range_auto")),
            ("fixed", t("plots.range_fixed")),
            ("follow", t("plots.range_follow")),
        ]
        self._fill_options(self.x_scale, scale_opts)
        self._fill_options(self.y_scale, scale_opts)
        self._fill_options(self.x_range_mode, range_opts)
        self._fill_options(self.y_range_mode, range_opts)
        self._fill_options(
            self.minor_spacing_mode,
            [("auto", t("plots.range_auto")), ("fixed", t("plots.range_fixed"))],
        )
        pos_labels = {
            "top_left": t("plots.pos_top_left"),
            "top_right": t("plots.pos_top_right"),
            "bottom_left": t("plots.pos_bottom_left"),
            "bottom_right": t("plots.pos_bottom_right"),
            "outside_top": t("plots.pos_outside_top"),
        }
        self._fill_options(self.legend_pos, [(p, pos_labels[p]) for p in LEGEND_POSITIONS])
        self._fill_options(
            self.export_bg,
            [("print", t("plots.bg_print")), ("screen", t("plots.bg_screen"))],
        )
        self._fill_options(
            self.curve_axis, [("left", t("plots.axis_left")), ("right", t("plots.axis_right"))]
        )
        marker_labels = {
            "none": t("plots.marker_none"),
            "o": t("plots.marker_o"),
            "s": t("plots.marker_s"),
            "d": t("plots.marker_d"),
            "t": t("plots.marker_t"),
            "x": t("plots.marker_x"),
        }
        self._fill_options(self.curve_marker, [(m, marker_labels[m]) for m in MARKER_SHAPES])
        style_labels = {
            "solid": t("plots.style_solid"),
            "dash": t("plots.style_dash"),
            "dot": t("plots.style_dot"),
            "dash_dot": t("plots.style_dash_dot"),
        }
        self._fill_options(self.curve_style, [(s, style_labels[s]) for s in PEN_STYLES])
        self._loading = True
        try:
            self._fill_color_combo()
        finally:
            self._loading = False
        self.template_name_edit.setPlaceholderText(t("plots.template_name_hint"))
        self.template_save_button.setText(t("plots.template_save"))
        self.template_load_button.setText(t("plots.template_load"))
        self.second_y_check.setToolTip(t("plots.second_y_button"))
        self.template_load_button.setToolTip(
            "" if self.template_combo.count() else t("plots.no_templates_reason")
        )
        self.sync_from_settings(self._settings)

    def _fill_options(self, combo: QComboBox, options: list[tuple[str, str]]) -> None:
        current = combo.currentData()
        combo.blockSignals(True)
        combo.clear()
        for value, label_text in options:
            combo.addItem(label_text, value)
        idx = combo.findData(current)
        combo.setCurrentIndex(idx if idx >= 0 else 0)
        combo.blockSignals(False)

    def _fill_color_combo(self) -> None:
        current = self.curve_color_combo.currentData()
        self.curve_color_combo.clear()
        self.curve_color_combo.addItem(self._ctx.t("plots.color_auto"), "")
        for slot in range(8):
            label_text = self._ctx.t("plots.palette_slot", n=slot + 1)
            self.curve_color_combo.addItem(label_text, str(slot))
        idx = self.curve_color_combo.findData(current)
        self.curve_color_combo.setCurrentIndex(idx if idx >= 0 else 0)

    def _sync_curve_combo(self) -> None:
        current = self._selected_curve_id()
        self.curve_combo.blockSignals(True)
        self.curve_combo.clear()
        for curve in self._settings.curves:
            label_text = display_legend_label(curve)
            self.curve_combo.addItem(label_text, curve.id)
        idx = self.curve_combo.findData(current)
        self.curve_combo.setCurrentIndex(
            idx if idx >= 0 else (0 if self.curve_combo.count() else -1)
        )
        self.curve_combo.blockSignals(False)

    def _selected_curve_id(self) -> str:
        data = self.curve_combo.currentData()
        return data if isinstance(data, str) else ""

    def _sync_curve_widgets(self) -> None:
        cid = self._selected_curve_id()
        curve = next((c for c in self._settings.curves if c.id == cid), None)
        enabled = curve is not None
        for w in (
            self.curve_visible,
            self.curve_end_label,
            self.curve_axis,
            self.curve_marker,
            self.curve_style,
            self.curve_width,
            self.curve_color_combo,
        ):
            w.setEnabled(enabled)
        if curve is None:
            return
        self.curve_visible.setChecked(curve.visible)
        self.curve_end_label.setChecked(curve.end_label)
        self._select_data(self.curve_axis, curve.axis)
        self._select_data(self.curve_marker, curve.marker)
        self._select_data(self.curve_style, curve.style)
        self.curve_width.setValue(curve.width)
        color_idx = 0 if curve.color else curve.color_slot + 1
        self.curve_color_combo.setCurrentIndex(color_idx)

    def _select_data(self, combo: QComboBox, value: str) -> None:
        idx = combo.findData(value)
        if idx >= 0:
            combo.setCurrentIndex(idx)

    def _on_simple_signal(self, *_args: object) -> None:
        self.commit_now()

    def _on_second_y_toggled(self, checked: bool) -> None:
        if self._loading:
            return
        if checked and not self._settings.second_y_enabled:
            self._on_second_y_requested(True, None)
            self.sync_from_settings(self._settings)
            return
        d = self._settings.to_dict()
        d["second_y_enabled"] = bool(checked)
        self._commit_tree(d)

    def _on_curve_selected(self, *_args: object) -> None:
        if self._loading:
            return
        self._loading = True
        try:
            self._sync_curve_widgets()
        finally:
            self._loading = False

    def _on_curve_signal(self, *_args: object) -> None:
        if self._loading:
            return
        cid = self._selected_curve_id()
        if not cid:
            return
        target_axis = _combo_data(self.curve_axis)
        if target_axis == "right" and not self._settings.second_y_enabled:
            self._on_second_y_requested(True, cid)
            self.sync_from_settings(self._settings)
            return
        d = self._settings.to_dict()
        for c in d["curves"]:
            if c["id"] == cid:
                c["visible"] = self.curve_visible.isChecked()
                c["end_label"] = self.curve_end_label.isChecked()
                c["axis"] = target_axis
                c["marker"] = _combo_data(self.curve_marker)
                c["style"] = _combo_data(self.curve_style)
                c["width"] = float(self.curve_width.value())
                if self.curve_color_combo.currentIndex() == 0:
                    c["color"] = ""
                else:
                    c["color"] = ""
                    c["color_slot"] = self.curve_color_combo.currentIndex() - 1
                break
        self._commit_tree(d)

    def _collect_simple(self, d: dict[str, Any]) -> None:
        d["title_text"] = self.title_edit.text()
        d["title_visible"] = self.title_visible.isChecked()
        d["x"]["title"] = self.x_title.text()
        d["x"]["unit"] = self.x_unit.text()
        d["x"]["scale"] = _combo_data(self.x_scale)
        d["x"]["range_mode"] = _combo_data(self.x_range_mode)
        d["left_y"]["title"] = self.y_title.text()
        d["left_y"]["unit"] = self.y_unit.text()
        d["left_y"]["scale"] = _combo_data(self.y_scale)
        d["left_y"]["range_mode"] = _combo_data(self.y_range_mode)
        d["right_y"]["title"] = self.right_y_title.text()
        d["grid"]["major"]["visible"] = self.major_grid.isChecked()
        d["grid"]["minor"]["visible"] = self.minor_grid.isChecked()
        d["grid"]["minor"]["spacing"] = _combo_data(self.minor_spacing_mode)
        d["grid"]["minor"]["spacing_value"] = float(self.minor_spacing_value.value())
        for key in _FONT_TARGETS:
            fd = d["fonts"][key]
            fd["family"] = self.font_family_edits[key].text()
            fd["size"] = float(self.font_size_spins[key].value())
            fd["weight"] = "bold" if self.font_bold_checks[key].isChecked() else "normal"
            fd["italic"] = self.font_italic_checks[key].isChecked()
        d["legend"]["visible"] = self.legend_visible.isChecked()
        d["legend"]["frame"] = self.legend_frame.isChecked()
        d["legend"]["background"] = self.legend_bg.isChecked()
        d["legend"]["position"] = _combo_data(self.legend_pos)
        d["auto_scroll"] = self.auto_scroll.isChecked()
        d["auto_scroll_window_s"] = float(self.auto_window.value())
        d["pan_enabled"] = self.pan_enabled.isChecked()
        d["zoom_enabled"] = self.zoom_enabled.isChecked()
        d["cursor_readout"] = self.cursor_readout.isChecked()
        d["export_background"] = _combo_data(self.export_bg)

    def _commit_tree(self, d: dict[str, Any]) -> None:
        try:
            new = PlotSettings.from_dict(d)
        except PlotSettingsError:
            return
        if new != self._settings:
            self._on_commit(new)

    def _on_template_selected(self, text: str) -> None:
        if not self._loading and text and text != self.template_name_edit.text():
            self.template_name_edit.setText(text)
