"""Interactive framing and rotation of a profile photo, with local reset and preview."""

from __future__ import annotations

from PySide6.QtCore import QEvent, QObject, Qt
from PySide6.QtGui import QImage
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDoubleSpinBox,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSlider,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from protobench_ui.presentation.connection.photo_canvas import PhotoCanvas
from protobench_ui.presentation.context import UiContext

_RATIOS = (0.0, 4 / 3, 1.0, 3 / 4)


class PhotoEditor(QDialog):
    """Edits stay inside this dialog until the caller accepts the resulting crop."""

    def __init__(self, ctx: UiContext, source: QImage, parent: QWidget) -> None:
        super().__init__(parent)
        self._ctx = ctx
        self.setObjectName("photo_editor")
        self.setModal(True)
        self.canvas = PhotoCanvas(source, self)
        self.hint = QLabel(self)
        self.hint.setWordWrap(True)
        self.hint.setProperty("role", "muted")
        self.preview = QCheckBox(self)
        self.ratio = QComboBox(self)
        for _ in _RATIOS:
            self.ratio.addItem("")
        self.left = QPushButton(self)
        self.right = QPushButton(self)
        self.zoom = QSpinBox(self)
        self.zoom.setRange(25, 800)
        self.zoom.setSuffix(" %")
        self.zoom_slider = QSlider(Qt.Orientation.Horizontal, self)
        self.zoom_slider.setRange(self.zoom.minimum(), self.zoom.maximum())
        self.angle = QDoubleSpinBox(self)
        self.angle.setDecimals(1)
        self.angle.setRange(0, 360)
        self.angle.setSuffix("°")
        self.angle_slider = QSlider(Qt.Orientation.Horizontal, self)
        self.angle_slider.setRange(0, 3600)
        self.angle_slider.setPageStep(150)
        self.reset_button = QPushButton(self)
        self.cancel_button = QPushButton(self)
        self.apply_button = QPushButton(self)
        self.apply_button.setProperty("role", "send")
        self.apply_button.setDefault(True)
        self._labels = [QLabel(self) for _ in range(3)]
        self._layout()
        self._bind()
        self.retranslate()
        self._reset()
        self.canvas.setFocus()

    def _layout(self) -> None:
        layout = QVBoxLayout(self)
        card = QFrame(self)
        card.setProperty("role", "card")
        picture = QVBoxLayout(card)
        picture.addWidget(self.canvas, 1)
        caption = QHBoxLayout()
        caption.addWidget(self.hint, 1)
        caption.addWidget(self.preview)
        picture.addLayout(caption)
        layout.addWidget(card, 1)

        tools = QFrame(self)
        tools.setProperty("role", "card")
        grid = QGridLayout(tools)
        for row, label in enumerate(self._labels):
            label.setProperty("role", "heading")
            grid.addWidget(label, row, 0)
        grid.addWidget(self.ratio, 0, 1)
        grid.addWidget(self.left, 0, 2)
        grid.addWidget(self.right, 0, 3)
        grid.addWidget(self.zoom_slider, 1, 1, 1, 2)
        grid.addWidget(self.zoom, 1, 3)
        grid.addWidget(self.angle_slider, 2, 1, 1, 2)
        grid.addWidget(self.angle, 2, 3)
        grid.setColumnStretch(1, 1)
        layout.addWidget(tools)
        actions = QHBoxLayout()
        actions.addWidget(self.reset_button)
        actions.addStretch(1)
        actions.addWidget(self.cancel_button)
        actions.addWidget(self.apply_button)
        layout.addLayout(actions)

    def _bind(self) -> None:
        for button in (self.left, self.right, self.reset_button, self.cancel_button):
            button.setAutoDefault(False)
        for field in (self.zoom, self.angle, self.ratio, self.zoom_slider, self.angle_slider):
            field.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
            field.installEventFilter(self)
        self.left.clicked.connect(lambda: self.angle.setValue((self.angle.value() - 90) % 360))
        self.right.clicked.connect(lambda: self.angle.setValue((self.angle.value() + 90) % 360))
        self.zoom_slider.valueChanged.connect(self.zoom.setValue)
        self.zoom.valueChanged.connect(self.zoom_slider.setValue)
        self.angle_slider.valueChanged.connect(self._read_angle_slider)
        self.angle.valueChanged.connect(self._write_angle_slider)
        self.zoom.valueChanged.connect(self._refresh)
        self.angle.valueChanged.connect(self._refresh)
        self.ratio.currentIndexChanged.connect(self._refresh)
        self.preview.toggled.connect(self._refresh)
        self.reset_button.clicked.connect(self._reset)
        self.cancel_button.clicked.connect(self.reject)
        self.apply_button.clicked.connect(self.accept)
        unsubscribe = self._ctx.translator.subscribe(lambda _: self.retranslate())
        self.finished.connect(unsubscribe)
        self.destroyed.connect(unsubscribe)

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:  # noqa: N802 - Qt override
        if event.type() == QEvent.Type.Wheel:
            event.ignore()
            return True
        return super().eventFilter(watched, event)

    def _read_angle_slider(self, ticks: int) -> None:
        self.angle.setValue(ticks / 10)

    def _write_angle_slider(self, value: float) -> None:
        self.angle_slider.setValue(round(value * 10))

    def _reset(self) -> None:
        self.canvas.center_photo()
        self.ratio.setCurrentIndex(0)
        self.zoom.setValue(100)
        self.angle.setValue(0)
        self.preview.setChecked(False)
        self._refresh()

    def _refresh(self) -> None:
        self.canvas.configure(
            self.zoom.value(),
            self.angle.value(),
            _RATIOS[self.ratio.currentIndex()],
            self.preview.isChecked(),
        )

    def retranslate(self) -> None:
        t = self._ctx.t
        self.setWindowTitle(t("photo_editor.title"))
        self.hint.setText(t("photo_editor.hint"))
        self.canvas.setAccessibleName(t("photo_editor.title"))
        self.canvas.setAccessibleDescription(self.hint.text())
        self.preview.setText(t("photo_editor.preview"))
        self._labels[0].setText(t("photo_editor.crop"))
        self._labels[1].setText(t("photo_editor.zoom"))
        self._labels[2].setText(t("photo_editor.angle"))
        self.ratio.setAccessibleName(self._labels[0].text())
        self.ratio.setItemText(0, t("photo_editor.original"))
        self.ratio.setItemText(1, t("photo_editor.landscape"))
        self.ratio.setItemText(2, t("photo_editor.square"))
        self.ratio.setItemText(3, t("photo_editor.portrait"))
        for field in (self.zoom, self.zoom_slider):
            field.setAccessibleName(self._labels[1].text())
        for control in (self.angle, self.angle_slider):
            control.setAccessibleName(self._labels[2].text())
        self.left.setText(t("photo_editor.left"))
        self.right.setText(t("photo_editor.right"))
        self.reset_button.setText(t("common.reset_defaults"))
        self.cancel_button.setText(t("common.cancel"))
        self.apply_button.setText(t("photo_editor.apply"))

    def result_image(self) -> QImage:
        return self.canvas.result_image()
