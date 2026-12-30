"""Explicitly saved command buttons. No send or repeat state is restored."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from functools import partial

from PySide6.QtCore import Qt, QPoint
from PySide6.QtGui import QResizeEvent
from PySide6.QtWidgets import QInputDialog, QMenu, QGridLayout, QToolButton, QWidget

from protobench_ui.application.settings.monitor import QUICK
from protobench_ui.domain.terminal import CommandLine
from protobench_ui.presentation.context import UiContext
from protobench_ui.presentation import messages


@dataclass(frozen=True)
class Shortcut:
    name: str
    line: CommandLine

    def pack(self) -> str:
        return "\n".join((self.name, self.line.mode, self.line.ending, self.line.text))

    @staticmethod
    def unpack(text: str) -> Shortcut:
        name, mode, ending, value = text.split("\n")
        line = CommandLine(mode, value, ending)
        if not name.strip() or len(name) > 40 or not line.data():
            raise ValueError
        return Shortcut(name, line)


class QuickButtons(QWidget):
    def __init__(
        self,
        ctx: UiContext,
        send: Callable[[CommandLine], None],
        current: Callable[[], CommandLine],
    ) -> None:
        super().__init__()
        self.ctx = ctx
        self._send = send
        self._current = current
        self.grid = QGridLayout(self)
        self.grid.setContentsMargins(0, 0, 0, 0)
        self.grid.setAlignment(Qt.AlignmentFlag.AlignLeft)
        self.items: list[Shortcut] = []
        self.buttons: list[QToolButton] = []
        self.destroyed.connect(ctx.settings.subscribe(self.reload))
        self.reload(QUICK.name)

    def reload(self, name: str) -> None:
        if name != QUICK.name:
            return
        for button in self.buttons:
            self.grid.removeWidget(button)
            button.hide()
            button.deleteLater()
        self.items.clear()
        self.buttons.clear()
        for value in self.ctx.settings.get(QUICK):
            try:
                item = Shortcut.unpack(value)
            except ValueError:
                continue
            self.items.append(item)
            button = QToolButton(self)
            button.setProperty("role", "pill")
            button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
            button.setIcon(self.ctx.icons.icon("quick-send"))
            button.setText(item.name.replace("&", "&&"))
            button.setToolTip(item.line.data().hex(" ").upper())
            button.clicked.connect(partial(self._send, item.line))
            button.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
            button.customContextMenuRequested.connect(partial(self._menu, len(self.buttons)))
            self.buttons.append(button)
        self._arrange()
        self.setVisible(bool(self.buttons))

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        self._arrange()

    def _arrange(self) -> None:
        width = max((b.sizeHint().width() for b in self.buttons), default=1)
        cols = max(1, self.width() // (width + self.grid.horizontalSpacing()))
        for index, b in enumerate(self.buttons):
            self.grid.addWidget(b, index // cols, index % cols)

    def _menu(self, index: int, pos: QPoint) -> None:
        t = self.ctx.t
        menu = QMenu(self)
        menu.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        menu.addAction(t("monitor.edit"), partial(self.edit, index))
        menu.addAction(t("monitor.replace"), partial(self._replace_command, index))
        menu.addAction(t("monitor.delete"), partial(self.store, index, None))
        menu.popup(self.buttons[index].mapToGlobal(pos))

    def _replace_command(self, index: int) -> None:
        self.store(index, Shortcut(self.items[index].name, self._current()))

    def edit(self, index: int | None = None) -> None:
        t = self.ctx.t
        dlg = QInputDialog(self.window())
        dlg.setWindowTitle(t("terminal.quick_add_tip" if index is None else "monitor.edit"))
        dlg.setLabelText(t("monitor.button_name"))
        dlg.setOkButtonText(t("common.ok"))
        dlg.setCancelButtonText(t("common.cancel"))
        if index is not None:
            dlg.setTextValue(self.items[index].name)
        if dlg.exec():
            line = self._current() if index is None else self.items[index].line
            self.store(index, Shortcut(dlg.textValue().strip(), line))
        dlg.deleteLater()

    def store(self, index: int | None, item: Shortcut | None) -> None:
        items = list(self.items)
        if item is not None:
            if index is None:
                items.append(item)
            else:
                items[index] = item
        elif index is not None:
            del items[index]
        try:
            packed = tuple(i.pack() for i in items)
            for p in packed:
                Shortcut.unpack(p)
            QUICK.encode(packed)
            self.ctx.settings.set(QUICK, packed)
        except ValueError:
            t = self.ctx.t
            messages.inform(
                self, t("terminal.quick"), t("monitor.bad_button"), t("common.close"), error=True
            )
