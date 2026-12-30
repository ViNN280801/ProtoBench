"""Search the local RevEng catalogue without changing a frame until confirmation."""

from __future__ import annotations

from PySide6.QtCore import QSignalBlocker, Qt, Signal
from PySide6.QtGui import QFontDatabase, QKeyEvent, QResizeEvent
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from protobench_ui.application.settings.app_keys import CRC_PICKER_SPLIT
from protobench_frames.checksums import CATALOGUE
from protobench_storage.formats.aliases import ALIASES
from protobench_ui.presentation.context import UiContext
from protobench_ui.presentation.panel_splitter import PanelSplitter


def _search_key(text: str) -> str:
    """Allow input from datasheets such as 'CRC32C' and 'CCITT FALSE'."""
    return "".join(ch for ch in text.upper() if ch.isalnum())


class CrcPicker(QDialog):
    """Filter by register width and either spelling, returning only canonical names."""

    def __init__(self, ctx: UiContext, current: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.ctx = ctx
        self._aliases: dict[str, list[str]] = {name: [] for name in CATALOGUE}
        for alias, name in ALIASES.items():
            self._aliases[name].append(alias)
        self._terms = {
            name: tuple(_search_key(s) for s in [name, *aliases])
            for name, aliases in self._aliases.items()
        }

        layout = QVBoxLayout(self)
        title = QHBoxLayout()
        self.heading = QLabel(self)
        self.heading.setProperty("role", "heading")
        self.count_label = QLabel(self)
        self.count_label.setProperty("role", "chip")
        title.addWidget(self.heading)
        title.addStretch()
        title.addWidget(self.count_label)
        layout.addLayout(title)

        filters = QHBoxLayout()
        self.search = QLineEdit(self)
        self.search.setClearButtonEnabled(True)
        self.bits_label = QLabel(self)
        self.bits = QComboBox(self)
        self.bits_label.setBuddy(self.bits)
        self.bits.addItem("")
        for width in sorted({entry.params.width for entry in CATALOGUE.values()}):
            self.bits.addItem(str(width), width)
        filters.addWidget(self.search, 1)
        filters.addWidget(self.bits_label)
        filters.addWidget(self.bits)
        layout.addLayout(filters)

        self.pages = QStackedWidget(self)
        self.panels = PanelSplitter(Qt.Orientation.Horizontal, self.pages)
        self.panels.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Ignored)
        self.models = QListWidget(self.pages)
        self.models.setUniformItemSizes(True)
        self.models.setSpacing(max(1, self.fontMetrics().height() // 6))
        self.details = self._details(self.pages)
        self.panels.addWidget(self.models)
        self.panels.addWidget(self.details)
        self.panels.reset_requested.connect(self._reset_split)
        self.panels.splitterMoved.connect(self._remember_split)
        self.empty = QLabel(self.pages)
        self.empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.empty.setWordWrap(True)
        self.pages.addWidget(self.panels)
        self.pages.addWidget(self.empty)
        layout.addWidget(self.pages, 1)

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
        layout.addLayout(buttons)

        self._filter()
        if current in CATALOGUE:
            self.models.setCurrentRow(tuple(CATALOGUE).index(current))
        self.search.textChanged.connect(self._filter)
        self.bits.currentIndexChanged.connect(self._filter)
        self.models.currentRowChanged.connect(self._preview)
        self.models.itemDoubleClicked.connect(self.accept)
        self.reset.clicked.connect(self._reset)
        self.cancel.clicked.connect(self.reject)
        self.choose.clicked.connect(self.accept)
        self.retranslate()
        self.destroyed.connect(ctx.translator.subscribe(lambda _: self.retranslate()))
        self.search.setFocus()
        line = self.fontMetrics().lineSpacing()
        available = self.screen().availableGeometry()
        self.resize(
            min(line * 49, available.width() * 9 // 10),
            min(line * 30, available.height() * 9 // 10),
        )

    def _details(self, parent: QWidget) -> QScrollArea:
        scroll = QScrollArea(parent)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setWidgetResizable(True)
        card = QFrame(scroll)
        card.setProperty("role", "card")
        body = QVBoxLayout(card)
        self.model_name = QLabel(card)
        self.model_name.setProperty("role", "eyebrow")
        self.model_name.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        body.addWidget(self.model_name)
        grid = QGridLayout()
        self.labels: dict[str, QLabel] = {}
        self.values: dict[str, QLabel] = {}
        fixed = QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont)
        fields = ("width", "poly", "init", "xorout", "refin", "refout", "residue", "check")
        for row, key in enumerate(fields):
            label = self.labels[key] = QLabel(card)
            label.setProperty("role", "muted")
            value = self.values[key] = QLabel(card)
            value.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            if key not in ("width", "refin", "refout"):
                value.setFont(fixed)
            if key == "check":
                value.setProperty("role", "chip")
            grid.addWidget(label, row, 0)
            grid.addWidget(value, row, 1, Qt.AlignmentFlag.AlignLeft)
        grid.setColumnStretch(1, 1)
        body.addLayout(grid)
        self.aliases = QLabel(card)
        self.aliases.setWordWrap(True)
        self.aliases.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        body.addWidget(self.aliases)
        body.addStretch()
        scroll.setWidget(card)
        return scroll

    def resizeEvent(self, event: QResizeEvent) -> None:  # noqa: N802
        super().resizeEvent(event)
        line = self.fontMetrics().lineSpacing()
        narrow = event.size().width() < line * 35
        self.panels.setOrientation(Qt.Orientation.Vertical if narrow else Qt.Orientation.Horizontal)
        self.models.setMinimumSize(0 if narrow else line * 12, line * 4)
        self.details.setMinimumSize(0 if narrow else line * 17, line * 5)
        self.panels.set_percent(self.ctx.settings.get(CRC_PICKER_SPLIT))

    def _remember_split(self) -> None:
        sizes = self.panels.sizes()
        if min(sizes) > 0:
            percent = round(100 * sizes[0] / sum(sizes))
            self.ctx.settings.set(CRC_PICKER_SPLIT, max(20, min(80, percent)))

    def _reset_split(self) -> None:
        self.ctx.settings.reset(CRC_PICKER_SPLIT)
        self.panels.set_percent(CRC_PICKER_SPLIT.default)

    def retranslate(self) -> None:
        t = self.ctx.t
        self.setWindowTitle(t("crc_picker.title"))
        self.heading.setText(t("crc_picker.heading"))
        self.search.setPlaceholderText(t("crc_picker.search"))
        self.search.setAccessibleName(t("crc_picker.search"))
        self.bits_label.setText(t("crc_picker.bits"))
        self.bits.setAccessibleName(t("crc_picker.bits"))
        self.bits.setItemText(0, t("crc_picker.all"))
        self.models.setAccessibleName(t("crc_picker.heading"))
        self.empty.setText(t("crc_picker.empty"))
        for key, label in self.labels.items():
            label.setText(t("crc_picker." + key))
        self.reset.setText(t("crc_picker.reset"))
        self.choose.setText(t("crc_picker.choose"))
        self.cancel.setText(t("common.cancel"))
        self._preview()

    def current_name(self) -> str | None:
        row = self.models.currentRow()
        return self.models.item(row).text() if row >= 0 else None

    def _reset(self) -> None:
        self.bits.setCurrentIndex(0)
        self.search.clear()
        self.search.setFocus()

    def _filter(self) -> None:
        needle = _search_key(self.search.text())
        width = self.bits.currentData()
        names = [
            name
            for name, terms in self._terms.items()
            if (width is None or CATALOGUE[name].params.width == width)
            and any(needle in term for term in terms)
        ]
        # An exact alias such as CRC-32 wins over other matches with the same prefix.
        exact = next((name for name in names if needle in self._terms[name]), None)
        target = exact or self.current_name()
        with QSignalBlocker(self.models):
            self.models.clear()
            self.models.addItems(names)
            if names:
                self.models.setCurrentRow(names.index(target) if target in names else 0)
        self.reset.setEnabled(bool(self.search.text()) or width is not None)
        self._preview()

    def _preview(self) -> None:
        t = self.ctx.t
        self.count_label.setText(
            t("crc_picker.count", found=self.models.count(), total=len(CATALOGUE))
        )
        name = self.current_name()
        self.pages.setCurrentIndex(1 if name is None else 0)
        self.choose.setEnabled(name is not None)
        if name is None:
            return
        self.model_name.setText(name)
        aliases = self._aliases[name]
        self.aliases.setVisible(bool(aliases))
        self.aliases.setText(t("crc_picker.aliases", names=", ".join(aliases)))
        entry = CATALOGUE[name]
        params = entry.params
        self.values["width"].setText(str(params.width))
        self.values["refin"].setText(t("crc_picker.yes" if params.refin else "crc_picker.no"))
        self.values["refout"].setText(t("crc_picker.yes" if params.refout else "crc_picker.no"))
        # Keep leading zeroes and the full 82 bits. Never pass wide integers to Qt.
        digits = (params.width + 3) // 4
        for field, value in (
            ("poly", params.poly),
            ("init", params.init),
            ("xorout", params.xorout),
            ("residue", entry.residue),
            ("check", entry.check),
        ):
            hex_value = f"0x{value:0{digits}X}"
            self.values[field].setText(hex_value)

    def keyPressEvent(self, event: QKeyEvent) -> None:  # noqa: N802
        key = event.key()
        if self.search.hasFocus() and key in (Qt.Key.Key_Up, Qt.Key.Key_Down):
            step = 1 if key == Qt.Key.Key_Down else -1
            row = self.models.currentRow() + step
            if 0 <= row < self.models.count():
                self.models.setCurrentRow(row)
            return
        super().keyPressEvent(event)

    def accept(self) -> None:
        if self.current_name() is not None:
            super().accept()


class CrcButton(QPushButton):
    """An additional way to choose a CRC in an existing checksum combo box."""

    chosen = Signal(int)

    def __init__(self, ctx: UiContext, combo: QComboBox, parent: QWidget) -> None:
        super().__init__(parent)
        self.ctx = ctx
        self.combo = combo
        self.setAutoDefault(False)
        self.clicked.connect(self._pick)
        self.retranslate()

    def retranslate(self) -> None:
        self.setText(self.ctx.t("crc_picker.open"))
        self.setIcon(self.ctx.icons.icon("bt-checksum"))

    def _pick(self) -> None:
        dialog = CrcPicker(self.ctx, self.combo.currentText(), self)
        try:
            if dialog.exec():
                name = dialog.current_name()
                if name is not None and name != self.combo.currentText():
                    index = self.combo.findText(name)
                    self.combo.setCurrentIndex(index)
                    self.chosen.emit(index)
        finally:
            dialog.deleteLater()
