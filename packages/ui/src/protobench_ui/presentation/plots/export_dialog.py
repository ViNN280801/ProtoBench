"""Modal adaptive plot/run export dialog per approved W31 delta (W34).

Three segments per Q-XLSX-DLG-2: Image, Data (format selector CSV / XLSX inside;
CSV delimiter and BOM shown only for CSV) and Plot template (wired to W32 template
save/export flow). Segment 2 label is localized from ``plots.export_data_tab``.
Q-XLSX-DLG-1: workbook has one data sheet named after layout (``rows`` default) plus
``meta``. Q-XLSX-DLG-3: standalone ``.xlsx`` writes NO sidecar ``run.json``.

All user-visible strings come from ``ctx.t`` (including every button label and
message box), settings persistence uses only ``ctx.settings`` facade and happens on
successful export (so Escape / Cancel has zero side effects). Data exports run on
``ExportThread`` off the GUI thread with progress, Cancel and open-folder action.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

import shiboken6

from PySide6.QtCore import QLocale, QUrl, Qt, Signal
from PySide6.QtGui import QCloseEvent, QDesktopServices, QResizeEvent
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from protobench_ui.application.export_common import (
    DELIMITER_CHARS,
    IMAGE_FORMATS,
    ExportCancelledError,
    ExportOptions,
    ExportSummary,
    LAYOUTS,
)
from protobench_ui.application.export_image import (
    DPI_PRESETS,
    MAX_SIDE,
    MAX_PIXELS,
    MAX_WIDTH_MM,
    MIB,
    MM_PER_INCH,
    PDF_DPI,
    SCREEN_DPI,
    Estimate,
    ImagePlan,
    Resources,
)
from protobench_ui.application.export_layouts import (
    PlotSeriesSource,
    default_max_gap_for_samples,
    ordered_series_ids,
    samples_from_journal_rows,
    samples_from_plot_points,
)
from protobench_ui.application.export_xlsx import (
    export_plot_data,
    export_run_bundle,
    export_run_data,
)
from protobench_storage.recovery import read_journal
from protobench_ui.application.settings import app_keys
from protobench_storage.journal import JOURNAL_FILENAME
from protobench_ui.presentation.context import UiContext
from protobench_ui.presentation.plots.export_snapshot import plot_size, plotted_points
from protobench_ui.presentation.plots.export_render import (
    ImageJob,
    available_memory,
    capture_plot,
    save_snapshot,
    ExportThread,
    render_plot_image,
    stop_threads,
)

_METHOD_ITEMS: tuple[tuple[str, str], ...] = (
    ("auto", "plots.export_method_auto"),
    ("rows", "plots.export_method_rows"),
    ("linear", "plots.export_method_linear"),
    ("hold", "plots.export_method_hold"),
    ("nearest", "plots.export_method_nearest"),
)
_DELIM_ITEMS: tuple[tuple[str, str], ...] = (
    ("comma", "plots.export_delim_comma"),
    ("semicolon", "plots.export_delim_semicolon"),
    ("tab", "plots.export_delim_tab"),
)
_IMAGE_FORMATS: tuple[str, ...] = ("PNG", "SVG", "PDF")
_DATA_FORMAT_ITEMS: tuple[tuple[str, str], ...] = (("CSV", "csv"), ("XLSX", "xlsx"))
_BG_ITEMS: tuple[tuple[str, str], ...] = (
    ("plots.bg_print", "print"),
    ("plots.bg_screen", "screen"),
)
_IMAGE_FILTER_KEYS: dict[str, str] = {
    "png": "plots.export_filter_png",
    "svg": "plots.export_filter_svg",
    "pdf": "plots.export_filter_pdf",
}


class _ImageHint(QLabel):
    """Reserve all wrapped lines in the stacked form, including warnings."""

    def describe(self, text: str) -> None:
        self.setText(text)
        if self.isVisible():
            self._fit()

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        self._fit()

    def _fit(self) -> None:
        self.setMinimumHeight(max(0, self.heightForWidth(self.width())))


class ExportDialog(QDialog):
    """Modal export dialog reused for plot export and run-journal export preset."""

    export_completed = Signal(object)
    export_failed = Signal(str)
    export_cancelled = Signal()

    def __init__(
        self,
        ctx: UiContext,
        *,
        plot_area: Any = None,
        plot_item: Any = None,
        plot_source: PlotSeriesSource | None = None,
        source_preset: str = "plot",
        run_dir: Path | str | None = None,
        data_root: Path | str | None = None,
        initial_segment: str | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._ctx = ctx
        self.plot_area = plot_area
        self.plot_item = plot_item
        self.plot_source = plot_source
        self.source_preset = source_preset
        self.run_dir = Path(run_dir) if run_dir is not None else None
        self.data_root = Path(data_root) if data_root is not None else None
        self.target_path_override: Path | None = None
        self.last_summary: ExportSummary | None = None
        self.last_error = ""
        self.was_cancelled = False
        self._cancel_requested = False
        self._job_active = False
        self.worker: ExportThread | None = None
        self._workers: list[ExportThread] = []
        self._worker_areas: dict[ExportThread, Any] = {}
        self._image_job: ImageJob | None = None
        self.warning_box: QMessageBox | None = None
        self._cleaned = False
        self._gap_user_edited = False
        self._syncing_gap = False
        self._progress_pct = 0
        self.progress_events: list[tuple[int, int]] = []
        self._default_gap_ms = 3000.0
        self._run_series_ids: list[str] = []
        self._run_id = "run"

        self.setModal(True)
        self.setWindowModality(Qt.WindowModality.ApplicationModal)

        self._build_ui()
        self._load_source_defaults()
        self._load_settings()

        self._unsub: Callable[[], None] | None = ctx.translator.subscribe(
            self._on_translator_changed
        )
        self.retranslate()

        seg = initial_segment or ("data" if source_preset == "run" else "image")
        self.set_segment(seg)
        self.resize(
            max(self.sizeHint().width(), self.fontMetrics().averageCharWidth() * 78),
            self.sizeHint().height(),
        )
        self.finished.connect(self.cleanup)
        self.finished.connect(self.deleteLater)

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        self._labels: dict[str, QLabel] = {}
        self._label_keys: dict[str, str] = {}

        seg_form = QFormLayout()
        self.seg_container = QWidget(self)
        seg_row = QHBoxLayout(self.seg_container)
        self.seg_image_btn = QPushButton(self.seg_container)
        self.seg_data_btn = QPushButton(self.seg_container)
        self.seg_template_btn = QPushButton(self.seg_container)
        self.segment_buttons: dict[str, QPushButton] = {
            "image": self.seg_image_btn,
            "data": self.seg_data_btn,
            "template": self.seg_template_btn,
        }
        self.seg_image_btn.setObjectName("export_seg_image")
        self.seg_data_btn.setObjectName("export_seg_data")
        self.seg_template_btn.setObjectName("export_seg_template")
        for key, btn in self.segment_buttons.items():
            btn.setCheckable(True)
            btn.setAutoExclusive(True)
            btn.setAccessibleName(key)
            seg_row.addWidget(btn)
        self._label_keys["seg_what"] = "plots.export_what_label"
        self._labels["seg_what"] = QLabel(self)
        seg_form.addRow(self._labels["seg_what"], self.seg_container)
        root.addLayout(seg_form)

        self.stack = QStackedWidget(self)
        self.image_page = self._build_image_page()
        self.data_page = self._build_data_page()
        self.template_page = self._build_template_page()
        self.stack.addWidget(self.image_page)
        self.stack.addWidget(self.data_page)
        self.stack.addWidget(self.template_page)
        root.addWidget(self.stack)

        self.progress_widget = QWidget(self)
        prog_layout = QVBoxLayout(self.progress_widget)
        self.progress_bar = QProgressBar(self.progress_widget)
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(0)
        prog_row = QHBoxLayout()
        self.progress_label = QLabel(self.progress_widget)
        self.cancel_job_btn = QPushButton(self.progress_widget)
        self.cancel_job_btn.setObjectName("export_cancel_job")
        prog_row.addWidget(self.progress_label, 1)
        prog_row.addWidget(self.cancel_job_btn)
        prog_layout.addWidget(self.progress_bar)
        prog_layout.addLayout(prog_row)
        self.progress_widget.setVisible(False)
        root.addWidget(self.progress_widget)

        status_row = QHBoxLayout()
        self.status_label = QLabel(self)
        self.status_label.setObjectName("export_status_label")
        self.status_label.setWordWrap(True)
        self.status_label.setTextFormat(Qt.TextFormat.PlainText)
        self.open_folder_btn = QPushButton(self)
        self.open_folder_btn.setObjectName("export_open_folder")
        self.open_folder_btn.setVisible(False)
        status_row.addWidget(self.status_label, 1)
        status_row.addWidget(self.open_folder_btn)
        root.addLayout(status_row)

        footer = QHBoxLayout()
        footer.addStretch(1)
        self.export_button = QPushButton(self)
        self.export_button.setObjectName("export_submit")
        self.export_button.setDefault(True)
        self.export_button.setProperty("primary", True)
        self.cancel_button = QPushButton(self)
        self.cancel_button.setObjectName("export_cancel")
        footer.addWidget(self.export_button)
        footer.addWidget(self.cancel_button)
        root.addLayout(footer)

        self.seg_image_btn.clicked.connect(lambda: self.set_segment("image"))
        self.seg_data_btn.clicked.connect(lambda: self.set_segment("data"))
        self.seg_template_btn.clicked.connect(lambda: self.set_segment("template"))
        self.data_format_combo.currentIndexChanged.connect(self._sync_data_controls)
        self.layout_name_combo.currentIndexChanged.connect(self._sync_data_controls)
        self.base_series_combo.currentIndexChanged.connect(self._sync_default_gap)
        self.method_combo.currentIndexChanged.connect(self._sync_default_gap)
        self.max_gap_spin.valueChanged.connect(self._on_max_gap_changed)
        self.export_button.clicked.connect(self.start_export)
        self.cancel_button.clicked.connect(self._on_cancel_button)
        self.cancel_job_btn.clicked.connect(self.cancel_worker)
        self.template_save_btn.clicked.connect(self._save_template_library)
        self.open_folder_btn.clicked.connect(self._open_result_folder)

    def _add_form_row(
        self, form: QFormLayout, label_id: str, toml_key: str, widget: QWidget
    ) -> None:
        lbl = QLabel(self)
        self._labels[label_id] = lbl
        self._label_keys[label_id] = toml_key
        form.addRow(lbl, widget)

    def _build_image_page(self) -> QWidget:
        page = QWidget(self)
        form = QFormLayout(page)
        self.image_format_combo = QComboBox(page)
        self.image_format_combo.setObjectName("export_image_format")
        names = [f for f in _IMAGE_FORMATS]
        self.image_format_combo.addItems(names)
        for idx, name in enumerate(names):
            self.image_format_combo.setItemData(idx, name.lower())
        self.bg_combo = QComboBox(page)
        self.bg_combo.setObjectName("export_image_bg")
        for label_key, token in _BG_ITEMS:
            self.bg_combo.addItem(self._ctx.t(label_key), token)
        self._add_form_row(form, "img_fmt", "plots.export_format_label", self.image_format_combo)
        self._add_form_row(form, "img_bg", "plots.lbl_export_bg", self.bg_combo)
        self.image_form = form
        self._dpi = {"png": SCREEN_DPI, "pdf": PDF_DPI}
        self.dpi_combo = QComboBox(page)
        self.dpi_combo.setObjectName("export_image_dpi")
        for dpi in DPI_PRESETS:
            self.dpi_combo.addItem(self._ctx.t("plots.export_dpi_value", count=dpi), dpi)
        self._add_form_row(form, "img_dpi", "plots.export_dpi_label", self.dpi_combo)
        self.width_mm_spin = QDoubleSpinBox(page)
        self.width_mm_spin.setObjectName("export_png_width")
        self.width_mm_spin.setLocale(QLocale.c())
        self.width_mm_spin.setDecimals(2)
        self.width_mm_spin.setRange(0.01, MAX_WIDTH_MM)
        self._add_form_row(form, "img_mm", "plots.export_width_mm", self.width_mm_spin)
        self.image_hint = _ImageHint(page)
        self.image_hint.setWordWrap(True)
        self.image_hint.setTextFormat(Qt.TextFormat.PlainText)
        form.addRow(self.image_hint)
        self.image_reset_btn = QPushButton(page)
        self.image_reset_btn.setObjectName("export_image_reset")
        form.addRow(self.image_reset_btn)
        self.image_reset_btn.clicked.connect(self._reset_image)
        self.image_format_combo.currentIndexChanged.connect(self._sync_image_controls)
        self.dpi_combo.currentIndexChanged.connect(self._change_dpi)
        self.width_mm_spin.valueChanged.connect(self._preview_image)
        return page

    @property
    def image_format(self) -> str:
        return str(self.image_format_combo.currentData() or "png")

    def _original_mm(self) -> float:
        return round(plot_size(self.plot_item)[0] * MM_PER_INCH / SCREEN_DPI, 2)

    def _reset_image(self) -> None:
        self._dpi = {"png": SCREEN_DPI, "pdf": PDF_DPI}
        self.image_format_combo.setCurrentIndex(0)
        self.bg_combo.setCurrentIndex(0)
        self.width_mm_spin.setValue(self._original_mm())
        self._sync_image_controls()

    def _change_dpi(self) -> None:
        if self.image_format in self._dpi:
            self._dpi[self.image_format] = int(self.dpi_combo.currentData())
            self._preview_image()

    def _sync_image_controls(self) -> None:
        if self.was_cancelled:
            self.status_label.clear()
        fmt = self.image_format
        self.image_form.setRowVisible(self.dpi_combo, fmt != "svg")
        self.image_form.setRowVisible(self.width_mm_spin, fmt == "png")
        if fmt in self._dpi:
            self.dpi_combo.setCurrentIndex(self.dpi_combo.findData(self._dpi[fmt]))
        self._preview_image()

    def _image_plan(self) -> ImagePlan:
        if self.image_format == "pdf":
            return ImagePlan(self._dpi["pdf"])
        return ImagePlan.png(
            *plot_size(self.plot_item), self._dpi["png"], self.width_mm_spin.value()
        )

    def _size_label(self, plan: ImagePlan) -> str:
        t = self._ctx.t
        if plan.pixels is None:
            return t("plots.export_pdf_info")
        width, height = plan.pixels
        return t(
            "plots.export_png_size",
            width=width,
            height=height,
            w=f"{plan.width_mm:.2f}",
            h=f"{height * MM_PER_INCH / plan.dpi:.2f}",
        )

    def _amount(self, value: int | None, upper: int | None = None) -> str:
        if value is None:
            return self._ctx.t("plots.export_unknown")
        unit, key = 1024, "plots.export_kib"
        if value >= 1024 * MIB:
            unit, key = 1024 * MIB, "plots.export_gib"
        elif value >= MIB or (upper is not None and upper >= 2 * MIB):
            unit, key = MIB, "plots.export_mib"
        digits = 2 if value < unit else 1
        text = f"{value / unit:.{digits}f}"
        if upper is not None:
            text += f" - {upper / unit:.{digits}f}"
        return self._ctx.t(key, value=text)

    def _estimate_text(self, cost: Estimate) -> str:
        return self._ctx.t(
            "plots.export_estimate",
            file=self._amount(*cost.file),
            memory=self._amount(*cost.memory),
            seconds=f"≈ {cost.seconds[0]:.2f} - {cost.seconds[1]:.1f}"
            if cost.seconds[0] >= 0.01
            else f"< {cost.seconds[1]:.1f}",
        )

    def _preview_image(self) -> None:
        if self.image_format == "svg":
            width, height = plot_size(self.plot_item)
            text = self._ctx.t("plots.export_svg_size", width=width, height=height)
        else:
            plan = self._image_plan()
            if not plan.fits:
                text = self._ctx.t(
                    "plots.export_too_large", side=MAX_SIDE, mp=MAX_PIXELS // 1_000_000
                )
            else:
                points = plotted_points(self.plot_item)
                text = self._size_label(plan) + "\n" + self._estimate_text(plan.estimate(points))
                if plan.needs_confirmation(points):
                    text += "\n" + self._ctx.t("plots.export_heavy_hint")
        self.image_hint.describe(text)

    def _build_data_page(self) -> QWidget:
        page = QWidget(self)
        form = QFormLayout(page)
        self.data_format_combo = QComboBox(page)
        self.data_format_combo.setObjectName("export_data_format")
        for label, token in _DATA_FORMAT_ITEMS:
            self.data_format_combo.addItem(label, token)
        self._add_form_row(
            form, "data_fmt", "plots.export_data_format_label", self.data_format_combo
        )

        self.csv_dialect_widget = QWidget(page)
        csv_form = QFormLayout(self.csv_dialect_widget)
        self.delimiter_combo = QComboBox(self.csv_dialect_widget)
        self.delimiter_combo.setObjectName("export_delimiter")
        for token, key in _DELIM_ITEMS:
            self.delimiter_combo.addItem(self._ctx.t(key), token)
        self.bom_check = QCheckBox(self._ctx.t("plots.export_bom"), self.csv_dialect_widget)
        self.bom_check.setObjectName("export_bom")
        self._add_form_row(csv_form, "delim", "plots.export_delimiter_label", self.delimiter_combo)
        csv_form.addRow(self.bom_check)
        form.addRow(self.csv_dialect_widget)

        self.layout_name_combo = QComboBox(page)
        self.layout_name_combo.setObjectName("export_layout")
        for layout_id in LAYOUTS:
            self.layout_name_combo.addItem(layout_id, layout_id)
        self._add_form_row(form, "layout", "plots.export_layout_label", self.layout_name_combo)

        self.value_times_check = QCheckBox(self._ctx.t("plots.export_value_times"), page)
        self.value_times_check.setObjectName("export_value_times")
        form.addRow(self.value_times_check)

        self.aligned_widget = QWidget(page)
        align_form = QFormLayout(self.aligned_widget)
        self.base_series_combo = QComboBox(self.aligned_widget)
        self.base_series_combo.setObjectName("export_base_series")
        self.method_combo = QComboBox(self.aligned_widget)
        self.method_combo.setObjectName("export_align_method")
        for value, key in _METHOD_ITEMS:
            self.method_combo.addItem(self._ctx.t(key), value)
        self.max_gap_spin = QDoubleSpinBox(self.aligned_widget)
        self.max_gap_spin.setObjectName("export_max_gap_ms")
        self.max_gap_spin.setLocale(QLocale.c())
        self.max_gap_spin.setRange(0.0, 1_000_000_000.0)
        self.max_gap_spin.setDecimals(3)
        self.max_gap_spin.setValue(self._default_gap_ms)
        self._add_form_row(
            align_form, "base_series", "plots.export_base_series_label", self.base_series_combo
        )
        self._add_form_row(align_form, "method", "plots.export_method_label", self.method_combo)
        self._add_form_row(align_form, "max_gap", "plots.export_max_gap_label", self.max_gap_spin)
        form.addRow(self.aligned_widget)

        self.bundle_check = QCheckBox(self._ctx.t("plots.export_folder_bundle"), page)
        self.bundle_check.setObjectName("export_folder_bundle")
        self.bundle_check.setVisible(self.source_preset == "run")
        form.addRow(self.bundle_check)

        hint = QLabel(self._ctx.t("plots.export_csv_hint"), page)
        hint.setWordWrap(True)
        self._csv_hint = hint
        form.addRow(hint)
        return page

    def _build_template_page(self) -> QWidget:
        page = QWidget(self)
        form = QFormLayout(page)
        self.template_name_edit = QLineEdit(page)
        self.template_name_edit.setObjectName("export_template_name")
        self._add_form_row(
            form, "tpl_name", "plots.export_template_name_label", self.template_name_edit
        )
        self.template_save_btn = QPushButton(page)
        self.template_save_btn.setObjectName("export_template_save_library")
        self.template_save_btn.setEnabled(self.plot_area is not None)
        form.addRow(self.template_save_btn)
        self.template_status_label = QLabel(page)
        self.template_status_label.setWordWrap(True)
        form.addRow(self.template_status_label)
        return page

    def _load_source_defaults(self) -> None:
        series_ids: list[str] = []
        default_base = ""
        gap = 3000.0
        if self.run_dir is not None:
            res = read_journal(self.run_dir / JOURNAL_FILENAME)
            if res.header is not None:
                rows = res.rows()
                self._run_series_ids = ordered_series_ids(res.header, rows)
                self._run_id = res.header.run_id
                series_ids = list(self._run_series_ids)
                if series_ids:
                    default_base = series_ids[0]
                    samples = {
                        sid: samples_from_journal_rows(rows, sid, res.header.t0_mono_ns)
                        for sid in series_ids
                    }
                    gap = default_max_gap_for_samples(samples, series_ids, default_base)
        elif self.plot_source is not None:
            series_ids = self.plot_source.ordered_ids()
            if self.plot_area is not None:
                curves = self.plot_area.settings.curves
                if curves and curves[0].id in series_ids:
                    default_base = curves[0].id
            default_base = default_base or (series_ids[0] if series_ids else "")
            samples = {
                sid: samples_from_plot_points(self.plot_source.series.get(sid, ()))
                for sid in series_ids
            }
            if series_ids:
                gap = default_max_gap_for_samples(samples, series_ids, default_base)
        self._series_ids = series_ids
        self.base_series_combo.clear()
        for sid in series_ids:
            self.base_series_combo.addItem(sid, sid)
        idx = self.base_series_combo.findData(default_base)
        self.base_series_combo.setCurrentIndex(max(0, idx))
        self._set_gap_value(gap)
        self._default_gap_ms = gap
        if self.plot_area is not None:
            model = self.plot_area.settings
            self.template_name_edit.setText(model.name or "")

    def _load_settings(self) -> None:
        s = self._ctx.settings
        for combo, key in (
            (self.data_format_combo, app_keys.EXPORT_FORMAT),
            (self.layout_name_combo, app_keys.EXPORT_LAYOUT),
            (self.delimiter_combo, app_keys.EXPORT_DELIMITER),
            (self.method_combo, app_keys.EXPORT_ALIGN_METHOD),
        ):
            value = s.get(key)
            idx = combo.findData(value)
            if idx >= 0:
                combo.setCurrentIndex(idx)
        self._dpi = {"png": s.get(app_keys.EXPORT_PNG_DPI), "pdf": s.get(app_keys.EXPORT_PDF_DPI)}
        self.width_mm_spin.setValue(s.get(app_keys.EXPORT_PNG_MM) or self._original_mm())
        img_fmt = s.get(app_keys.EXPORT_IMAGE_FORMAT)
        img_idx = self.image_format_combo.findData(img_fmt)
        if img_idx >= 0:
            self.image_format_combo.setCurrentIndex(img_idx)
        self._sync_image_controls()
        bg = s.get(app_keys.EXPORT_IMAGE_BG)
        bg_idx = self.bg_combo.findData(bg)
        if bg_idx >= 0:
            self.bg_combo.setCurrentIndex(bg_idx)
        self.bom_check.setChecked(s.get(app_keys.EXPORT_BOM))
        self.value_times_check.setChecked(s.get(app_keys.EXPORT_VALUE_TIMES))
        saved_base = s.get(app_keys.EXPORT_BASE_SERIES)
        if saved_base and self.base_series_combo.findData(saved_base) >= 0:
            self.base_series_combo.setCurrentIndex(self.base_series_combo.findData(saved_base))
        self._sync_data_controls()
        self._sync_default_gap()

    def persist_settings(self) -> None:
        """Persist current selections through the typed settings facade."""
        s = self._ctx.settings
        s.set(app_keys.EXPORT_FORMAT, self.data_format)
        s.set(app_keys.EXPORT_LAYOUT, self.layout_name)
        token = str(self.delimiter_combo.currentData() or "comma")
        if token not in DELIMITER_CHARS:
            token = "comma"
        s.set(app_keys.EXPORT_DELIMITER, token)
        s.set(app_keys.EXPORT_BOM, bool(self.bom_check.isChecked()))
        s.set(app_keys.EXPORT_VALUE_TIMES, bool(self.value_times_check.isChecked()))
        img_data = self.image_format_combo.currentData()
        s.set(app_keys.EXPORT_IMAGE_FORMAT, str(img_data or "png"))
        if self.current_segment == "image":
            s.set(app_keys.EXPORT_PNG_DPI, self._dpi["png"])
            s.set(app_keys.EXPORT_PDF_DPI, self._dpi["pdf"])
            mm = self.width_mm_spin.value()
            s.set(app_keys.EXPORT_PNG_MM, 0.0 if mm == self._original_mm() else mm)
        s.set(app_keys.EXPORT_IMAGE_BG, str(self.bg_combo.currentData() or "print"))
        s.set(app_keys.EXPORT_ALIGN_METHOD, str(self.method_combo.currentData() or "auto"))
        base_data = self.base_series_combo.currentData()
        s.set(app_keys.EXPORT_BASE_SERIES, str(base_data or ""))

    def persist_folder(self, folder: Path) -> None:
        self._ctx.settings.set(app_keys.EXPORT_LAST_FOLDER, str(folder))

    @property
    def data_format(self) -> str:
        return str(self.data_format_combo.currentData() or "csv")

    @property
    def layout_name(self) -> str:
        return str(self.layout_name_combo.currentData() or "rows")

    @property
    def current_segment(self) -> str:
        for idx, key in enumerate(("image", "data", "template")):
            if self.stack.currentIndex() == idx:
                return key
        return "image"

    def set_segment(self, segment: str) -> None:
        mapping = {"image": 0, "data": 1, "template": 2}
        if segment not in mapping:
            raise ValueError("unknown export segment")
        idx = mapping[segment]
        self.stack.setCurrentIndex(idx)
        for key, btn in self.segment_buttons.items():
            btn.blockSignals(True)
            btn.setChecked(key == segment)
            btn.blockSignals(False)

    def _on_cancel_button(self) -> None:
        if self.worker is not None and self.worker.isRunning():
            self.cancel_worker()
        else:
            self.reject()

    def _sync_data_controls(self, *_args: object) -> None:
        is_csv = self.data_format == "csv"
        self.csv_dialect_widget.setVisible(is_csv)
        self.csv_dialect_widget.setEnabled(is_csv)
        is_rows = self.layout_name == "rows"
        self.value_times_check.setEnabled(is_rows)
        self.aligned_widget.setVisible(self.layout_name == "aligned")
        self.aligned_widget.setEnabled(self.layout_name == "aligned")

    def _set_gap_value(self, value: float) -> None:
        self._syncing_gap = True
        try:
            self.max_gap_spin.setValue(value)
        finally:
            self._syncing_gap = False

    def _on_max_gap_changed(self, _value: float) -> None:
        if not self._syncing_gap:
            self._gap_user_edited = True

    def _sync_default_gap(self, *_args: object) -> None:
        method = str(self.method_combo.currentData() or "auto")
        if method == "auto" and not self._gap_user_edited and self._default_gap_ms > 0:
            self._set_gap_value(self._default_gap_ms)

    def _on_translator_changed(self, _lang: str) -> None:
        if not self._cleaned and shiboken6.isValid(self):
            self.retranslate()

    def retranslate(self) -> None:
        t = self._ctx.t
        self.setWindowTitle(t("plots.export_dialog_title"))
        for label_id, lbl in self._labels.items():
            lbl.setText(t(self._label_keys[label_id]))
        self.segment_buttons["image"].setText(t("plots.export_image_tab"))
        self.segment_buttons["data"].setText(t("plots.export_data_tab"))
        self.segment_buttons["template"].setText(t("plots.export_template_tab"))
        self.image_format_combo.setAccessibleName(t("plots.export_format_label"))
        for i, dpi in enumerate(DPI_PRESETS):
            self.dpi_combo.setItemText(i, t("plots.export_dpi_value", count=dpi))
        self.dpi_combo.setAccessibleName(t("plots.export_dpi_label"))
        self.width_mm_spin.setAccessibleName(t("plots.export_width_mm"))
        self.image_reset_btn.setText(t("common.reset_defaults"))
        self.image_reset_btn.setAccessibleName(t("plots.export_reset_tip"))
        self.image_reset_btn.setToolTip(t("plots.export_reset_tip"))
        self._preview_image()
        self._translate_warning()
        self.bg_combo.setItemText(0, t("plots.bg_print"))
        self.bg_combo.setItemText(1, t("plots.bg_screen"))
        self.bg_combo.setAccessibleName(t("plots.lbl_export_bg"))
        self.data_format_combo.setAccessibleName(t("plots.export_data_format_label"))
        for idx, (_tok, key) in enumerate(_DELIM_ITEMS):
            self.delimiter_combo.setItemText(idx, t(key))
        self.delimiter_combo.setAccessibleName(t("plots.export_delimiter_label"))
        self.bom_check.setText(t("plots.export_bom"))
        self.bom_check.setAccessibleName(t("plots.export_bom"))
        self.layout_name_combo.setAccessibleName(t("plots.export_layout_label"))
        self.value_times_check.setText(t("plots.export_value_times"))
        self.value_times_check.setAccessibleName(t("plots.export_value_times"))
        self.base_series_combo.setAccessibleName(t("plots.export_base_series_label"))
        for idx, (_val, key) in enumerate(_METHOD_ITEMS):
            self.method_combo.setItemText(idx, t(key))
        self.method_combo.setAccessibleName(t("plots.export_method_label"))
        self.max_gap_spin.setAccessibleName(t("plots.export_max_gap_label"))
        self.bundle_check.setText(t("plots.export_folder_bundle"))
        self.bundle_check.setAccessibleName(t("plots.export_folder_bundle"))
        self._csv_hint.setText(t("plots.export_csv_hint"))
        self.template_name_edit.setAccessibleName(t("plots.export_template_name_label"))
        self.template_save_btn.setText(t("plots.export_template_save_library"))
        self.template_save_btn.setAccessibleName(t("plots.export_template_save_library"))
        self.progress_bar.setAccessibleName(t("plots.export_dialog_title"))
        self.progress_label.setText(t("plots.export_progress", pct=self._progress_pct))
        self.cancel_job_btn.setText(t("plots.export_cancel"))
        self.cancel_job_btn.setAccessibleName(t("plots.export_cancel"))
        self.status_label.setAccessibleName(t("plots.export_status_label"))
        self.open_folder_btn.setText(t("plots.export_open_folder"))
        self.open_folder_btn.setAccessibleName(t("plots.export_open_folder"))
        self.export_button.setText(t("plots.export_submit"))
        self.export_button.setAccessibleName(t("plots.export_submit"))
        self.cancel_button.setText(t("plots.export_cancel"))
        self.cancel_button.setAccessibleName(t("plots.export_cancel"))

    def current_options(self) -> ExportOptions:
        delim_token = str(self.delimiter_combo.currentData() or "comma")
        delim_char = DELIMITER_CHARS.get(delim_token, ",")
        method = str(self.method_combo.currentData() or "auto")
        base = str(self.base_series_combo.currentData() or "")
        max_gap = float(self.max_gap_spin.value())
        return ExportOptions(
            layout=self.layout_name,
            delimiter=delim_char,
            bom=bool(self.bom_check.isChecked()),
            include_value_times=bool(self.value_times_check.isChecked()),
            base_series=base,
            method=method,
            max_gap_ms=max_gap if self.layout_name == "aligned" else None,
            folder_bundle=bool(self.bundle_check.isChecked()),
            include_xlsx=bool(self.bundle_check.isChecked()) and self.data_format == "xlsx",
        ).validated()

    def _default_basename(self) -> str:
        if self.source_preset == "run":
            raw = self._run_id
        elif self.plot_source is not None and self.plot_source.title:
            raw = self.plot_source.title
        else:
            raw = "plot"
        cleaned = "".join(ch if ch not in "/\\:\0" else "_" for ch in raw).strip()
        return cleaned or "plot"

    def _last_folder(self) -> Path:
        saved = self._ctx.settings.get(app_keys.EXPORT_LAST_FOLDER)
        if saved and Path(saved).is_dir():
            return Path(saved)
        if self.run_dir is not None:
            return self.run_dir.parent
        return Path.home()

    def _choose_file_target(self) -> Path | None:
        suffix = ".png"
        filter_key = "plots.export_filter_png"
        if self.current_segment == "data":
            suffix = ".csv" if self.data_format == "csv" else ".xlsx"
            filter_key = (
                "plots.export_filter_csv"
                if self.data_format == "csv"
                else "plots.export_filter_xlsx"
            )
        else:
            fmt = str(self.image_format_combo.currentData() or "png")
            suffix = f".{fmt}"
            filter_key = _IMAGE_FILTER_KEYS[fmt]
        if self.target_path_override is not None:
            p = Path(self.target_path_override)
            if p.suffix.lower() != suffix:
                p = p.with_name(p.name + suffix)
            return p
        title_key = (
            "plots.export_save_data_title"
            if self.current_segment == "data"
            else "plots.export_save_image_title"
        )
        default_path = str(self._last_folder() / f"{self._default_basename()}{suffix}")
        picked, _selected = QFileDialog.getSaveFileName(
            self, self._ctx.t(title_key), default_path, self._ctx.t(filter_key)
        )
        if not picked:
            return None
        p = Path(picked)
        if p.suffix.lower() != suffix:
            p = p.with_name(p.name + suffix)
        return p

    def start_export(self) -> None:
        if self._cleaned or not shiboken6.isValid(self):
            return
        if self._job_active or (self.worker is not None and self.worker.isRunning()):
            return
        self.last_error = ""
        self.was_cancelled = False
        self._cancel_requested = False
        self.status_label.setText("")
        if self.current_segment == "template":
            self._export_template_file()
            return
        if self.current_segment == "image":
            self._export_image()
            return
        self._start_data_export()

    def _export_image(self) -> None:
        if self.plot_item is None and self.plot_area is not None:
            canvases = self.plot_area.canvases
            if canvases:
                self.plot_item = canvases[0].plot_item
        if self.plot_item is None:
            self._fail_with(self._ctx.t("plots.no_plots_reason"))
            return
        fmt = self.image_format
        plan = None if fmt == "svg" else self._image_plan()
        if plan is not None and not plan.fits:
            self._preview_image()
            self._fail_with(self.image_hint.text())
            return
        target = self._choose_file_target()
        if target is None:
            return
        bg = str(self.bg_combo.currentData() or "print")
        try:
            if plan is None:
                summary = render_plot_image(self.plot_item, target, image_format=fmt, background=bg)
            else:
                points = plotted_points(self.plot_item)
                if (
                    plan.needs_confirmation(points)
                    or plan.pixel_count > 1_000_000
                    or points > 10_000
                ):
                    job = ImageJob(target, plan, points)
                    job.checked.connect(self._on_image_checked, Qt.ConnectionType.QueuedConnection)
                    self._image_job = job
                    self.seg_container.setEnabled(False)
                    self.stack.setEnabled(False)
                    self.progress_bar.setRange(0, 0)
                    self._launch_job(job)
                    self.progress_label.setText(self._ctx.t("plots.export_checking"))
                    return
                if plan.estimate(points, Resources(memory=available_memory())).blocked:
                    self._fail_with(self._ctx.t("plots.export_need_memory"))
                    return
                summary = save_snapshot(capture_plot(self.plot_item, plan, bg), target)
        except Exception:
            self._fail_with(self._ctx.t("plots.export_image_failed"))
            return
        self._on_success(summary)

    def _resource_text(self, job: ImageJob) -> str:
        t = self._ctx.t
        free = job.resources
        cost = job.plan.estimate(job.points, free)
        cpu = t("plots.export_unknown") if free.cpu is None else f"{free.cpu:.1f}%"
        return "\n".join(
            (
                t("plots.export_dpi_value", count=job.plan.dpi),
                self._size_label(job.plan),
                self._estimate_text(cost),
                t(
                    "plots.export_available",
                    memory=self._amount(free.memory),
                    disk=self._amount(free.disk),
                    cpu=t("plots.export_cpu", value=cpu),
                ),
                t("plots.export_approximate"),
            )
        )

    def _on_image_checked(self, job: ImageJob) -> None:
        if self._cleaned or self._cancel_requested or self._image_job is not job:
            job.resolve()
            return
        problem = job.plan.estimate(job.points, job.resources).blocked
        if problem:
            job.resolve(
                error_key={
                    "disk": "plots.export_need_disk",
                    "memory": "plots.export_need_memory",
                    "unknown_memory": "plots.export_no_memory",
                }[problem]
            )
            return
        if not job.plan.needs_confirmation(job.points):
            self._capture_image(job)
            return
        box = QMessageBox(self)
        box.setObjectName("export_warning")
        box.setIcon(QMessageBox.Icon.Warning)
        box.setTextFormat(Qt.TextFormat.PlainText)
        box.addButton(QMessageBox.StandardButton.Save)
        cancel = box.addButton(QMessageBox.StandardButton.Cancel)
        box.setDefaultButton(cancel)
        box.setEscapeButton(cancel)
        self.warning_box = box
        self._translate_warning()
        box.finished.connect(self._answered_warning)
        box.open()

    def _translate_warning(self) -> None:
        box = self.warning_box
        job = self._image_job
        if box is None or job is None:
            return
        t = self._ctx.t
        box.setWindowTitle(t("plots.export_heavy_title"))
        box.setText(t("plots.export_heavy_png" if job.plan.pixels else "plots.export_heavy_pdf"))
        box.setInformativeText(self._resource_text(job))
        box.button(QMessageBox.StandardButton.Save).setText(t("plots.export_submit"))
        box.button(QMessageBox.StandardButton.Cancel).setText(t("plots.export_cancel"))

    def _answered_warning(self, _result: int) -> None:
        box, job = self.warning_box, self._image_job
        self.warning_box = None
        if box is None:
            return
        accepted = box.clickedButton() is box.button(QMessageBox.StandardButton.Save)
        box.deleteLater()
        if job is not None and not self._cleaned and not self._cancel_requested:
            if accepted:
                self._capture_image(job)
            else:
                job.resolve()

    def _capture_image(self, job: ImageJob) -> None:
        try:
            # Live plots may grow during the CPU sample or while the user reads
            # the warning. Reject outdated consent and recheck small changes.
            points = plotted_points(self.plot_item)
            if (
                job.plan != self._image_plan()
                or points > job.points + max(1000, job.points // 10)
                or (
                    job.plan.needs_confirmation(points)
                    and not job.plan.needs_confirmation(job.points)
                )
                or job.plan.estimate(points, job.resources).blocked
            ):
                job.resolve(error_key="plots.export_resources_changed")
                return
            job.points = points
            self.progress_label.setText(self._ctx.t("plots.export_saving"))
            bg = str(self.bg_combo.currentData() or "print")
            job.resolve(capture_plot(self.plot_item, job.plan, bg))
        except Exception:
            job.resolve(error_key="plots.export_image_failed")

    def _export_template_file(self) -> None:
        if self.plot_area is None:
            self._fail_with(self._ctx.t("plots.export_failed_summary", error="no plot area"))
            return
        if self.target_path_override is not None:
            target = Path(self.target_path_override)
            if target.suffix.lower() != ".json":
                target = target.with_name(target.name + ".json")
        else:
            default_path = str(self._last_folder() / f"{self._default_basename()}.json")
            picked, _ = QFileDialog.getSaveFileName(
                self,
                self._ctx.t("plots.template_save_file_title"),
                default_path,
                self._ctx.t("plots.template_file_filter"),
            )
            if not picked:
                return
            target = Path(picked)
            if target.suffix.lower() != ".json":
                target = target.with_name(target.name + ".json")
        ok = bool(self.plot_area.save_template_to_file(target))
        if not ok:
            issues = getattr(self.plot_area, "last_issues", ())
            detail = self._ctx.issue_text(issues[0]) if issues else "template save failed"
            self._fail_with(detail)
            return
        self.persist_folder(target.parent)
        self.last_summary = ExportSummary(
            paths=(target,),
            folder=target.parent,
            format="template",
            rows_written=0,
        )
        self.status_label.setText(self._ctx.t("plots.export_done_template", path=str(target)))
        self.open_folder_btn.setVisible(True)
        self.export_completed.emit(self.last_summary)

    def _save_template_library(self) -> None:
        if self.plot_area is None:
            return
        name = self.template_name_edit.text().strip()
        result = self.plot_area.save_template_as(name)
        if result.ok:
            msg = self._ctx.t("plots.export_template_saved", name=name)
            self.template_status_label.setText(msg)
            self.status_label.setText(msg)
        else:
            issues = result.issues
            detail = self._ctx.issue_text(issues[0]) if issues else name
            self.template_status_label.setText(
                self._ctx.t("plots.export_failed_summary", error=detail)
            )

    def _start_data_export(self) -> None:
        opts = self.current_options()
        job = (
            self._make_bundle_job(opts)
            if opts.folder_bundle and self.run_dir is not None
            else self._make_single_job(opts)
        )
        if job is not None:
            self._launch_job(job)

    def _make_bundle_job(self, opts: ExportOptions) -> Callable[[Any, Any], ExportSummary] | None:
        run_ref = self.run_dir
        if run_ref is None:
            return None
        if self.target_path_override is not None:
            dest_dir_path = Path(self.target_path_override)
        else:
            folder_str = QFileDialog.getExistingDirectory(
                self,
                self._ctx.t("plots.export_choose_folder_title"),
                str(self._last_folder()),
            )
            if not folder_str:
                return None
            dest_dir_path = Path(folder_str)
        data_root = self.data_root

        def job(prog: Any, cancel: Any) -> ExportSummary:
            return export_run_bundle(
                run_ref,
                dest_dir=dest_dir_path,
                data_root=data_root,
                options=opts,
                progress=prog,
                cancel_check=cancel,
            )

        return job

    def _make_single_job(self, opts: ExportOptions) -> Callable[[Any, Any], ExportSummary] | None:
        run_source = self.run_dir
        if self.source_preset == "run" and run_source is not None:
            chosen_target = self._choose_file_target()
            if chosen_target is None:
                return None
            target: Path = chosen_target
            data_root = self.data_root
            fmt = self.data_format

            def run_job(prog: Any, cancel: Any) -> ExportSummary:
                return export_run_data(
                    target,
                    run_source,
                    format=fmt,
                    options=opts,
                    data_root=data_root,
                    progress=prog,
                    cancel_check=cancel,
                )

            return run_job

        explicit_source = self.plot_source is not None
        source = self.plot_source
        plot_area = self.plot_area
        has_canvases = bool(getattr(plot_area, "canvases", ()))
        if explicit_source:
            total_pts = sum(len(v) for v in source.series.values()) if source is not None else 0
            if source is None or total_pts == 0:
                self._fail_with(self._ctx.t("plots.no_plots_reason"))
                return None
            extra_kwargs: dict[str, Any] = {}
        else:
            if plot_area is None or not has_canvases:
                self._fail_with(self._ctx.t("plots.no_plots_reason"))
                return None
            extra_kwargs = {"allow_empty": True}

        chosen_target = self._choose_file_target()
        if chosen_target is None:
            return None
        target = chosen_target
        fmt = self.data_format

        def plot_job(prog: Any, cancel: Any) -> ExportSummary:
            # Materialize live plot buffers once, on the export worker thread.
            job_source = source
            if job_source is None:
                if cancel():
                    raise ExportCancelledError()
                job_source = plot_area.collect_plot_export_data()
            return export_plot_data(
                target,
                job_source,
                format=fmt,
                options=opts,
                progress=prog,
                cancel_check=cancel,
                **extra_kwargs,
            )

        return plot_job

    def _find_owner_area(self) -> Any | None:
        if self.plot_area is not None and hasattr(self.plot_area, "_active_export_threads"):
            return self.plot_area
        parent = self.parentWidget()
        while parent is not None:
            if hasattr(parent, "_active_export_threads"):
                return parent
            parent = parent.parentWidget()
        return None

    def _launch_job(self, job: Callable[[Any, Any], ExportSummary]) -> None:
        worker = ExportThread(job, None)
        self.worker = worker
        self._job_active = True
        self._cancel_requested = False
        self._workers.append(worker)
        area = self._find_owner_area()
        if area is not None:
            area._active_export_threads.add(worker)
            self._worker_areas[worker] = area
        worker.progress_changed.connect(self._on_progress)
        worker.succeeded.connect(self._on_success)
        worker.failed.connect(self._on_worker_failed)
        worker.cancelled.connect(self._on_worker_cancelled)
        worker.finished.connect(lambda w=worker: self._on_thread_finished(w))

        self.progress_widget.setVisible(True)
        self.open_folder_btn.setVisible(False)
        self.progress_events.clear()
        self.progress_bar.setValue(0)
        self._progress_pct = 0
        self.progress_label.setText(self._ctx.t("plots.export_progress", pct=0))
        self.export_button.setEnabled(False)
        self.cancel_button.setText(self._ctx.t("plots.export_cancel"))
        worker.start()

    def _disconnect_worker_ui_signals(self, worker: ExportThread) -> None:
        for signal, slot in (
            (worker.progress_changed, self._on_progress),
            (worker.succeeded, self._on_success),
            (worker.failed, self._on_worker_failed),
            (worker.cancelled, self._on_worker_cancelled),
        ):
            try:
                signal.disconnect(slot)
            except (RuntimeError, TypeError):
                pass

    def _on_thread_finished(self, worker: ExportThread) -> None:
        area = self._worker_areas.pop(worker, None)
        if area is not None:
            area._active_export_threads.discard(worker)
        self._workers[:] = [w for w in self._workers if w is not worker]
        if self.worker is worker:
            self.worker = None
            self._image_job = None
            self._job_active = False

    def _on_progress(self, done: int, total: int) -> None:
        if self._cleaned or self._cancel_requested or not shiboken6.isValid(self):
            return
        self.progress_events.append((int(done), int(total)))
        if self._image_job is not None:
            return
        pct = (
            min(99, int(done * 100 / total))
            if total > 0 and done < total
            else (100 if total > 0 and done >= total else 0)
        )
        self._progress_pct = pct
        self.progress_bar.setValue(pct)
        self.progress_label.setText(self._ctx.t("plots.export_progress", pct=pct))

    def _set_controls_idle(self) -> None:
        self.seg_container.setEnabled(True)
        self.stack.setEnabled(True)
        self.progress_bar.setRange(0, 100)
        self.export_button.setEnabled(True)
        self.progress_widget.setVisible(False)
        self.cancel_button.setText(self._ctx.t("plots.export_cancel"))

    def _on_success(self, summary: object) -> None:
        self._job_active = False
        if (
            self._cleaned
            or self._cancel_requested
            or self.was_cancelled
            or not shiboken6.isValid(self)
        ):
            return
        assert isinstance(summary, ExportSummary)
        self.last_summary = summary
        self.last_error = ""
        self._set_controls_idle()
        self.persist_settings()
        self.persist_folder(summary.folder)
        if summary.format == "template":
            text = self._ctx.t("plots.export_done_template", path=str(summary.paths[0]))
        elif summary.format in IMAGE_FORMATS:
            text = self._ctx.t("plots.export_done_image", path=str(summary.paths[0]))
        else:
            text = self._ctx.t(
                "plots.export_done_summary",
                rows=summary.rows_written,
                dropped=summary.dropped_samples,
            )
        self.status_label.setText(text)
        self.open_folder_btn.setVisible(True)
        self.export_completed.emit(summary)

    def _on_worker_failed(self, error: str) -> None:
        self._job_active = False
        if self._cleaned or self._cancel_requested or not shiboken6.isValid(self):
            return
        if self._image_job is not None:
            job = self._image_job
            if job.error_key:
                cost = job.plan.estimate(job.points, job.resources)
                error = self._ctx.t(job.error_key, disk=self._amount(cost.disk_required))
                self.image_hint.describe(self._resource_text(job))
            else:
                error = self._ctx.t("plots.export_image_failed")
        self._fail_with(error)

    def _fail_with(self, error: str) -> None:
        self._job_active = False
        if self._cleaned or not shiboken6.isValid(self):
            return
        self.last_error = self._ctx.t("plots.export_failed_summary", error=error)
        self._set_controls_idle()
        self.status_label.setText(self.last_error)
        self.open_folder_btn.setVisible(False)
        self.export_failed.emit(self.last_error)

    def _on_worker_cancelled(self) -> None:
        self._job_active = False
        self.was_cancelled = True
        self.last_error = ""
        if self._cleaned or not shiboken6.isValid(self):
            return
        self._set_controls_idle()
        self.status_label.setText(self._ctx.t("plots.export_cancelled"))
        self.export_cancelled.emit()

    def cancel_worker(self) -> None:
        self._cancel_requested = True
        for w in list(self._workers):
            if shiboken6.isValid(w) and w.isRunning():
                w.cancel()

    def _open_result_folder(self) -> None:
        if self.last_summary is not None:
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.last_summary.folder)))

    def cleanup(self) -> None:
        """Non-blocking close cleanup: request Cancel and detach UI signals.

        Running ``ExportThread`` objects stay strongly referenced in ``_workers``
        and in the owning area's active set until their real ``finished`` signal.
        """
        if self._cleaned:
            return
        self._cleaned = True
        for w in list(self._workers):
            if not shiboken6.isValid(w):
                continue
            if w.isRunning():
                self._cancel_requested = True
                w.cancel()
            self._disconnect_worker_ui_signals(w)
        stop_threads(self._workers, timeout_ms=0)
        if callable(self._unsub):
            self._unsub()
            self._unsub = None

    def reject(self) -> None:
        if self._job_active:
            self.cancel_worker()
        self.cleanup()
        super().reject()

    def closeEvent(self, event: QCloseEvent) -> None:
        self.cleanup()
        super().closeEvent(event)
