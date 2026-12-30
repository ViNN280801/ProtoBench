"""Built-in arrangements and user-owned, validated panel presets."""

from __future__ import annotations
from dataclasses import dataclass, replace
from functools import partial
from typing import TYPE_CHECKING
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QInputDialog, QMenu
from protobench_ui.application.settings import monitor
from protobench_ui.presentation import messages
from protobench_ui.presentation.panel_splitter import PanelSplitter
from protobench_ui.presentation.session_tab import SessionTab

if TYPE_CHECKING:
    from protobench_ui.presentation.main_window import MainWindow

_AREAS = (
    Qt.DockWidgetArea.BottomDockWidgetArea,
    Qt.DockWidgetArea.TopDockWidgetArea,
    Qt.DockWidgetArea.LeftDockWidgetArea,
    Qt.DockWidgetArea.RightDockWidgetArea,
)
_BUILTINS = (
    "view_layout_terminal",
    "view_layout_protocol",
    "view_layout_measure",
    "view_reset_layout",
)


@dataclass(frozen=True, slots=True)
class Layout:
    name: str
    work: int = 0
    panel: int = 1
    dock: int = 0
    page: int = 0
    edge: int = 0
    size: int = 35
    panel_size: int = 25
    floating: int = 0
    detail: int = 25

    def pack(self) -> str:
        return "|".join(
            map(
                str,
                (
                    self.name,
                    self.work,
                    self.panel,
                    self.dock,
                    self.page,
                    self.edge,
                    self.size,
                    self.panel_size,
                    self.floating,
                    self.detail,
                ),
            )
        )

    @classmethod
    def unpack(cls, raw: str) -> Layout:
        name, *parts = raw.split("|")
        maxima = (3, 1, 2, 2, 3, 95, 95, 1, 95)
        if (
            not name.strip()
            or len(name) > 40
            or not name.isprintable()
            or len(parts) != len(maxima)
        ):
            raise ValueError
        if not all(
            x.isascii() and x.isdecimal() and len(x) <= 2 and int(x) <= m
            for x, m in zip(parts, maxima, strict=True)
        ):
            raise ValueError
        work, panel, dock, page, edge, size, left, floating, detail = map(int, parts)
        if min(size, left, detail) < 1:
            raise ValueError
        return cls(name, work, panel, dock, page, edge, size, left, floating, detail)


