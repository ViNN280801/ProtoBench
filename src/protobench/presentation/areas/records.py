"""Virtualized exchange rows. Formatting is deferred until a cell is requested."""

from __future__ import annotations
from collections.abc import Iterable
from dataclasses import dataclass
from heapq import merge
from html import escape
from PySide6.QtCore import Qt, QAbstractTableModel, QModelIndex, QPersistentModelIndex, QObject
from PySide6.QtGui import QColor

from protobench.application.exchange import Record, Exchange, display_bytes
from protobench.presentation.context import UiContext
from protobench.application.settings import monitor

EXCHANGE_COLUMNS = ("time", "session", "direction", "client", "bytes", "decoded", "channel")


@dataclass
class Filter:
    direction: str = ""
    client: str = ""
    search: str = ""

    def accepts(self, r: Record) -> bool:
        if self.direction == "errors":
            if not r.error:
                return False
        elif self.direction and self.direction != r.direction:
            return False
        if self.client and self.client != r.peer:
            return False
        if not self.search:
            return True
        needle = self.search.casefold()
        if needle in r.peer.casefold() or needle in r.raw.decode(errors="replace").casefold():
            return True
        return "".join(needle.split()) in r.raw.hex()


type Index = QModelIndex | QPersistentModelIndex


def _order(record: Record) -> tuple[int, str, int]:
    return record.mono_ns, record.session, record.seq


_ROOT = QModelIndex()


class Records(QAbstractTableModel):
    def __init__(self, ctx: UiContext, parent: QObject) -> None:
        super().__init__(parent)
        self.ctx = ctx
        self.rows: list[Record] = []
        self.names: dict[str, str] = {}
        self._last: dict[str, int] = {}
        self._first: dict[str, int] = {}
        self.filter = Filter()
        self.lost = 0
        self.decode = True
        self.options()

    def options(self) -> None:
        self.view = self.ctx.settings.get(monitor.VIEW)
        self.clock = self.ctx.settings.get(monitor.CLOCK)
        self.precision = self.ctx.settings.get(monitor.PRECISION)

    def rowCount(self, parent: Index = _ROOT) -> int:
        return 0 if parent.isValid() else len(self.rows)

    def columnCount(self, parent: Index = _ROOT) -> int:
        return 0 if parent.isValid() else len(EXCHANGE_COLUMNS)

    def headerData(
        self, section: int, orientation: Qt.Orientation, role: int = Qt.ItemDataRole.DisplayRole
    ) -> object:
        if orientation == Qt.Orientation.Horizontal and role == Qt.ItemDataRole.DisplayRole:
            return self.ctx.t(f"exchange.column.{EXCHANGE_COLUMNS[section]}")
        return None

    def describe(self, r: Record) -> str:
        t = self.ctx.t
        if r.event:
            return t(r.event, **dict(r.args))
        ref = t("monitor.ref", n=r.tx_ref) if r.tx_ref is not None else ""
        return t("monitor.summary", kind=t(f"monitor.kind.{r.kind}"), n=len(r.raw)) + ref

    def cell(self, r: Record, col: int, full: bool = False) -> str:
        if col == 0:
            return r.stamp(self.clock, self.precision)
        if col == 1:
            return self.names.get(r.session, r.session)
        if col == 2:
            return self.ctx.t(f"monitor.dir.{r.direction}")
        if col == 3:
            return r.peer
        if col == 4:
            if r.event:
                return self.describe(r)
            if full or len(r.raw) <= 256:
                return display_bytes(r.raw, self.view)
            return display_bytes(r.raw[:256], self.view) + "..."
        if col == 5:
            return self.describe(r)
        return self.ctx.t(f"connection.kind.{r.channel.value}")

    def detail(self, r: Record) -> str:
        line = "  ".join(self.cell(r, c) for c in (2, 6, 3, 5))
        return line if r.event else line + "\n" + self.ctx.t("monitor.no_protocol")

    def data(self, index: Index, role: int = Qt.ItemDataRole.DisplayRole) -> object:
        if not index.isValid() or index.row() >= len(self.rows):
            return None
        r = self.rows[index.row()]
        if role == Qt.ItemDataRole.DisplayRole:
            return self.cell(r, index.column())
        if role == Qt.ItemDataRole.ToolTipRole and self.decode:
            return escape(self.detail(r))
        if role == Qt.ItemDataRole.ForegroundRole and index.column() in (2, 4):
            colors = self.ctx.themes.theme.colors
            if r.error:
                return QColor(colors["danger"])
            if r.direction == "tx" and (self.decode or index.column() == 2):
                return QColor(colors["accent"])
        return None

    def collect(self, logs: Iterable[Exchange], reset: bool = False) -> int:
        if reset:
            self._last.clear()
        additions: list[Record] = []
        first: dict[str, int] = {}
        self.lost = 0
        for log in logs:
            batch = log.since(self._last.get(log.session, 0))
            self._last[log.session] = batch.last
            first[log.session] = batch.first
            self.lost += batch.lost
            additions.extend(r for r in batch.records if self.filter.accepts(r))
        additions.sort(key=_order)
        changed = first != self._first
        self._first = first
        if reset:
            self.beginResetModel()
            self.rows = additions
            self.endResetModel()
            return 0
        expired = 0
        if self.rows:
            if len(first) == 1:
                while (
                    expired < len(self.rows)
                    and self.rows[expired].seq < first[self.rows[expired].session]
                ):
                    expired += 1
            elif changed and any(v > 1 for v in first.values()):
                self.beginResetModel()
                self.rows = [r for r in self.rows if r.seq >= first[r.session]]
                self.endResetModel()
        if expired:
            self.beginRemoveRows(QModelIndex(), 0, expired - 1)
            del self.rows[:expired]
            self.endRemoveRows()
        if additions:
            if self.rows and _order(additions[0]) < _order(self.rows[-1]):
                self.beginResetModel()
                self.rows = list(merge(self.rows, additions, key=_order))
                self.endResetModel()
            else:
                self.beginInsertRows(
                    QModelIndex(), len(self.rows), len(self.rows) + len(additions) - 1
                )
                self.rows.extend(additions)
                self.endInsertRows()
        return len(additions)
