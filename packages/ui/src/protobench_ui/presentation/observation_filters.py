"""Display filters shared by live observation and saved traces."""

from __future__ import annotations

from dataclasses import replace
from string import hexdigits

from PySide6.QtCore import QDateTime, QLocale, QSignalBlocker, QTimeZone, Qt, Signal
from PySide6.QtGui import QAction
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDateTimeEdit,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QTabBar,
    QVBoxLayout,
    QWidget,
)

from protobench_observation.observation_filters import FIELDS, MAX_RULES, Filters, Rule
from protobench_transports.devices import KIND_ORDER
from protobench_ui.presentation.context import UiContext

_NS_PER_MS = 1_000_000
_MAX_RULE_CHARS = 4096 * 3
_MODES = ("text", "hex", "fields")
_DIRECTIONS = ("rx", "tx", "event")
_PERIODS = (10, 60, 3600)


class _Bound:
    """A selected row has nanosecond precision. Manual input spans the whole millisecond."""

    def __init__(self, parent: QWidget, row: QHBoxLayout, *, upper: bool) -> None:
        self.check = QCheckBox(parent)
        self.edit = QDateTimeEdit(parent)
        self.edit.setTimeZone(QTimeZone.Initialization.UTC)
        self.edit.setCalendarPopup(True)
        self.edit.setDisplayFormat("yyyy-MM-dd HH:mm:ss.zzz")
        self.edit.setDateTime(QDateTime.currentDateTimeUtc())
        self.edit.setEnabled(False)
        self.check.toggled.connect(self.edit.setEnabled)
        self._upper = upper
        self._exact: int | None = None
        self.edit.dateTimeChanged.connect(self._edited)
        row.addWidget(self.check)
        row.addWidget(self.edit, 1)

    def _edited(self) -> None:
        self._exact = None

    def set_ns(self, ns: int | None) -> None:
        self.check.setChecked(ns is not None)
        if ns is not None:
            stamp = QDateTime.fromMSecsSinceEpoch(ns // _NS_PER_MS, QTimeZone.Initialization.UTC)
            self.edit.setDateTime(stamp)
        else:
            self.edit.setDateTime(QDateTime.currentDateTimeUtc())
        self._exact = ns

    def ns(self) -> int | None:
        if not self.check.isChecked():
            return None
        if self._exact is not None:
            return self._exact
        first = self.edit.dateTime().toMSecsSinceEpoch() * _NS_PER_MS
        return first + (_NS_PER_MS - 1 if self._upper else 0)


class _Presets(QWidget):
    """Named metadata selections live only as long as this window."""

    def __init__(self, bar: FilterBar, parent: QWidget) -> None:
        super().__init__(parent)
        self._bar = bar
        self._saved: dict[str, Filters] = {}
        self._row = row = QGridLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        self.names = QComboBox(self)
        self.names.setEditable(True)
        self.names.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        self.names.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon
        )
        self.editor = self.names.lineEdit()
        assert self.editor is not None
        self.editor.setMaxLength(40)
        self.save = QPushButton(self)
        self.apply = QPushButton(self)
        self.remove = QPushButton(self)
        row.addWidget(self.names, 0, 0)
        row.setColumnStretch(0, 1)
        for i, widget in enumerate((self.save, self.apply, self.remove), 1):
            row.addWidget(widget, 0, i)
        self.names.editTextChanged.connect(self._sync)
        self.save.clicked.connect(self._save)
        self.apply.clicked.connect(self._apply)
        self.remove.clicked.connect(self._remove)
        bar.changed.connect(self._sync)
        self._sync()

    def stack_buttons(self) -> None:
        for i, button in enumerate((self.save, self.apply, self.remove), 1):
            self._row.removeWidget(button)
            self._row.addWidget(button, i, 0)

    def _metadata(self) -> Filters:
        current = self._bar.filters()
        rules = tuple(rule for rule in current.rules if rule.field != "data")
        return replace(current, query="", mode="text", rules=rules)

    def _sync(self) -> None:
        name = self.names.currentText().strip()
        known = name in self._saved
        self.apply.setEnabled(known)
        self.remove.setEnabled(known)
        allowed = bool(name) and not known and len(self._saved) < 16
        if allowed:
            try:
                self._metadata().compile()
            except ValueError:
                allowed = False
        self.save.setEnabled(allowed)

    def _save(self) -> None:
        name = self.names.currentText().strip()
        self._saved[name] = self._metadata()
        self.names.addItem(name)
        self.names.setCurrentIndex(self.names.count() - 1)
        self._sync()

    def _apply(self) -> None:
        self._bar.restore(self._saved[self.names.currentText().strip()])

    def _remove(self) -> None:
        name = self.names.currentText().strip()
        del self._saved[name]
        self.names.removeItem(self.names.findText(name))
        self._sync()

    def retranslate(self, ctx: UiContext) -> None:
        t = ctx.t
        self.names.setAccessibleName(t("observation.filter.preset_name"))
        self.names.setToolTip(t("observation.filter.preset_tip"))
        if self.editor is not None:
            self.editor.setPlaceholderText(t("observation.filter.preset_name"))
        self.save.setText(t("observation.filter.preset_save"))
        self.save.setToolTip(t("observation.filter.preset_tip"))
        self.apply.setText(t("observation.filter.preset_apply"))
        self.remove.setText(t("observation.filter.preset_remove"))


