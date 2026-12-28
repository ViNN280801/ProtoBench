"""Step properties panel on the right side of UX61 with UX62/UX64 edit rules."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from functools import partial
from typing import Any

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QListWidget,
    QListWidgetItem,
    QCheckBox,
    QComboBox,
    QFormLayout,
    QLayout,
    QSizePolicy,
    QLabel,
    QLineEdit,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from protobench.application.experiment_editor import EditMode, ExperimentEditor
from protobench.domain.model.experiment import (
    FaultAction,
    IfStep,
    LogStep,
    LoopStep,
    OnError,
    ParallelStep,
    PromptStep,
    RecordStep,
    SendStep,
    SetStep,
    SettleStep,
    Step,
    WaitFrameStep,
    WaitStep,
)
from protobench.domain.model.experiment_preflight import MAX_RECORD_SERIES
from protobench.presentation.program_tab.labels import KIND_KEYS, ON_ERROR_KEYS, TFunc, blank_t

CommandNames = Callable[[str, str], tuple[str, ...]]
CommandIds = Callable[[str], tuple[str, ...]]


class StepPropertiesPanel(QWidget):
    """Shows and commits properties of the selected step, gated by editor mode."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("programs_properties_panel")
        self._t: TFunc = blank_t
        self._editor: ExperimentEditor | None = None
        self._step_id: str | None = None
        self._fixed_selected = False
        self._branch_selected = False
        self._loading = False
        self._on_changed: Callable[[], None] = _noop
        self._command_names: CommandNames = _empty_names
        self._command_ids: CommandIds = _empty_names
        self.command_labels: Callable[[str, bool], Mapping[str, str] | None] = lambda _, __: None
        self._row_labels: dict[str, QLabel] = {}
        self._unsub_mode: Callable[[], None] | None = None

        outer = QVBoxLayout(self)
        outer.setSizeConstraint(QLayout.SizeConstraint.SetMinimumSize)
        outer.setContentsMargins(0, 0, 0, 0)
        self.title_label = QLabel(self)
        self.title_label.setWordWrap(True)
        font = self.title_label.font()
        font.setBold(True)
        self.title_label.setFont(font)
        self.hint_label = QLabel(self)
        self.hint_label.setWordWrap(True)
        self.hint_label.setProperty("role", "muted")

        outer.addWidget(self.title_label)
        outer.addWidget(self.hint_label)

        self.form_host = QWidget(self)
        self.form_host.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Minimum)
        self.form = QFormLayout(self.form_host)
        self.form.setSizeConstraint(QLayout.SizeConstraint.SetMinimumSize)
        self.form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)
        self.form.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(self.form_host)

        policy_row = QWidget(self)
        self.policy_layout = QFormLayout(policy_row)
        self.policy_layout.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)
        self.policy_layout.setContentsMargins(0, 0, 0, 0)
        self.program_on_error = QComboBox(policy_row)
        self.program_on_error.setObjectName("programs_default_on_error")
        self.policy_label = QLabel(self)
        self.policy_label.setWordWrap(True)
        self.policy_layout.addRow(self.policy_label, self.program_on_error)
        outer.addWidget(policy_row)
        outer.addStretch(1)

        self.program_on_error.currentIndexChanged.connect(self._program_policy_changed)
        self.retranslate(blank_t)

    def bind(
        self,
        editor: ExperimentEditor,
        on_changed: Callable[[], None],
        *,
        command_names: CommandNames | None = None,
        command_ids: CommandIds | None = None,
    ) -> None:
        self._editor = editor
        self._on_changed = on_changed
        if command_names is not None:
            self._command_names = command_names
        if command_ids is not None:
            self._command_ids = command_ids
        if self._unsub_mode is not None:
            self._unsub_mode()
        self._unsub_mode = editor.on_mode_change(lambda _mode: self.refresh())

    def retranslate(self, t: TFunc) -> None:
        self._t = t
        self.policy_label.setText(t("programs.policy.label"))
        self.program_on_error.blockSignals(True)
        self.program_on_error.clear()
        self.program_on_error.addItem(t("programs.onerror.hold"), FaultAction.HOLD.value)
        self.program_on_error.addItem(t("programs.onerror.stop"), FaultAction.STOP.value)
        self.program_on_error.blockSignals(False)
        self.refresh()

    def show_step(self, step_id: str | None, *, fixed: bool = False, branch: bool = False) -> None:
        self._step_id = step_id
        self._fixed_selected = fixed and not branch
        self._branch_selected = branch
        self.refresh()

    def refresh(self) -> None:
        editor = self._editor
        t = self._t
        self._clear_form()
        self.widgets: dict[str, Any] = {}
        self.param_edits: dict[str, QLineEdit] = {}
        self._row_labels = {}
        if editor is None:
            self.title_label.setText(t("programs.props.title"))
            self.hint_label.setText(t("programs.props.hint"))
            self.program_on_error.setEnabled(False)
            return

        fault = editor.model.fault_policy
        self.program_on_error.blockSignals(True)
        self.program_on_error.setCurrentIndex(1 if fault.on_step_error is FaultAction.STOP else 0)
        self.program_on_error.blockSignals(False)
        self.program_on_error.setEnabled(editor.can_edit_structure())

        step = editor.find_step(self._step_id) if self._step_id else None
        self._loading = True
        try:
            if step is None:
                self.title_label.setText(
                    t("programs.cleanup.title")
                    if self._fixed_selected
                    else t("programs.props.title")
                )
                self.hint_label.setText(
                    t("programs.cleanup.fixed_note")
                    if self._fixed_selected
                    else t("programs.props.hint")
                )
            else:
                self.title_label.setText(t(KIND_KEYS[step.kind]))
                self._build_for_step(step)
        finally:
            self._loading = False

        self.title_label.setVisible(step is not None or self._fixed_selected)
        self.form_host.setVisible(step is not None)
        self._show_hint(editor, step)

    def _show_hint(self, editor: ExperimentEditor, step: Step | None) -> None:
        t = self._t
        mode = editor.mode
        if mode is EditMode.LOCKED:
            self.hint_label.setText(t("programs.props.locked_running"))
        elif mode is EditMode.PARAMS_ONLY:
            self.hint_label.setText(t("programs.props.paused_only_params"))
        elif self._branch_selected:
            self.hint_label.setText(t("program_builder.branch_hint"))
        elif isinstance(step, SendStep):
            self.hint_label.setText(
                t("program_builder.send_hint")
                if self.widgets["command"].count()
                else t("program_builder.manual_hint")
            )
        elif step is not None:
            self.hint_label.clear()
        elif not editor.model.program and not self._fixed_selected:
            self.hint_label.setText(t("program_builder.empty_hint"))
        self.hint_label.setVisible(bool(self.hint_label.text()))

    def _clear_form(self) -> None:
        while self.form.count():
            item = self.form.takeAt(0)
            widget = item.widget()
            widget.hide()
            widget.setParent(None)
            widget.deleteLater()

    def _add_row(self, key: str, label_key: str, widget: QWidget, enabled: bool) -> None:
        label = QLabel(self._t(label_key), self.form_host)
        label.setBuddy(widget)
        widget.setEnabled(enabled)
        self.form.addRow(label, widget)
        self._row_labels[key] = label

    def _build_for_step(self, step: Step) -> None:
        editor = self._editor
        assert editor is not None
        t = self._t
        free = editor.can_edit_structure()
        param_ok = editor.can_edit_parameter_of(step.id)

        title_edit = QLineEdit(self.form_host)
        title_edit.setObjectName("prop_title")
        title_edit.setText(step.title)
        title_edit.editingFinished.connect(lambda: self._commit_text("title", title_edit.text()))
        self.widgets["title"] = title_edit
        self._add_row("title", "programs.props.name", title_edit, free)

        enabled_box = QCheckBox(self.form_host)
        enabled_box.setObjectName("prop_enabled")
        enabled_box.setChecked(step.enabled)
        enabled_box.toggled.connect(self._commit_enabled)
        self.widgets["enabled"] = enabled_box
        self._add_row("enabled", "programs.props.enabled", enabled_box, free)

        on_error = QComboBox(self.form_host)
        on_error.setObjectName("prop_on_error")
        for policy in OnError:
            on_error.addItem(t(ON_ERROR_KEYS[policy]), policy.value)
        idx = list(OnError).index(step.on_error)
        on_error.setCurrentIndex(idx)
        on_error.currentIndexChanged.connect(self._on_error_index)
        self.widgets["on_error"] = on_error
        self._add_row("on_error", "programs.props.on_error", on_error, free)

        if isinstance(step, SendStep):
            self._build_send_fields(step, free, param_ok)
        self._build_w27_fields(step, free)
        if isinstance(step, LoopStep):
            if step.until is None:
                mode = QComboBox(self.form_host)
                mode.setObjectName("prop_loop_mode")
                mode.addItem(t("program_builder.by_count"))
                mode.addItem(t("program_builder.by_time"))
                mode.setCurrentIndex(int(step.duration_ms is not None))
                mode.currentIndexChanged.connect(self._commit_loop_mode)
                self.widgets["loop_mode"] = mode
                self._add_row("loop_mode", "program_builder.mode", mode, free)
            if step.duration_ms is not None:
                limit = self._make_spin("prop_loop_duration_ms", step.duration_ms)
                limit.editingFinished.connect(lambda: self._commit_int("duration_ms", limit))
                self.widgets["duration_ms"] = limit
                self._add_row("duration_ms", "programs.props.duration", limit, free)
            if step.count is not None:
                count = self._make_spin("prop_count", step.count)
                count.editingFinished.connect(lambda: self._commit_int("count", count))
                self.widgets["count"] = count
                self._add_row("count", "programs.props.count", count, free)
            period = self._make_spin("prop_period_ms", step.period_ms or 0)
            period.editingFinished.connect(lambda: self._commit_period(period.value() or None))
            self.widgets["period_ms"] = period
            self._add_row("period_ms", "programs.props.period", period, free)
        if isinstance(step, IfStep):
            when_edit = QLineEdit(self.form_host)
            when_edit.setObjectName("prop_when")
            when_edit.setText(step.when)
            when_edit.editingFinished.connect(lambda: self._commit_text("when", when_edit.text()))
            self.widgets["when"] = when_edit
            self._add_row("when", "programs.props.when", when_edit, free)
        if isinstance(step, (PromptStep, LogStep)):
            msg = QLineEdit(self.form_host)
            msg.setObjectName("prop_message")
            msg.setText(step.message)
            msg.editingFinished.connect(lambda: self._commit_text("message", msg.text()))
            self.widgets["message"] = msg
            self._add_row("message", "programs.props.message", msg, free)
        if isinstance(step, RecordStep):
            self._build_record_fields(step, free)
        if isinstance(step, SetStep):
            var_edit = QLineEdit(self.form_host)
            var_edit.setObjectName("prop_variable")
            var_edit.setText(step.variable)
            var_edit.editingFinished.connect(lambda: self._commit_text("variable", var_edit.text()))
            self.widgets["variable"] = var_edit
            self._add_row("variable", "programs.props.variable", var_edit, free)
            val_edit = QLineEdit(self.form_host)
            val_edit.setObjectName("prop_value")
            val_edit.setText(step.value)
            val_edit.editingFinished.connect(lambda: self._commit_text("value", val_edit.text()))
            self.widgets["value"] = val_edit
            self._add_row("value", "programs.props.value", val_edit, free)

    def _build_w27_fields(self, step: Step, free: bool) -> None:
        t = self._t
        editor = self._editor
        assert editor is not None
        if isinstance(step, (WaitStep, PromptStep, ParallelStep, SettleStep, WaitFrameStep)):
            timeout = QSpinBox(self.form_host)
            if isinstance(step, (ParallelStep, SettleStep, WaitFrameStep)):
                timeout.setRange(1, 86_400_000)
            else:
                timeout.setRange(0, 86_400_000)
                timeout.setSpecialValueText(t("programs.props.timeout_default"))
            timeout.setValue(
                step.timeout_ms or (0 if isinstance(step, (WaitStep, PromptStep)) else 1)
            )
            timeout.editingFinished.connect(lambda: self._commit_timeout(timeout.value()))
            self.widgets["timeout_ms"] = timeout
            self._add_row("timeout_ms", "programs.props.timeout", timeout, free)
        if isinstance(step, SettleStep):
            series_box = QComboBox(self.form_host)
            series_box.setObjectName("prop_settle_series")
            series_ids = [sr.id for sr in editor.model.series]
            for sid_opt in series_ids:
                series_box.addItem(sid_opt, sid_opt)
            idx_s = next((i for i, sv in enumerate(series_ids) if sv == step.value), 0)
            series_box.setCurrentIndex(idx_s)
            series_box.currentIndexChanged.connect(self._commit_settle_series)
            self.widgets["series"] = series_box
            self._add_row("series", "programs.props.series", series_box, free)
        if isinstance(step, WaitFrameStep):
            self._command_field(step.role, step.command, free, request=False)
        if isinstance(step, WaitStep) and step.duration_ms is not None:
            duration = self._make_spin("prop_duration_ms", step.duration_ms)
            duration.editingFinished.connect(lambda: self._commit_int("duration_ms", duration))
            self.widgets["duration_ms"] = duration
            self._add_row("duration_ms", "programs.props.duration", duration, free)

    def _commit_settle_series(self, index: int) -> None:
        editor, sid, box = self._editor, self._step_id, self.widgets.get("series")
        if editor is None or sid is None or not isinstance(box, QComboBox) or self._loading:
            return
        raw = box.itemData(index)
        if isinstance(raw, str) and raw and editor.update_step(sid, value=raw):
            self._changed()

    def _build_record_fields(self, step: RecordStep, free: bool) -> None:
        editor = self._editor
        assert editor is not None
        series_box = QComboBox(self.form_host)
        series_box.setObjectName("prop_series")
        series_ids = [s.id for s in editor.model.series]
        for sid in step.series:
            if sid not in series_ids:
                series_ids.append(sid)
        for sid in series_ids:
            series_box.addItem(sid, sid)
        current_series = step.series[0] if step.series else ""
        idx_s = next((i for i, sid in enumerate(series_ids) if sid == current_series), 0)
        series_box.setCurrentIndex(idx_s)
        series_box.currentIndexChanged.connect(self._commit_series)
        self.widgets["series"] = series_box
        self._add_row("series", "programs.props.series", series_box, free)

        if len(series_ids) > 1:
            extra = QListWidget(self.form_host)
            extra.setObjectName("prop_additional_series")
            extra.setAccessibleName(self._t("programs.definitions.additional"))
            extra.setMinimumHeight(self.fontMetrics().height() * 4)
            for name in series_ids:
                if name == current_series:
                    continue
                item = QListWidgetItem(name, extra)
                included = name in step.series
                item.setCheckState(Qt.CheckState.Checked if included else Qt.CheckState.Unchecked)
                if not included and len(step.series) >= MAX_RECORD_SERIES:
                    item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEnabled)
            extra.itemChanged.connect(self._toggle_record_series)
            self.widgets["additional_series"] = extra
            self._add_row("additional_series", "programs.definitions.additional", extra, free)

    def _toggle_record_series(self, item: QListWidgetItem) -> None:
        editor, sid = self._editor, self._step_id
        if not editor or not sid or self._loading:
            return
        step = editor.find_step(sid)
        if not isinstance(step, RecordStep):
            return
        name = item.text()
        selected = tuple(s for s in step.series if s != name)
        if item.checkState() == Qt.CheckState.Checked:
            selected += (name,)
        if len(selected) <= MAX_RECORD_SERIES and editor.update_step(sid, series=selected):
            self._changed()

    def _command_field(self, role: str, selected: str, free: bool, *, request: bool) -> None:
        labels = self.command_labels(role, request)
        if labels is None:
            labels = {key: key for key in self._command_ids(role)}
        if not request and not labels:
            edit = QLineEdit(selected, self.form_host)
            edit.setObjectName("prop_wait_frame_command")
            edit.editingFinished.connect(lambda: self._commit_text("command", edit.text()))
            self.widgets["command"] = edit
            self._add_row("command", "programs.props.command", edit, free)
            return
        command = QComboBox(self.form_host)
        command.setObjectName("prop_command" if request else "prop_wait_frame_command")
        command.setEditable(True)
        command.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        command.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon
        )
        for key, label in labels.items():
            command.addItem(label, key)
        command.setCurrentIndex(command.findData(selected))
        if command.currentIndex() < 0:
            command.setEditText(selected)
        command.activated.connect(self._on_command_activated)
        line = command.lineEdit()
        if line is not None:
            line.editingFinished.connect(partial(self._finish_command, command))
        self.widgets["command"] = command
        self._add_row("command", "programs.props.command", command, free)

    def _build_send_fields(self, step: SendStep, free: bool, param_ok: bool) -> None:
        editor = self._editor
        assert editor is not None
        t = self._t
        self._command_field(step.send.role, step.send.command, free, request=True)
        role_box = QComboBox(self.form_host)
        role_box.setObjectName("prop_role")
        for role in editor.model.roles:
            role_box.addItem(role.title or role.id, role.id)
        role_idx = next((i for i, r in enumerate(editor.model.roles) if r.id == step.send.role), 0)
        role_box.setCurrentIndex(role_idx)
        role_box.currentIndexChanged.connect(self._on_role_index)
        self.widgets["role"] = role_box
        self._add_row("role", "programs.props.role", role_box, free)

        timeout = QSpinBox(self.form_host)
        timeout.setObjectName("prop_timeout_ms")
        timeout.setRange(0, 86_400_000)
        timeout.setSpecialValueText(t("programs.props.timeout_default"))
        timeout.setValue(step.send.timeout_ms or 0)
        timeout.editingFinished.connect(lambda: self._commit_timeout(timeout.value()))
        self.widgets["timeout_ms"] = timeout
        self._add_row("timeout_ms", "programs.props.timeout", timeout, param_ok)

        names = list(self._command_names(step.send.role, step.send.command))
        names += [k for k, _ in step.send.params if k not in names]
        names += [k for k, _ in step.send.params_expr if k not in names]
        params_box = QWidget(self.form_host)
        params_form = QFormLayout(params_box)
        params_form.setSizeConstraint(QLayout.SizeConstraint.SetMinimumSize)
        params_form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)
        params_form.setContentsMargins(0, 0, 0, 0)
        params_map = dict(step.send.params)
        exprs = dict(step.send.params_expr)
        if names:
            for pname in sorted(names):
                edit = QLineEdit(params_box)
                edit.setObjectName(f"prop_param_{pname}")
                if pname in params_map:
                    edit.setText(str(params_map[pname]))
                elif pname in exprs:
                    edit.setText(exprs[pname])
                edit.setProperty("expr_mode", pname in exprs and pname not in params_map)
                edit.editingFinished.connect(partial(self._on_param_finished, pname, edit))
                edit.setEnabled(param_ok)
                lbl = QLabel(pname, params_box)
                lbl.setWordWrap(True)
                params_form.addRow(lbl, edit)
                self.param_edits[pname] = edit
        else:
            empty = QLabel(t("programs.props.params_empty"), params_box)
            empty.setWordWrap(True)
            params_form.addRow(empty)
        self.widgets["params"] = params_box
        self._add_row("params", "programs.props.params", params_box, param_ok)

    def _make_spin(self, name: str, value: int) -> QSpinBox:
        spin = QSpinBox(self.form_host)
        spin.setObjectName(name)
        spin.setRange(0, 86_400_000)
        spin.setValue(value)
        return spin

    def _commit_text(self, field: str, value: str) -> None:
        editor, sid = self._editor, self._step_id
        if editor is None or sid is None or self._loading:
            return
        if editor.update_step(sid, **{field: value}):
            self._changed()

    def _commit_enabled(self, value: bool) -> None:
        editor, sid = self._editor, self._step_id
        if editor is not None and sid is not None and not self._loading:
            if editor.update_step(sid, enabled=value):
                self._changed()

    def _on_error_index(self, _index: int) -> None:
        self._commit_on_error()

    def _commit_on_error(self) -> None:
        editor, sid, combo = self._editor, self._step_id, self.widgets.get("on_error")
        if editor is None or sid is None or not isinstance(combo, QComboBox) or self._loading:
            return
        raw = combo.currentData()
        if isinstance(raw, str):
            if editor.set_on_error(sid, OnError(raw)):
                self._changed()

    def _on_command_activated(self, _index: int) -> None:
        box = self.widgets.get("command")
        if isinstance(box, QComboBox):
            self._finish_command(box)

    def _finish_command(self, box: QComboBox) -> None:
        if self.widgets.get("command") is not box:
            return
        text = box.currentText().strip()
        index = box.currentIndex()
        if index < 0 or box.itemText(index) != text:
            index = box.findText(text)
        self._commit_command(box.itemData(index) if index >= 0 else text)

    def _commit_command(self, text: str) -> None:
        editor, sid = self._editor, self._step_id
        if editor is not None and sid is not None and not self._loading:
            if editor.update_step(sid, command=text):
                self._changed()

    def _on_role_index(self, _index: int) -> None:
        self._commit_role()

    def _commit_role(self) -> None:
        editor, sid = self._editor, self._step_id
        box = self.widgets.get("role")
        if editor is None or sid is None or not isinstance(box, QComboBox) or self._loading:
            return
        role_id = box.currentData()
        if isinstance(role_id, str) and editor.update_step(sid, role_id=role_id):
            self._changed()

    def _commit_timeout(self, value: int) -> None:
        editor, sid = self._editor, self._step_id
        if editor is not None and sid is not None and not self._loading:
            ms = None if value == 0 else value
            if editor.update_step(sid, timeout_ms=ms):
                self._changed()

    def _commit_loop_mode(self, index: int) -> None:
        editor, sid = self._editor, self._step_id
        if editor is None or sid is None or self._loading or index not in (0, 1):
            return
        step = editor.find_step(sid)
        if not isinstance(step, LoopStep) or step.until is not None:
            return
        if editor.update_step(
            sid, count=None if index else 10, duration_ms=30_000 if index else None
        ):
            self._changed()

    def _commit_int(self, field: str, spin: QSpinBox) -> None:
        editor, sid = self._editor, self._step_id
        if editor is not None and sid is not None and not self._loading:
            if editor.update_step(sid, **{field: spin.value()}):
                self._changed()

    def _commit_period(self, value: int | None) -> None:
        editor, sid = self._editor, self._step_id
        if editor is not None and sid is not None and not self._loading:
            if editor.update_step(sid, period_ms=value):
                self._changed()

    def _on_param_finished(self, name: str, edit: QLineEdit) -> None:
        self._commit_param(name, edit.text())

    def _commit_param(self, name: str, text: str) -> None:
        editor, sid = self._editor, self._step_id
        if editor is None or sid is None or self._loading:
            return
        step = editor.find_step(sid)
        if not isinstance(step, SendStep):
            return
        current = dict(step.send.params).get(name)
        value: Any = _parse_value(text, current)
        edit = self.param_edits.get(name)
        expr_mode = bool(edit.property("expr_mode")) if edit is not None else False
        if editor.set_send_param(sid, name, value, expression=expr_mode):
            self._changed()

    def _commit_series(self, index: int) -> None:
        editor, sid, box = self._editor, self._step_id, self.widgets.get("series")
        if editor is None or sid is None or not isinstance(box, QComboBox) or self._loading:
            return
        raw = box.itemData(index)
        step = editor.find_step(sid)
        if not isinstance(raw, str) or not raw or not isinstance(step, RecordStep):
            return
        # Promoting another selected series swaps it with the primary without losing a column.
        remaining = tuple(step.series[0] if name == raw else name for name in step.series[1:])
        if editor.update_step(sid, series=(raw, *remaining)):
            self._changed()

    def _program_policy_changed(self, index: int) -> None:
        editor = self._editor
        if editor is None or self._loading or index < 0:
            return
        raw = self.program_on_error.itemData(index)
        if raw == FaultAction.STOP.value:
            ok = editor.set_default_on_error(FaultAction.STOP)
        else:
            ok = editor.set_default_on_error(FaultAction.HOLD)
        if ok:
            self._changed()

    def _changed(self) -> None:
        self._on_changed()


def _parse_value(text: str, current: object) -> Any:
    stripped = text.strip()
    if isinstance(current, bool) or stripped.lower() in ("true", "false"):
        if stripped.lower() in ("true", "1"):
            return True
        if stripped.lower() in ("false", "0"):
            return False
    if isinstance(current, float):
        try:
            return float(stripped)
        except ValueError:
            return text
    if isinstance(current, int):
        try:
            return int(stripped)
        except ValueError:
            return text
    if "." in stripped:
        try:
            return float(stripped)
        except ValueError:
            return text
    return text


def _noop() -> None:
    return None


def _empty_names(_r: str, _c: str = "") -> tuple[str, ...]:
    return ()
