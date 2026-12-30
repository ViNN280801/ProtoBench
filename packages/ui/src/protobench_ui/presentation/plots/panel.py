"""Right-side sectioned plot settings panel (UX67): live edits, undoable commits.

Pure Qt widgets: constructing or toggling this panel never imports pyqtgraph or numpy.
All text goes through ``ctx.t`` and ``retranslate``; no fixed pixel widths are used.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from dataclasses import replace
from functools import partial

from typing import Any

from PySide6.QtCore import Qt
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

from protobench_ui.domain.plot_settings import (
    CurveSettings,
    DerivedSeriesSpec,
    LEGEND_POSITIONS,
    MARKER_SHAPES,
    PEN_STYLES,
    PALETTE_LIGHT,
    PlotSettings,
    PlotSettingsError,
    display_legend_label,
)
from protobench_core.validation import Issue
from protobench_ui.presentation.context import UiContext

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
        on_commit: Callable[[PlotSettings, str | None], None],
        on_second_y_requested: Callable[[bool, str | None], None],
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._ctx = ctx
        self._on_commit = on_commit
        self._on_second_y_requested = on_second_y_requested
        self._cb_save_template: Callable[[], Any] | None = None
        self._cb_apply_template: Callable[[], Any] | None = None
        self._cb_save_file: Callable[[], Any] | None = None
        self._cb_load_file: Callable[[], Any] | None = None
        self._settings = PlotSettings()
        self._loading = False
        self._built = False
        self._template_names: tuple[str, ...] = ()
        self._role_series: dict[str, list[tuple[str, str]]] = {}
        self._role_titles: dict[str, str] = {}
        self._series_expressions: dict[str, str] = {}
        self._doc_alignment_defaults: dict[str, Any] = {}
        self._boxes: list[tuple[QGroupBox, str]] = []
        self._labels: list[tuple[QLabel, str]] = []
        self._row_labels: dict[QWidget, QLabel] = {}
        self._spin_keys: dict[QDoubleSpinBox, str] = {}
        self.last_issues: tuple[Issue, ...] = ()

        self.setObjectName("plots_settings")
        self.setFrameShape(QFrame.Shape.StyledPanel)
        self._outer = QVBoxLayout(self)

    def bind_callbacks(
        self,
        *,
        save_template: Callable[[], Any] | None = None,
        apply_template: Callable[[], Any] | None = None,
        save_template_file: Callable[[], Any] | None = None,
        load_template_file: Callable[[], Any] | None = None,
    ) -> None:
        """Bind template Save/Apply and file dialog button actions."""
        self._cb_save_template = save_template
        self._cb_apply_template = apply_template
        self._cb_save_file = save_template_file
        self._cb_load_file = load_template_file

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
        self.right_y_unit = QLineEdit(self)
        self.x_scale = QComboBox(self)
        self.y_scale = QComboBox(self)
        self.x_range_mode = QComboBox(self)
        self.y_range_mode = QComboBox(self)
        self.second_y_check = QCheckBox(self)

        self.x_min_value = self._spin(-1e12, 1e12, 4)
        self.x_max_value = self._spin(-1e12, 1e12, 4)
        self.x_follow_seconds = self._spin(0.05, 86_400_000.0, 2)
        self.y_min_value = self._spin(-1e12, 1e12, 4)
        self.y_max_value = self._spin(-1e12, 1e12, 4)
        self.y_follow_seconds = self._spin(0.05, 86_400_000.0, 2)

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

        self.alignment_method = QComboBox(self)
        self.max_gap_ms = self._spin(0.0, 1e12, 3)
        self.max_row_skew_ms = self._spin(0.0, 1e12, 3)
        self.show_skew_markers = QCheckBox(self)
        self.show_dropped_count = QCheckBox(self)
        self.same_record_step_check = QCheckBox(self)
        self.x_mode_combo = QComboBox(self)
        self.role_combo = QComboBox(self)
        self.x_series_combo = QComboBox(self)
        self.y_series_combo = QComboBox(self)
        self.apply_binding_button = QPushButton(self)

        self.curve_combo = QComboBox(self)
        self.curve_visible = QCheckBox(self)
        self.curve_end_label = QCheckBox(self)
        self.curve_axis = QComboBox(self)
        self.curve_marker = QComboBox(self)
        self.curve_style = QComboBox(self)
        self.curve_width = self._spin(0.1, 20.0, 2)
        self.curve_color_combo = QComboBox(self)
        self.curve_smoothing = QCheckBox(self)

        self.template_name_edit = QLineEdit(self)
        self.template_combo = QComboBox(self)
        self.template_save_button = QPushButton(self)
        self.template_load_button = QPushButton(self)
        self.template_save_file_button = QPushButton(self)
        self.template_load_file_button = QPushButton(self)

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
        self._alignment_group(layout)
        self._legend_group(layout)
        self._view_group(layout)
        self._export_group(layout)
        self._template_group(layout)
        layout.addStretch(1)
        scroll.setWidget(content)

        self._outer.addWidget(scroll, 1)
        self.reset_defaults = QPushButton(self)
        self.reset_defaults.setObjectName("plots_reset_defaults")
        self.reset_defaults.clicked.connect(self._reset_appearance)
        self._outer.addWidget(self.reset_defaults)
        self.issue_label = QLabel(self)
        self.issue_label.setWordWrap(True)
        self.issue_label.setProperty("role", "error")
        self.issue_label.setVisible(False)
        self._outer.addWidget(self.issue_label)
        self._wire_signals()
        self.retranslate()
        self.sync_from_settings(self._settings)
        self.refresh_templates(self._template_names)

    def _spin(self, lo: float, hi: float, decimals: int) -> QDoubleSpinBox:
        spin = QDoubleSpinBox(self)
        spin.setRange(lo, hi)
        spin.setDecimals(decimals)
        spin.setKeyboardTracking(False)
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
        self._row_labels[widget] = label
        form.addRow(label, widget)

    def _set_row_visible(self, widget: QWidget, visible: bool) -> None:
        widget.setVisible(visible)
        label = self._row_labels.get(widget)
        if label is not None:
            label.setVisible(visible)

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
        self._row(form, "plots.lbl_right_y_unit", self.right_y_unit)
        self._row(form, "plots.lbl_x_scale", self.x_scale)
        self._row(form, "plots.lbl_y_scale", self.y_scale)
        self._row(form, "plots.lbl_x_range_mode", self.x_range_mode)
        self._row(form, "plots.lbl_y_range_mode", self.y_range_mode)
        self._row(form, "plots.lbl_x_min", self.x_min_value)
        self._row(form, "plots.lbl_x_max", self.x_max_value)
        self._row(form, "plots.lbl_x_follow", self.x_follow_seconds)
        self._row(form, "plots.lbl_y_min", self.y_min_value)
        self._row(form, "plots.lbl_y_max", self.y_max_value)
        self._row(form, "plots.lbl_y_follow", self.y_follow_seconds)
        self._row(form, "plots.lbl_second_y", self.second_y_check)

    def _grid_group(self, layout: QVBoxLayout) -> None:
        form = QFormLayout(self._box_into(layout, "plots.sec_grid"))
        self._row(form, "plots.lbl_major_grid", self.major_grid)
        self._row(form, "plots.lbl_minor_grid", self.minor_grid)
        self._row(form, "plots.lbl_minor_spacing_mode", self.minor_spacing_mode)
        self._row(form, "plots.lbl_minor_spacing_value", self.minor_spacing_value)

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
            self._spin_keys[size] = f"font_size_{target}"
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
        self._row(form, "plots.lbl_smoothing", self.curve_smoothing)
        self._row(form, "plots.lbl_curve_axis", self.curve_axis)
        self._row(form, "plots.lbl_curve_visible", self.curve_visible)
        self._row(form, "plots.lbl_curve_end_label", self.curve_end_label)

    def _alignment_group(self, layout: QVBoxLayout) -> None:
        form = QFormLayout(self._box_into(layout, "plots.sec_alignment"))
        self._row(form, "plots.lbl_alignment_method", self.alignment_method)
        self._row(form, "plots.lbl_max_gap_ms", self.max_gap_ms)
        self._row(form, "plots.lbl_max_row_skew_ms", self.max_row_skew_ms)
        self._row(form, "plots.lbl_show_skew_markers", self.show_skew_markers)
        self._row(form, "plots.lbl_show_dropped_count", self.show_dropped_count)
        self._row(form, "plots.lbl_same_record_step", self.same_record_step_check)
        self._row(form, "plots.lbl_x_mode", self.x_mode_combo)
        self._row(form, "plots.lbl_role", self.role_combo)
        self._row(form, "plots.lbl_x_series", self.x_series_combo)
        self._row(form, "plots.lbl_y_series", self.y_series_combo)
        form.addRow(self.apply_binding_button)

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
        self._row(form, "plots.lbl_saved_templates", self.template_combo)
        form.addRow(self.template_save_button)
        form.addRow(self.template_load_button)
        form.addRow(self.template_save_file_button)
        form.addRow(self.template_load_file_button)

    def _wire_signals(self) -> None:
        self._spin_keys.update(
            {
                self.minor_spacing_value: "minor_spacing_value",
                self.auto_window: "auto_window",
                self.x_min_value: "x_min_value",
                self.x_max_value: "x_max_value",
                self.x_follow_seconds: "x_follow_seconds",
                self.y_min_value: "y_min_value",
                self.y_max_value: "y_max_value",
                self.y_follow_seconds: "y_follow_seconds",
                self.curve_width: "curve_width",
                self.max_gap_ms: "max_gap_ms",
                self.max_row_skew_ms: "max_row_skew_ms",
            }
        )
        for edit in (
            self.title_edit,
            self.x_title,
            self.x_unit,
            self.y_title,
            self.y_unit,
            self.right_y_title,
            self.right_y_unit,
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
        for spin, key in self._spin_keys.items():
            if spin is self.curve_width:
                spin.valueChanged.connect(self._on_spin_curve_signal)
            else:
                spin.valueChanged.connect(partial(self._on_spin_signal, key))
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
        for check in (self.curve_visible, self.curve_end_label, self.curve_smoothing):
            check.toggled.connect(self._on_curve_signal)
        for combo in (self.curve_axis, self.curve_marker, self.curve_style, self.curve_color_combo):
            combo.currentIndexChanged.connect(self._on_curve_signal)
        self.template_combo.currentTextChanged.connect(self._on_template_selected)
        self.template_save_button.clicked.connect(self._on_save_template_clicked)
        self.template_load_button.clicked.connect(self._on_apply_template_clicked)
        self.template_save_file_button.clicked.connect(self._on_save_file_clicked)
        self.template_load_file_button.clicked.connect(self._on_load_file_clicked)
        for combo in (self.alignment_method, self.x_mode_combo):
            combo.currentIndexChanged.connect(self._on_simple_signal)
        for check in (
            self.show_skew_markers,
            self.show_dropped_count,
            self.same_record_step_check,
        ):
            check.toggled.connect(self._on_simple_signal)
        self.role_combo.currentIndexChanged.connect(self._on_role_combo_changed)
        self.x_series_combo.currentIndexChanged.connect(self._on_x_series_combo_changed)
        self.apply_binding_button.clicked.connect(self._on_apply_binding_clicked)

    def set_role_choices(
        self,
        roles: Iterable[tuple[str, str]],
        series_by_role: Mapping[str, Iterable[tuple[str, str]]],
        series_expressions: Mapping[str, str] | None = None,
    ) -> None:
        """Populate role selector, per-role Y series and cross-role X choices."""
        self._role_titles = {
            rid: label or (self._ctx.t("plots.role_expressions") if not rid else rid)
            for rid, label in roles
        }
        self._role_series = {k: list(v) for k, v in series_by_role.items()}
        if series_expressions is not None:
            self._series_expressions = dict(series_expressions)
        if self._built:
            self._loading = True
            try:
                self._fill_role_combo(self._combo_role())
                self._fill_source_combos()
            finally:
                self._loading = False

    def set_document_defaults(self, defaults: Mapping[str, Any]) -> None:
        """Store experiment-level alignment defaults applied to bindings on auto."""
        self._doc_alignment_defaults = dict(defaults)

    def _combo_role(self) -> str:
        if not self._built:
            return ""
        return _combo_data(self.role_combo)

    def _fill_role_combo(self, selected: str) -> None:
        current = selected or _combo_data(self.role_combo)
        opts = [(rid, label) for rid, label in self._role_titles.items()]
        self._fill_options(self.role_combo, opts)
        if current:
            self._select_data(self.role_combo, current)

    def _fill_source_combos(self) -> None:
        if not self._built:
            return
        role = _combo_data(self.role_combo)
        x_current = _combo_data(self.x_series_combo)
        x_current_role = self._x_combo_role()
        x_opts: list[tuple[str, str]] = [("", self._ctx.t("plots.x_source_time"))]
        x_roles: list[str] = []
        ordered_roles = [rid for rid in self._role_titles if rid in self._role_series]
        ordered_roles.extend(rid for rid in self._role_series if rid not in ordered_roles)
        for rid in ordered_roles:
            for sid, label in self._role_series.get(rid, []):
                x_opts.append((sid, f"{rid}: {label}"))
                x_roles.append(rid)
        for spec in self._settings.derived_series:
            x_opts.append((spec.id, spec.title or spec.id))
            x_roles.append("")
        self._fill_options(self.x_series_combo, x_opts)
        for i, x_role in enumerate(x_roles):
            self.x_series_combo.setItemData(i + 1, x_role, Qt.ItemDataRole.UserRole + 1)
        if x_current:
            self._select_x_choice(x_current, x_current_role)
        y_opts: list[tuple[str, str]] = list(self._role_series.get(role, []))
        for spec in self._settings.derived_series:
            y_opts.append((f"derived:{spec.id}", spec.title or spec.id))
        self._fill_options(self.y_series_combo, y_opts)

    def _x_combo_role(self) -> str:
        if not self._built:
            return ""
        val = self.x_series_combo.currentData(Qt.ItemDataRole.UserRole + 1)
        return val if isinstance(val, str) else ""

    def _select_x_choice(self, sid: str, x_role: str) -> None:
        if x_role:
            for i in range(self.x_series_combo.count()):
                if self.x_series_combo.itemData(i) == sid and self._item_x_role(i) == x_role:
                    self.x_series_combo.setCurrentIndex(i)
                    return
        self._select_data(self.x_series_combo, sid)

    def _item_x_role(self, index: int) -> str:
        val = self.x_series_combo.itemData(index, Qt.ItemDataRole.UserRole + 1)
        return val if isinstance(val, str) else ""

    def _on_role_combo_changed(self, *_args: object) -> None:
        if self._loading:
            return
        self._loading = True
        try:
            self._fill_source_combos()
        finally:
            self._loading = False
        self.commit_now()

    def _on_x_series_combo_changed(self, *_args: object) -> None:
        if self._loading:
            return
        d = self._settings.to_dict()
        self._collect_simple(d)
        self._apply_x_choice(d)
        self._commit_tree(d, merge_key="x_binding")

    def _apply_x_choice(self, d: dict[str, Any]) -> None:
        x_sel = _combo_data(self.x_series_combo)
        if x_sel:
            d["x_mode"] = "series"
            d["x_series"] = x_sel
            d["x_source"] = self._x_combo_role()
        else:
            d["x_mode"] = "time"
            d["x_series"] = ""
            d["x_source"] = ""

    def _on_apply_binding_clicked(self) -> None:
        if self._loading:
            return
        d = self._settings.to_dict()
        self._collect_simple(d)
        self._apply_doc_defaults(d)
        self._apply_x_choice(d)
        y_sel = self.y_series_combo.currentData()
        y_text = self.y_series_combo.currentText()
        role_id = str(d["role"])
        role_title = str(self._role_titles.get(role_id, role_id))
        if isinstance(y_sel, str) and y_sel.startswith("derived:"):
            sid = y_sel.split(":", 1)[1]
            spec = next((s for s in self._settings.derived_series if s.id == sid), None)
            axis = spec.axis if spec else "left"
            self._upsert_bound_curve(
                d,
                sid,
                spec.title if spec and spec.title else sid,
                (spec.role_title if spec and spec.role_title else role_title),
                sid,
                spec.unit if spec else "",
                axis=axis,
            )
            if axis == "right":
                d["second_y_enabled"] = True
        elif isinstance(y_sel, str) and y_sel:
            expr = self._series_expressions.get(y_sel, "")
            if expr:
                self._ensure_expr_derived(d, y_sel, y_text, expr)
                self._upsert_bound_curve(d, y_sel, y_text, role_title, y_sel, "")
            else:
                self._upsert_bound_curve(d, y_sel, y_text, role_title, y_sel, "", source=role_id)
        self._commit_tree(d)

    def _apply_doc_defaults(self, d: dict[str, Any]) -> None:
        if not self._doc_alignment_defaults:
            return
        if d.get("alignment_method") in ("", "auto"):
            method = self._doc_alignment_defaults.get("alignment_method")
            if isinstance(method, str) and method:
                d["alignment_method"] = method
        for key in ("max_gap_ms", "max_row_skew_ms"):
            if d.get(key) is None and self._doc_alignment_defaults.get(key) is not None:
                d[key] = self._doc_alignment_defaults[key]

    def _ensure_expr_derived(self, d: dict[str, Any], sid: str, title: str, expr: str) -> None:
        from protobench_ui.application.derived_series import expression_identifiers

        specs = d["derived_series"]
        if any(item.get("id") == sid for item in specs):
            return
        refs = [n for n in expression_identifiers(expr) if n != "base"]
        spec = {
            "id": sid,
            "expression": expr,
            "title": title or sid,
            "base": refs[0] if refs else "",
        }
        merged_spec = self._default_derived_dict()
        merged_spec.update(spec)
        specs.append(merged_spec)

    def _default_derived_dict(self) -> dict[str, Any]:
        return DerivedSeriesSpec("x", "x").to_dict()

    @staticmethod
    def _upsert_bound_curve(
        d: dict[str, Any],
        cid: str,
        title: str,
        role_title: str,
        field: str,
        unit: str,
        *,
        axis: str = "left",
        source: str | None = None,
    ) -> None:
        curves = d["curves"]
        existing_ids = {c["id"] for c in curves}
        if cid in existing_ids and not any(c["id"] == cid and c["field"] == field for c in curves):
            cid = f"{cid}_{len(curves) + 1}"
        found = False
        for c in curves:
            if c["id"] == cid:
                c["field"] = field
                c["source_kind"] = "field"
                c["title"] = title
                c["role_title"] = role_title
                c["axis"] = axis
                if source is not None:
                    c["source"] = source
                if unit:
                    c["unit"] = unit
                found = True
                break
        if not found:
            curves.append(
                CurveSettings(
                    id=cid,
                    title=title,
                    role_title=role_title,
                    field=field,
                    unit=unit,
                    axis=axis,
                    source=source or "",
                ).to_dict()
            )

    def _on_save_template_clicked(self) -> None:
        if self._cb_save_template is not None:
            self._cb_save_template()

    def _on_apply_template_clicked(self) -> None:
        if self._cb_apply_template is not None:
            self._cb_apply_template()

    def _on_save_file_clicked(self) -> None:
        if self._cb_save_file is not None:
            self._cb_save_file()

    def _on_load_file_clicked(self) -> None:
        if self._cb_load_file is not None:
            self._cb_load_file()

    def show_issues(self, issues: tuple[Issue, ...]) -> None:
        self.last_issues = tuple(issues)
        if not self._built:
            return
        if issues:
            text = "\n".join(self._ctx.t(i.code, **i.arguments()) for i in issues[:3])
            self.issue_label.setText(text)
            self.issue_label.setVisible(True)
        else:
            self.issue_label.setText("")
            self.issue_label.setVisible(False)

    def _reset_appearance(self) -> None:
        """Reset visual options in one edit, retaining bindings, labels and transformations."""
        current = self._settings
        defaults = PlotSettings()
        line = CurveSettings()
        curves = tuple(
            replace(
                curve,
                color=line.color,
                color_slot=index % len(PALETTE_LIGHT),
                width=line.width,
                style=line.style,
                marker=line.marker,
                marker_size=line.marker_size,
                end_label=line.end_label,
            )
            for index, curve in enumerate(current.curves)
        )
        restored = replace(
            current,
            title_visible=defaults.title_visible,
            x=replace(defaults.x, title=current.x.title, unit=current.x.unit),
            left_y=replace(defaults.left_y, title=current.left_y.title, unit=current.left_y.unit),
            right_y=replace(
                defaults.right_y, title=current.right_y.title, unit=current.right_y.unit
            ),
            grid=defaults.grid,
            fonts=defaults.fonts,
            legend=defaults.legend,
            auto_scroll=defaults.auto_scroll,
            auto_scroll_window_s=defaults.auto_scroll_window_s,
            cursor_readout=defaults.cursor_readout,
            pan_enabled=defaults.pan_enabled,
            zoom_enabled=defaults.zoom_enabled,
            curves=curves,
        )
        if restored != current:
            self._on_commit(restored, None)

    def commit_now(self, merge_key: str | None = None) -> None:
        """Public commit of current panel widget values as at most one undo edit."""
        if not self._built or self._loading:
            return
        d = self._settings.to_dict()
        self._collect_simple(d)
        self._commit_tree(d, merge_key)

    def _sync_axis_controls_visibility(self) -> None:
        x_mode = _combo_data(self.x_range_mode)
        y_mode = _combo_data(self.y_range_mode)
        self._set_row_visible(self.x_min_value, x_mode == "fixed")
        self._set_row_visible(self.x_max_value, x_mode == "fixed")
        self._set_row_visible(self.x_follow_seconds, x_mode == "follow")
        self._set_row_visible(self.y_min_value, y_mode == "fixed")
        self._set_row_visible(self.y_max_value, y_mode == "fixed")
        self._set_row_visible(self.y_follow_seconds, y_mode == "follow")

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
            self.right_y_unit.setText(settings.right_y.unit)
            self._select_data(self.x_scale, settings.x.scale)
            self._select_data(self.y_scale, settings.left_y.scale)
            self._select_data(self.x_range_mode, settings.x.range_mode)
            self._select_data(self.y_range_mode, settings.left_y.range_mode)
            self.x_min_value.setValue(settings.x.min_value)
            self.x_max_value.setValue(settings.x.max_value)
            self.x_follow_seconds.setValue(settings.x.follow_seconds)
            self.y_min_value.setValue(settings.left_y.min_value)
            self.y_max_value.setValue(settings.left_y.max_value)
            self.y_follow_seconds.setValue(settings.left_y.follow_seconds)
            self._sync_axis_controls_visibility()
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
            self._select_data(self.alignment_method, settings.alignment_method)
            self.max_gap_ms.setValue(
                settings.max_gap_ms if settings.max_gap_ms is not None else 0.0
            )
            self.max_row_skew_ms.setValue(
                settings.max_row_skew_ms if settings.max_row_skew_ms is not None else 0.0
            )
            self.show_skew_markers.setChecked(settings.show_skew_markers)
            self.show_dropped_count.setChecked(settings.show_dropped_count)
            self.same_record_step_check.setChecked(settings.same_record_step)
            self._fill_role_combo(settings.role)
            self._select_data(self.x_mode_combo, settings.x_mode)
            self._fill_source_combos()
            self._select_x_choice(settings.x_series, settings.x_source)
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
        self.reset_defaults.setText(t("common.reset_defaults"))
        self.reset_defaults.setToolTip(t("plots.reset_defaults_tip"))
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
            self.alignment_method,
            [
                ("auto", t("plots.align_auto")),
                ("rows", t("plots.align_rows")),
                ("linear", t("plots.align_linear")),
                ("hold", t("plots.align_hold")),
                ("nearest", t("plots.align_nearest")),
            ],
        )
        self._fill_options(
            self.x_mode_combo,
            [
                ("time", t("plots.x_mode_time")),
                ("absolute", t("plots.x_mode_absolute")),
                ("series", t("plots.x_mode_series")),
            ],
        )
        self.max_gap_ms.setSpecialValueText(t("plots.max_gap_auto"))
        self.max_row_skew_ms.setSpecialValueText(t("plots.skew_off"))
        self.max_gap_ms.setToolTip(t("plots.max_gap_tip"))
        self.max_row_skew_ms.setToolTip(t("plots.max_row_skew_tip"))
        self.alignment_method.setToolTip(t("plots.alignment_method_tip"))
        self.apply_binding_button.setText(t("plots.apply_binding"))
        self.apply_binding_button.setToolTip(t("plots.apply_binding_tip"))
        for w, key in (
            (self.alignment_method, "plots.lbl_alignment_method"),
            (self.max_gap_ms, "plots.lbl_max_gap_ms"),
            (self.max_row_skew_ms, "plots.lbl_max_row_skew_ms"),
            (self.show_skew_markers, "plots.lbl_show_skew_markers"),
            (self.show_dropped_count, "plots.lbl_show_dropped_count"),
            (self.same_record_step_check, "plots.lbl_same_record_step"),
            (self.x_mode_combo, "plots.lbl_x_mode"),
            (self.role_combo, "plots.lbl_role"),
            (self.x_series_combo, "plots.lbl_x_series"),
            (self.y_series_combo, "plots.lbl_y_series"),
            (self.apply_binding_button, "plots.apply_binding"),
        ):
            w.setAccessibleName(t(key))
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
        self.template_save_file_button.setText(t("plots.template_save_file"))
        self.template_load_file_button.setText(t("plots.template_load_file"))
        self.second_y_check.setToolTip(t("plots.second_y_button"))
        self.template_load_button.setToolTip(
            "" if self.template_combo.count() else t("plots.no_templates_reason")
        )
        if self.last_issues:
            self.show_issues(self.last_issues)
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
            self.curve_smoothing,
        ):
            w.setEnabled(enabled)
        if curve is None:
            return
        self.curve_visible.setChecked(curve.visible)
        self.curve_end_label.setChecked(curve.end_label)
        self.curve_smoothing.setChecked(curve.smoothing)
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
        self._sync_axis_controls_visibility()
        self.commit_now()

    def _on_spin_signal(self, merge_key: str, *_args: object) -> None:
        if self._loading:
            return
        self._sync_axis_controls_visibility()
        self.commit_now(merge_key=merge_key)

    def _on_spin_curve_signal(self, *_args: object) -> None:
        if self._loading:
            return
        self._on_curve_signal(merge_key="curve_width")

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

    def _on_curve_signal(self, *_args: object, merge_key: str | None = None) -> None:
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
                c["smoothing"] = self.curve_smoothing.isChecked()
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
        self._commit_tree(d, merge_key)

    def _collect_simple(self, d: dict[str, Any]) -> None:
        d["title_text"] = self.title_edit.text()
        d["title_visible"] = self.title_visible.isChecked()
        d["x"]["title"] = self.x_title.text()
        d["x"]["unit"] = self.x_unit.text()
        d["x"]["scale"] = _combo_data(self.x_scale)
        d["x"]["range_mode"] = _combo_data(self.x_range_mode)
        d["x"]["min_value"] = float(self.x_min_value.value())
        d["x"]["max_value"] = float(self.x_max_value.value())
        d["x"]["follow_seconds"] = float(self.x_follow_seconds.value())
        d["left_y"]["title"] = self.y_title.text()
        d["left_y"]["unit"] = self.y_unit.text()
        d["left_y"]["scale"] = _combo_data(self.y_scale)
        d["left_y"]["range_mode"] = _combo_data(self.y_range_mode)
        d["left_y"]["min_value"] = float(self.y_min_value.value())
        d["left_y"]["max_value"] = float(self.y_max_value.value())
        d["left_y"]["follow_seconds"] = float(self.y_follow_seconds.value())
        d["right_y"]["title"] = self.right_y_title.text()
        d["right_y"]["unit"] = self.right_y_unit.text()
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
        d["alignment_method"] = _combo_data(self.alignment_method)
        d["max_gap_ms"] = float(self.max_gap_ms.value()) if self.max_gap_ms.value() > 0 else None
        d["max_row_skew_ms"] = (
            float(self.max_row_skew_ms.value()) if self.max_row_skew_ms.value() > 0 else None
        )
        d["show_skew_markers"] = self.show_skew_markers.isChecked()
        d["show_dropped_count"] = self.show_dropped_count.isChecked()
        d["same_record_step"] = self.same_record_step_check.isChecked()
        d["x_mode"] = _combo_data(self.x_mode_combo)
        d["x_series"] = _combo_data(self.x_series_combo)
        d["role"] = _combo_data(self.role_combo)

    def _commit_tree(self, d: dict[str, Any], merge_key: str | None = None) -> None:
        try:
            new = PlotSettings.from_dict(d)
        except PlotSettingsError as exc:
            self.show_issues(exc.issues)
            return
        self.show_issues(())
        if new != self._settings:
            self._on_commit(new, merge_key)

    def _on_template_selected(self, text: str) -> None:
        if not self._loading and text and text != self.template_name_edit.text():
            self.template_name_edit.setText(text)
