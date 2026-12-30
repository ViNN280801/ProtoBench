"""Pick the display time zone without building Qt's catalogue at application startup."""

from __future__ import annotations

from PySide6.QtCore import QDateTime, QLocale, QSignalBlocker, Qt, QTimeZone, Signal
from PySide6.QtGui import QKeyEvent
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QPushButton,
    QStackedWidget,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from protobench_observation.exchange import TIMES
from protobench_ui.application.settings import monitor
from protobench_ui.presentation.areas.log_time import available_time_zones
from protobench_ui.presentation.context import UiContext


def _caption(ctx: UiContext, name: str) -> str:
    if name == "UTC":
        return ctx.t("monitor.clock.absolute")
    if name == "system":
        return ctx.t("log_zone.system")
    city = name.rsplit("/", 1)[-1]
    key = "log_city." + city.lower().replace("-", "_")
    return ctx.t(key) if ctx.translator.has_message(key) else city.replace("_", " ")


def _system_name(ctx: UiContext) -> str:
    zone = bytes(QTimeZone.systemTimeZoneId().data()).decode("ascii", errors="replace")
    return ctx.t("log_zone.system_name", zone=zone) if zone else ctx.t("log_zone.system")


class LogClock(QComboBox):
    """Keep the three clock modes and open the zone picker from the same control."""

    def __init__(self, ctx: UiContext) -> None:
        super().__init__()
        self._ctx = ctx
        self._zone = "UTC"
        self._mode = "absolute"
        self.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToContents)
        for mode in TIMES:
            self.addItem("", mode)
        self.insertSeparator(self.count())
        self.addItem("")
        self.currentIndexChanged.connect(self._changed)

    def refresh(self, mode: str, zone: str) -> None:
        self._mode, self._zone = mode, zone
        t = self._ctx.t
        metrics = self.fontMetrics()
        labels = [t(f"monitor.clock.{key}") for key in TIMES]
        width = max(metrics.horizontalAdvance(label) for label in labels)
        labels[0] = metrics.elidedText(
            _caption(self._ctx, zone), Qt.TextElideMode.ElideRight, width
        )
        action = t("log_zone.action")
        hint = t("log_zone.hint", zone=_system_name(self._ctx) if zone == "system" else zone)
        with QSignalBlocker(self):
            for index, label in enumerate(labels):
                self.setItemText(index, label)
            self.setItemText(self.count() - 1, action)
            self.setItemData(0, hint, Qt.ItemDataRole.ToolTipRole)
            self.setCurrentIndex(self.findData(mode))
        self.setAccessibleName(t("monitor.time"))
        self.setAccessibleDescription(hint)
        self.setToolTip(hint)
        # Only the popup needs room for the full action label.
        extra = max(0, metrics.horizontalAdvance(action) - width)
        self.setMaximumWidth(self.sizeHint().width() - extra)
        self.view().setMinimumWidth(self.sizeHint().width())

    def _changed(self, index: int) -> None:
        if 0 <= index < len(TIMES):
            self._ctx.settings.set(monitor.CLOCK, TIMES[index])
        elif index == self.count() - 1:
            with QSignalBlocker(self):
                self.setCurrentIndex(self.findData(self._mode))
            picker = LogTimePicker(self._ctx, self._zone, self.window())
            picker.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
            picker.chosen.connect(self._choose)
            picker.open()

    def _choose(self, zone: str) -> None:
        self._ctx.settings.set(monitor.TIME_ZONE, zone)
        self._ctx.settings.set(monitor.CLOCK, "absolute")


def _search_key(text: str) -> str:
    return text.casefold().replace("_", " ").replace("/", " ")