class FilterBar(QWidget):
    """Emit a single change for a reset or a range selected in the event table."""

    changed = Signal()

    def __init__(self, ctx: UiContext, parent: QWidget) -> None:
        super().__init__(parent)
        self._ctx = ctx
        self._workspace = False
        self._rules: list[Rule] = []
        self._off: set[Rule] = set()
        self._anchor: int | None = None
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self._search_row(layout)
        self._options(layout)
        self._rule_picker(layout)
        for combo in (self.direction, self.period, self.channel):
            combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToContents)
        self.retranslate()

    def _search_row(self, layout: QVBoxLayout) -> None:
        row = QHBoxLayout()
        layout.addLayout(row)
        self.mode = QTabBar(self)
        self.mode.setObjectName("searchModes")
        self.mode.setDrawBase(False)
        self.mode.setExpanding(False)
        self.mode.setUsesScrollButtons(False)
        self.mode.setElideMode(Qt.TextElideMode.ElideNone)
        for _ in _MODES:
            self.mode.addTab("")
        self.query = QLineEdit(self)
        self.query.setClearButtonEnabled(True)
        self.direction = QComboBox(self)
        for name in ("", *_DIRECTIONS):
            self.direction.addItem("", name)
        self.manufacturer = QLineEdit(self)
        self.manufacturer.setClearButtonEnabled(True)
        self.expanded = QPushButton(self)
        self.expanded.setCheckable(True)
        self.clear_button = QPushButton(self)
        row.addWidget(self.mode)
        row.addWidget(self.query, 2)
        row.addWidget(self.direction)
        row.addWidget(self.manufacturer, 1)
        row.addWidget(self.expanded)
        row.addWidget(self.clear_button)
        self.mode.currentChanged.connect(self._search_hint)
        self.mode.currentChanged.connect(self._changed)
        self.query.textChanged.connect(self._changed)
        self.manufacturer.textChanged.connect(self._changed)
        self.direction.currentIndexChanged.connect(self._changed)
        self.clear_button.clicked.connect(self.reset)

    def _options(self, layout: QVBoxLayout) -> None:
        self._options_panel = panel = QWidget(self)
        box = QVBoxLayout(panel)
        box.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(panel)
        self.expanded.toggled.connect(panel.setVisible)
        panel.hide()
        times = QHBoxLayout()
        box.addLayout(times)
        self.since = _Bound(panel, times, upper=False)
        self.until = _Bound(panel, times, upper=True)
        for bound in (self.since, self.until):
            bound.edit.dateTimeChanged.connect(self._changed)
            bound.check.toggled.connect(self._changed)
        self.period = QComboBox(panel)
        for seconds in (0, *_PERIODS):
            self.period.addItem("", seconds)
        self.period.setEnabled(False)
        self.period.currentIndexChanged.connect(self._period_selected)
        times.addWidget(self.period)
        other = QHBoxLayout()
        box.addLayout(other)
        self.channel = QComboBox(panel)
        self.channel.addItem("", "")
        for kind in KIND_ORDER:
            self.channel.addItem("", kind.value)
        self.channel.currentIndexChanged.connect(self._changed)
        other.addWidget(self.channel, 2)
        self.minimum = QSpinBox(panel)
        self.maximum = QSpinBox(panel)
        for spin in (self.minimum, self.maximum):
            spin.setRange(-1, 2**31 - 1)
            spin.setValue(-1)
            spin.valueChanged.connect(self._changed)
            other.addWidget(spin, 1)
        self.errors = QCheckBox(panel)
        self.errors.toggled.connect(self._changed)
        other.addWidget(self.errors)
        self.presets = _Presets(self, panel)
        box.addWidget(self.presets)

    def _rule_picker(self, layout: QVBoxLayout) -> None:
        self.rule_row = QWidget(self)
        self._rule_grid = row = QGridLayout(self.rule_row)
        row.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.rule_row)
        self.conditions = QComboBox(self.rule_row)
        self.conditions.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon
        )
        self.rule_enabled = QCheckBox(self.rule_row)
        self.remove_rule = QPushButton(self.rule_row)
        row.addWidget(self.conditions, 0, 0)
        row.setColumnStretch(0, 1)
        row.addWidget(self.rule_enabled, 0, 1)
        row.addWidget(self.remove_rule, 0, 2)
        self.conditions.currentIndexChanged.connect(self._select_rule)
        self.rule_enabled.clicked.connect(self._toggle_rule)
        self.remove_rule.clicked.connect(self._remove_rule)
        self.rule_row.hide()

    def prepare_workspace(self, parent: QWidget) -> QScrollArea:
        """Leave quick search above the table. Extended filters have their own workspace."""
        self._workspace = True
        self.expanded.toggled.disconnect(self._options_panel.setVisible)
        self._options_panel.hide()
        self._search_action = QAction(self.query)
        self.query.addAction(self._search_action, QLineEdit.ActionPosition.LeadingPosition)
        scroll = QScrollArea(parent)
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.viewport().setAutoFillBackground(False)
        content = QWidget(scroll)
        cards = QHBoxLayout(content)
        cards.setContentsMargins(0, 0, 0, 0)
        cards.setSpacing(10)
        options = QFrame(content)
        options.setProperty("role", "card")
        left = QVBoxLayout(options)
        self._conditions_title = QLabel(options)
        self._conditions_title.setProperty("role", "heading")
        left.addWidget(self._conditions_title)
        main = QGridLayout()
        for i, widget in enumerate((self.period, self.channel, self.minimum, self.maximum)):
            main.addWidget(widget, i // 2, i % 2)
        left.addLayout(main)
        for bound in (self.since, self.until):
            row = QHBoxLayout()
            row.addWidget(bound.check)
            row.addWidget(bound.edit, 1)
            left.addLayout(row)
        left.addWidget(self.manufacturer)
        left.addWidget(self.errors)
        rules = QFrame(content)
        rules.setProperty("role", "card")
        right = QVBoxLayout(rules)
        self._rules_title = QLabel(rules)
        self._rules_title.setProperty("role", "heading")
        self._rule_help = QLabel(rules)
        self._rule_help.setWordWrap(True)
        self._rule_help.setProperty("role", "muted")
        right.addWidget(self._rules_title)
        self.presets.stack_buttons()
        for widget in (self.conditions, self.rule_enabled, self.remove_rule):
            self._rule_grid.removeWidget(widget)
        self._rule_grid.addWidget(self.conditions, 0, 0, 1, 2)
        self._rule_grid.addWidget(self.rule_enabled, 1, 0)
        self._rule_grid.addWidget(self.remove_rule, 1, 1)
        right.addWidget(self.rule_row)
        right.addWidget(self._rule_help)
        right.addWidget(self.presets)
        cards.addWidget(options, 1, Qt.AlignmentFlag.AlignTop)
        cards.addWidget(rules, 1, Qt.AlignmentFlag.AlignTop)
        scroll.setWidget(content)
        content.setAutoFillBackground(False)
        self.rule_row.setVisible(bool(self._rules))
        return scroll

    def refresh_icons(self) -> None:
        self._search_action.setIcon(self._ctx.icons.icon("search"))
        self.expanded.setIcon(self._ctx.icons.icon("filter"))
        self.clear_button.setIcon(self._ctx.icons.icon("profile-reset"))

    def _select_rule(self, index: int) -> None:
        if index >= 0:
            self.rule_enabled.setChecked(self._rules[index] not in self._off)

    def _toggle_rule(self, enabled: bool) -> None:
        index = self.conditions.currentIndex()
        rule = self._rules[index]
        if enabled:
            self._off.discard(rule)
        else:
            self._off.add(rule)
        self.conditions.setItemText(index, self._rule_text(rule))
        self._changed()

    def _remove_rule(self) -> None:
        index = self.conditions.currentIndex()
        self._off.discard(self._rules.pop(index))
        self.conditions.removeItem(index)
        self._select_rule(self.conditions.currentIndex())
        self.rule_row.setVisible(bool(self._rules))
        self._changed()

    def _rule_text(self, rule: Rule) -> str:
        t = self._ctx.t
        value = " ".join(rule.value[:100].split()) or t("observation.filter.unknown")
        if rule.field == "direction" and rule.value in _DIRECTIONS:
            value = t(f"monitor.dir.{rule.value}")
        if rule.field == "channel" and rule.value in KIND_ORDER:
            value = t(f"connection.kind.{rule.value}")
        if len(rule.value) > 100:
            value += "..."
        label = t(
            "observation.filter.exclude" if rule.exclude else "observation.filter.include",
            field=t(f"observation.filter.field.{rule.field}"),
            value=value,
        )
        return t("observation.filter.disabled", rule=label) if rule in self._off else label

    def can_add_rule(self, field: str, value: str, exclude: bool = False) -> bool:
        return (
            field in FIELDS
            and len(value) <= _MAX_RULE_CHARS
            and (len(self._rules) < MAX_RULES or Rule(field, value, exclude) in self._rules)
        )

    def add_rule(self, field: str, value: str, exclude: bool = False) -> None:
        if not self.can_add_rule(field, value, exclude):
            return
        rule = Rule(field, value, exclude)
        if rule not in self._rules:
            self._rules.append(rule)
            self.conditions.addItem(self._rule_text(rule))
        self.conditions.setCurrentIndex(self._rules.index(rule))
        self.rule_row.show()
        self._toggle_rule(True)
        self.rule_enabled.setChecked(True)

    def set_anchor(self, wall_ns: int | None) -> None:
        """Anchor a quick range to the last event, including in an old file."""
        self._anchor = wall_ns
        self.period.setEnabled(wall_ns is not None)

    def _period_selected(self, index: int) -> None:
        if index > 0 and self._anchor is not None:
            self.period.setCurrentIndex(0)
            self.set_range(self._anchor - _PERIODS[index - 1] * 1_000_000_000, self._anchor)

    def set_range(self, start_ns: int, end_ns: int) -> None:
        with QSignalBlocker(self):
            self.since.set_ns(min(start_ns, end_ns))
            self.until.set_ns(max(start_ns, end_ns))
            self.expanded.setChecked(True)
        self._changed()

    def filters(self) -> Filters:
        return Filters(
            query=self.query.text(),
            mode=_MODES[self.mode.currentIndex()],
            direction=str(self.direction.currentData()),
            manufacturer=self.manufacturer.text().strip(),
            channel=str(self.channel.currentData()),
            after_ns=self.since.ns(),
            before_ns=self.until.ns(),
            min_bytes=None if self.minimum.value() < 0 else self.minimum.value(),
            max_bytes=None if self.maximum.value() < 0 else self.maximum.value(),
            errors_only=self.errors.isChecked(),
            rules=tuple(rule for rule in self._rules if rule not in self._off),
        )

    def reset(self) -> None:
        self.restore(Filters())

    def restore(self, selected: Filters) -> None:
        with QSignalBlocker(self):
            self.mode.setCurrentIndex(_MODES.index(selected.mode))
            self.query.setText(selected.query)
            self.direction.setCurrentIndex(self.direction.findData(selected.direction))
            self.manufacturer.setText(selected.manufacturer)
            self.channel.setCurrentIndex(self.channel.findData(selected.channel))
            self.errors.setChecked(selected.errors_only)
            self.minimum.setValue(-1 if selected.min_bytes is None else selected.min_bytes)
            self.maximum.setValue(-1 if selected.max_bytes is None else selected.max_bytes)
            self.since.set_ns(selected.after_ns)
            self.until.set_ns(selected.before_ns)
            self.conditions.clear()
            self._rules.clear()
            self._off.clear()
            self.rule_row.hide()
            for rule in selected.rules:
                self.add_rule(rule.field, rule.value, rule.exclude)
            self.show_error(None)
        self._changed()

    def show_error(self, position: int | None) -> None:
        invalid = position is not None
        if bool(self.query.property("invalid")) != invalid:
            self.query.setProperty("invalid", invalid)
            self.query.style().unpolish(self.query)
            self.query.style().polish(self.query)
        text = self.query.text()
        if position is not None and text:
            # Let the next keystroke complete a half-entered byte.
            if position == len(text) and text[-1] in hexdigits + "?":
                return
            self.query.setSelection(max(0, min(position, len(text)) - 1), 1)

    def _search_hint(self) -> None:
        t = self._ctx.t
        if _MODES[self.mode.currentIndex()] == "hex":
            self.query.setPlaceholderText(t("observation.filter.hex"))
            self.query.setToolTip(t("observation.filter.hex_tip"))
        elif _MODES[self.mode.currentIndex()] == "fields":
            self.query.setPlaceholderText(t("observation.filter.find_fields"))
            self.query.setToolTip(t("observation.filter.find_fields"))
        else:
            self.query.setPlaceholderText(t("observation.filter.search"))
            self.query.setToolTip(t("observation.filter.search"))

    def _changed(self) -> None:
        if not self.signalsBlocked():
            self._options_title()
            self.changed.emit()

    def _options_title(self) -> None:
        t = self._ctx.t
        n = sum(
            (
                self.since.check.isChecked(),
                self.until.check.isChecked(),
                self.minimum.value() >= 0,
                self.maximum.value() >= 0,
                self.channel.currentIndex() > 0,
                self.errors.isChecked(),
            )
        )
        if self._workspace:
            n += int(bool(self.manufacturer.text().strip()))
            n += sum(rule not in self._off for rule in self._rules)
            title = t("observation_page.active", n=n) if n else t("observation_page.filters")
        else:
            title = t("observation.filter.active", n=n) if n else t("observation.filter.options")
        self.expanded.setText(title)

    def retranslate(self) -> None:
        t = self._ctx.t
        self.mode.setTabText(0, t("terminal.mode.text"))
        self.mode.setTabText(1, t("terminal.mode.hex"))
        self.mode.setTabText(2, t("observation.filter.fields"))
        self.mode.setAccessibleName(t("monitor.view_mode"))
        self.query.setAccessibleName(t("observation.filter.search"))
        self._search_hint()
        self.direction.setItemText(0, t("monitor.direction"))
        self.direction.setAccessibleName(t("monitor.direction"))
        for index, name in enumerate(_DIRECTIONS, 1):
            self.direction.setItemText(index, t(f"monitor.dir.{name}"))
        self.manufacturer.setPlaceholderText(t("device.prop.manufacturer"))
        self.manufacturer.setAccessibleName(t("device.prop.manufacturer"))
        self.manufacturer.setToolTip(t("observation.filter.vendor_tip"))
        self._options_title()
        if self._workspace:
            self._conditions_title.setText(t("observation_page.conditions"))
            self._rules_title.setText(t("observation_page.rules"))
            self._rule_help.setText(t("observation_page.rule_help"))
            self.clear_button.setAccessibleName(t("observation.filter.reset"))
            self.clear_button.setText("")
        else:
            self.clear_button.setText(t("observation.filter.reset"))
        self.clear_button.setToolTip(t("observation.filter.reset_tip"))
        self.since.check.setText(t("observation.filter.since"))
        self.until.check.setText(t("observation.filter.until"))
        for bound in (self.since, self.until):
            bound.edit.setAccessibleName(bound.check.text())
            bound.edit.setLocale(QLocale(self._ctx.translator.language))
        self.period.setItemText(0, t("observation.filter.period"))
        self.period.setAccessibleName(t("observation.filter.period"))
        self.period.setToolTip(t("observation.filter.period_tip"))
        for index, seconds in enumerate(_PERIODS, 1):
            self.period.setItemText(index, t(f"observation.filter.period_{seconds}"))
        self.channel.setItemText(0, t("observation.filter.channel"))
        self.channel.setAccessibleName(t("exchange.column.channel"))
        for index, kind in enumerate(KIND_ORDER, 1):
            self.channel.setItemText(index, t(f"connection.kind.{kind.value}"))
        for spin, label in (
            (self.minimum, t("observation.filter.minimum")),
            (self.maximum, t("observation.filter.maximum")),
        ):
            spin.setSpecialValueText(label)
            spin.setPrefix(label + " ")
            spin.setAccessibleName(label)
            spin.setToolTip(label)
        self.errors.setText(t("monitor.only_errors"))
        self.presets.retranslate(self._ctx)
        self.conditions.setAccessibleName(t("observation.filter.conditions"))
        self.rule_enabled.setText(t("observation.filter.enabled"))
        self.remove_rule.setText(t("observation.filter.remove"))
        for i, rule in enumerate(self._rules):
            self.conditions.setItemText(i, self._rule_text(rule))
        layout = self.rule_row.layout()
        if layout is not None:
            layout.invalidate()
            layout.activate()