class PanelLayouts:
    def __init__(self, window: MainWindow, view_menu: QMenu) -> None:
        self.window = window
        self.ctx = window.ctx
        self.menu = QMenu(view_menu)
        view_menu.addMenu(self.menu)
        self.saved: dict[str, Layout] = {}
        for value in self.ctx.settings.get(monitor.LAYOUTS):
            try:
                item = Layout.unpack(value)
                self._validate(item.name)
            except ValueError:
                continue
            self.saved[item.name] = item
        defaults = (
            Layout("terminal"),
            Layout("protocol", 1, 0, 1),
            Layout("measure", 3, 0, 1),
            Layout("reset"),
        )
        for action, layout in zip(_BUILTINS, defaults, strict=True):
            window.actions_[action].triggered.connect(partial(self.show, layout))
        window.actions_["view_reset_layout"].triggered.connect(self._reset_sizes)
        self.menu.aboutToShow.connect(self.retranslate)
        self.retranslate()

    def _reset_sizes(self) -> None:
        for split in self.window.findChildren(PanelSplitter):
            split.reset_requested.emit()

    def retranslate(self) -> None:
        t = self.ctx.t
        self.menu.setTitle(t("monitor.layouts"))
        self.menu.clear()
        for key in _BUILTINS:
            self.menu.addAction(self.window.actions_[key])
        self.menu.addSeparator()
        self.menu.addAction(t("monitor.new_layout"), self._ask)
        for name in self.saved:
            sub = self.menu.addMenu(name.replace("&", "&&"))
            sub.addAction(t("monitor.apply_layout"), partial(self.apply, name))
            sub.addAction(t("monitor.update_layout"), partial(self.update, name))
            sub.addAction(t("monitor.rename_layout"), partial(self._ask, name))
            sub.addAction(t("monitor.delete_layout"), partial(self._delete, name))

    def _delete(self, name: str) -> None:
        t = self.ctx.t
        if (
            messages.ask(
                self.window,
                t("monitor.layouts"),
                name,
                [(t("monitor.delete_layout"), "destructive"), (t("common.cancel"), "reject")],
                default=1,
            )
            == 0
        ):
            self.remove(name)

    def _ask(self, old: str = "") -> None:
        dlg = QInputDialog(self.window)
        t = self.ctx.t
        dlg.setWindowTitle(t("monitor.layouts"))
        dlg.setLabelText(t("monitor.layout_name"))
        dlg.setTextValue(old)
        dlg.setOkButtonText(t("common.ok"))
        dlg.setCancelButtonText(t("common.cancel"))
        if dlg.exec():
            try:
                if old:
                    self.rename(old, dlg.textValue())
                else:
                    self.save(dlg.textValue())
            except ValueError:
                messages.inform(
                    self.window,
                    t("monitor.layouts"),
                    t("monitor.layout_error"),
                    t("common.close"),
                    error=True,
                )
        dlg.deleteLater()

    def _validate(self, name: str, old: str = "") -> None:
        Layout.unpack(Layout(name).pack())
        reserved = {self.window.actions_.label(k).casefold() for k in _BUILTINS}
        reserved.update(n.casefold() for n in self.saved if n != old)
        if name.casefold() in reserved or (not old and len(self.saved) >= 32):
            raise ValueError

    def _store(self) -> None:
        self.ctx.settings.set(monitor.LAYOUTS, tuple(item.pack() for item in self.saved.values()))

    def save(self, name: str) -> None:
        name = name.strip()
        self._validate(name)
        self.saved[name] = self.snapshot(name)
        self._store()

    def rename(self, old: str, new: str) -> None:
        if old not in self.saved:
            raise ValueError
        new = new.strip()
        self._validate(new, old)
        self.saved[new] = replace(self.saved.pop(old), name=new)
        self._store()

    def update(self, name: str) -> None:
        if name not in self.saved:
            raise ValueError
        self.saved[name] = self.snapshot(name)
        self._store()

    def remove(self, name: str) -> None:
        if name not in self.saved:
            raise ValueError
        del self.saved[name]
        self._store()

    def apply(self, name: str) -> None:
        self.show(self.saved[name])

    @staticmethod
    def _percent(size: int, total: int, default: int) -> int:
        return max(1, min(95, round(100 * size / total))) if size and total else default

    def snapshot(self, name: str) -> Layout:
        w = self.window
        tab = w.tabs.currentWidget()
        assert isinstance(tab, SessionTab)
        d = w.exchange
        edge = _AREAS.index(w.dock_host.dockWidgetArea(d))
        size = (
            self._percent(d.height(), w.height(), 35)
            if edge < 2
            else self._percent(d.width(), w.width(), 35)
        )
        panel_size = (
            self._percent(tab.panel.width(), tab.width(), 25) if tab.panel.isVisible() else 25
        )
        dock = 1 if not d.strip.isHidden() else 2 if d.isHidden() else 0
        detail = d.exchange_list.detail_percent
        return Layout(
            name,
            tab.work.currentIndex(),
            int(w.actions_["view_connection_panel"].isChecked()),
            dock,
            d.tabs.currentIndex(),
            edge,
            size,
            panel_size,
            int(d.isFloating()),
            detail,
        )

    def persist(self) -> None:
        self.ctx.settings.set(monitor.LAST_LAYOUT, self.snapshot("current").pack())

    def restore(self) -> None:
        try:
            layout = Layout.unpack(self.ctx.settings.get(monitor.LAST_LAYOUT))
        except ValueError:
            return
        self.show(layout, restore=True)

    def show(self, item: Layout, *, restore: bool = False) -> None:
        w = self.window
        tab = w.tabs.currentWidget()
        if not isinstance(tab, SessionTab):
            return
        if w.desktop is None:
            w.actions_["view_connection_panel"].setChecked(bool(item.panel))
            tab.work.setCurrentIndex(item.work)
        else:
            w.desktop.select_work(item.work)
        d = w.exchange
        if not restore:
            d.setFloating(False)
            host = w.dock_host
            host.addDockWidget(_AREAS[item.edge], d)
            d.restore_panel()
            if item.edge < 2:
                host.resizeDocks([d], [w.height() * item.size // 100], Qt.Orientation.Vertical)
            else:
                host.resizeDocks([d], [w.width() * item.size // 100], Qt.Orientation.Horizontal)
            d.setFloating(bool(item.floating))
            if item.dock == 1:
                d.collapse_panel()
            elif item.dock == 2:
                d.hide()
        d.tabs.setCurrentIndex(item.page)
        d.exchange_list.set_detail_percent(item.detail)
        tab.set_panel_percent(item.panel_size)