class LogTimePicker(QDialog):
    """Offer UTC, the computer's zone and all named and fixed zones available in Qt."""

    chosen = Signal(str)

    def __init__(self, ctx: UiContext, current: str, parent: QWidget) -> None:
        super().__init__(parent)
        self._ctx = ctx
        self._ids = ("UTC", "system", *available_time_zones())
        self._terms: list[tuple[str, str]] = []
        self._exact: dict[str, int] = {}
        body = QVBoxLayout(self)
        heading = QHBoxLayout()
        self.heading = QLabel(self)
        self.heading.setProperty("role", "heading")
        self.count = QLabel(self)
        self.count.setProperty("role", "chip")
        heading.addWidget(self.heading)
        heading.addStretch()
        heading.addWidget(self.count)
        body.addLayout(heading)
        self.search = QLineEdit(self)
        self.search.setClearButtonEnabled(True)
        self.search.setMaxLength(128)
        body.addWidget(self.search)
        self.pages = QStackedWidget(self)
        self.zones = QTableWidget(len(self._ids), 3, self.pages)
        self.zones.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.zones.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.zones.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.zones.setShowGrid(False)
        self.zones.setWordWrap(False)
        self.zones.setAlternatingRowColors(True)
        line = self.fontMetrics().lineSpacing()
        self.zones.verticalHeader().hide()
        self.zones.verticalHeader().setDefaultSectionSize(line * 2)
        head = self.zones.horizontalHeader()
        head.setDefaultAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        head.setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        head.setSectionResizeMode(2, QHeaderView.ResizeMode.Fixed)
        head.resizeSection(2, line * 7)
        self.empty = QLabel(self.pages)
        self.empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.empty.setWordWrap(True)
        self.empty.setProperty("role", "muted")
        self.pages.addWidget(self.zones)
        self.pages.addWidget(self.empty)
        body.addWidget(self.pages, 1)
        buttons = QHBoxLayout()
        self.reset = QPushButton(self)
        self.reset.setAutoDefault(False)
        self.cancel = QPushButton(self)
        self.cancel.setAutoDefault(False)
        self.choose = QPushButton(self)
        self.choose.setProperty("role", "send")
        self.choose.setDefault(True)
        buttons.addWidget(self.reset)
        buttons.addStretch()
        buttons.addWidget(self.cancel)
        buttons.addWidget(self.choose)
        body.addLayout(buttons)
        self.retranslate()
        if current in self._ids:
            self.zones.setCurrentCell(self._ids.index(current), 0)
        self.destroyed.connect(ctx.translator.subscribe(lambda _: self.retranslate()))
        self.search.textChanged.connect(self._filter)
        self.zones.cellDoubleClicked.connect(self.accept)
        self.reset.clicked.connect(self._reset)
        self.cancel.clicked.connect(self.reject)
        self.choose.clicked.connect(self.accept)
        self.search.setFocus()
        available = self.screen().availableGeometry()
        self.resize(
            min(line * 42, available.width() * 9 // 10),
            min(line * 28, available.height() * 9 // 10),
        )

    def retranslate(self) -> None:
        t = self._ctx.t
        self.setWindowTitle(t("log_zone.title"))
        self.heading.setText(t("log_zone.heading"))
        self.search.setPlaceholderText(t("log_zone.search"))
        self.search.setAccessibleName(t("log_zone.search"))
        self.zones.setAccessibleName(self.heading.text())
        self.zones.setHorizontalHeaderLabels(
            [t("log_zone.zone"), t("log_zone.country"), t("log_zone.offset")]
        )
        self.empty.setText(t("log_zone.empty"))
        self.reset.setText(t("log_zone.reset"))
        self.choose.setText(t("log_zone.choose"))
        self.cancel.setText(t("common.cancel"))
        selected = self.current_zone()
        self._populate()
        self._filter()
        if selected is not None and selected != self.current_zone():
            # A translated search term can disappear when the language changes.
            self.search.clear()
            self.zones.setCurrentCell(self._ids.index(selected), 0)

    def _populate(self) -> None:
        # Cache searchable text for this dialog only. Each keystroke scans it once.
        now = QDateTime.currentDateTimeUtc()
        locale = QLocale(self._ctx.translator.language)
        self._terms.clear()
        self._exact.clear()
        for row, name in enumerate(self._ids):
            system = name == "system"
            zone = QTimeZone.systemTimeZone() if system else QTimeZone(name.encode("ascii"))
            code = QLocale.territoryToCode(zone.territory())
            english = QLocale.territoryToString(zone.territory()) if code else ""
            key = f"country.{code.lower()}"
            country = (
                self._ctx.t(key) if code and self._ctx.translator.has_message(key) else english
            )
            label = _system_name(self._ctx) if system else name
            offset = zone.displayName(now, QTimeZone.NameType.OffsetName, QLocale.Language.English)
            group = zone.displayName(
                QTimeZone.TimeType.GenericTime, QTimeZone.NameType.LongName, locale
            )
            title = QTableWidgetItem(label)
            title.setData(Qt.ItemDataRole.UserRole, name)
            title.setToolTip(f"{label} · {group}")
            self.zones.setItem(row, 0, title)
            place = QTableWidgetItem(country)
            place.setToolTip(country)
            self.zones.setItem(row, 1, place)
            self.zones.setItem(row, 2, QTableWidgetItem(offset))
            caption = _caption(self._ctx, name)
            self._exact[_search_key(name)] = row
            self._exact.setdefault(_search_key(caption), row)
            terms = [name, caption]
            if not system:
                terms.extend((country, english, code, offset))
            self._terms.append((_search_key(" ".join(terms)), "" if system else _search_key(group)))

    def current_zone(self) -> str | None:
        row = self.zones.currentRow()
        return self._ids[row] if row >= 0 and not self.zones.isRowHidden(row) else None

    def _filter(self) -> None:
        query = _search_key(self.search.text().strip())
        words = query.split()
        matches = [
            row for row, (text, _) in enumerate(self._terms) if all(word in text for word in words)
        ]
        if not matches:
            # A Qt region can mention another city, e.g. Minsk uses Moscow time.
            matches = [
                row
                for row, (text, region) in enumerate(self._terms)
                if all(word in text or word in region for word in words)
            ]
        visible = set(matches)
        for row in range(len(self._terms)):
            self.zones.setRowHidden(row, row not in visible)
        self.count.setText(self._ctx.t("log_zone.count", found=len(matches), total=len(self._ids)))
        self.pages.setCurrentIndex(0 if matches else 1)
        self.choose.setEnabled(bool(matches))
        if matches:
            row = self.zones.currentRow()
            if row not in visible:
                row = matches[0]
            self.zones.setCurrentCell(self._exact.get(query, row), 0)

    def _reset(self) -> None:
        self.search.clear()
        self.zones.setCurrentCell(0, 0)
        self.search.setFocus()

    def keyPressEvent(self, event: QKeyEvent) -> None:  # noqa: N802
        if self.search.hasFocus() and event.key() in (Qt.Key.Key_Up, Qt.Key.Key_Down):
            step = 1 if event.key() == Qt.Key.Key_Down else -1
            row = self.zones.currentRow() + step
            while 0 <= row < self.zones.rowCount():
                if not self.zones.isRowHidden(row):
                    self.zones.setCurrentCell(row, 0)
                    break
                row += step
            return
        super().keyPressEvent(event)

    def accept(self) -> None:
        name = self.current_zone()
        if name is not None:
            self.chosen.emit(name)
            super().accept()
