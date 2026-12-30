"""Virtualized exchange rows. Formatting is deferred until a cell is requested."""

from __future__ import annotations
from bisect import bisect_left
from collections.abc import Iterable
from dataclasses import dataclass
from heapq import merge
from html import escape
from itertools import pairwise
from PySide6.QtCore import Qt, QAbstractTableModel, QModelIndex, QPersistentModelIndex, QObject
from PySide6.QtGui import QColor, QFontDatabase

from protobench_observation.exchange import Record, Exchange, FrameDecode, display_bytes
from protobench_frames.expr import Value
from protobench_frames.receive import BlockValue
from protobench_ui.presentation.areas.log_time import LogTime
from protobench_ui.presentation.context import UiContext
from protobench_ui.application.settings import monitor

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


def _in_sequence(rows: list[Record]) -> bool:
    return all(a.seq < b.seq for a, b in pairwise(rows))


_ROOT = QModelIndex()
_BLOCK_CACHE_SIZE = 256
_HEX_PREVIEW = 32


def _value_text(value: Value, short: bool = False) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, float):
        text = format(value, ".12g")
    elif isinstance(value, bytes):
        shown = value[:16] if short else value[:_HEX_PREVIEW]
        text = shown.hex(" ").upper() + (" ..." if len(shown) < len(value) else "")
    else:
        text = str(value)
    return text.replace("\r", "\\r").replace("\n", "\\n")


class Records(QAbstractTableModel):
    def __init__(self, ctx: UiContext, parent: QObject) -> None:
        super().__init__(parent)
        self.ctx = ctx
        self._fixed = QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont)
        self.rows: list[Record] = []
        self._seq_ordered = True
        self.names: dict[str, str] = {}
        self._last: dict[str, int] = {}
        self._first: dict[str, int] = {}
        self.filter = Filter()
        self.lost = 0
        self.decode = True
        self._block_cache: dict[
            tuple[object, ...], tuple[tuple[str, str, str, str, int, int], ...]
        ] = {}
        self._revisions: dict[str, int] = {}
        self._log_ids: dict[str, int] = {}
        self._time = LogTime()
        self.options()

    def options(self) -> None:
        self.view = self.ctx.settings.get(monitor.VIEW)
        self.clock = self.ctx.settings.get(monitor.CLOCK)
        self.time_zone = self._time.select(self.ctx.settings.get(monitor.TIME_ZONE))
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

    def _is_decoded(self, r: Record) -> bool:
        return r.direction == "rx" and bool(r.decoded or r.command_id or r.problem)

    def block_rows(self, r: Record) -> tuple[tuple[str, str, str, str, int, int], ...]:
        """Lazily format visible block rows and keep a small bounded cache (A63)."""
        key = (r.session, r.seq, r.command_id, r.unsolicited, r.problem, r.decoded, r.frames)
        cached = self._block_cache.get(key)
        if cached is not None:
            return cached
        groups = [f.decoded for f in r.frames] if r.frames else [r.decoded]
        rows: list[tuple[str, str, str, str, int, int]] = []
        for group in groups:
            for item in group:
                hex_text = _value_text(item.raw)
                rows.append(
                    (
                        item.path,
                        hex_text,
                        _value_text(item.value, short=True),
                        item.unit or "",
                        item.start,
                        item.end,
                    )
                )
        if len(self._block_cache) >= _BLOCK_CACHE_SIZE:
            self._block_cache.pop(next(iter(self._block_cache)))
        result = tuple(rows)
        self._block_cache[key] = result
        return result

    @staticmethod
    def _fields_summary(values: tuple[BlockValue, ...]) -> str:
        fields = [v for v in values if v.field][:4]
        return ", ".join(
            f"{v.id}={_value_text(v.value, short=True)}" + (f" {v.unit}" if v.unit else "")
            for v in fields
        )

    def describe(self, r: Record) -> str:
        t = self.ctx.t
        if r.event:
            return t(r.event, **dict(r.args))
        if self._is_decoded(r):
            if r.problem and len(r.frames) <= 1:
                return t("exchange.decoded.summary_problem", reason=t(r.problem))
            if len(r.frames) > 1:
                return " / ".join(self._frame_summary(f, r) for f in r.frames)
            summary = self._fields_summary(tuple(r.decoded))
            if r.unsolicited or r.tx_ref is None:
                if r.command_id:
                    return t(
                        "exchange.decoded.summary_unsolicited", command=r.command_id, fields=summary
                    )
                return t("exchange.decoded.unsolicited_raw")
            if r.command_id:
                return t("exchange.decoded.summary_matched", command=r.command_id, fields=summary)
        ref = t("monitor.ref", n=r.tx_ref) if r.tx_ref is not None else ""
        return t("monitor.summary", kind=t(f"monitor.kind.{r.kind}"), n=len(r.raw)) + ref

    def cell(self, r: Record, col: int, full: bool = False) -> str:
        if col == 0:
            return self._time.stamp(r, self.clock, self.precision)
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
        if r.event:
            return line
        if not (self._is_decoded(r) or (r.direction == "rx" and r.unsolicited)):
            return line + "\n" + self.ctx.t("monitor.no_protocol")
        t = self.ctx.t
        lines = [line]
        if len(r.frames) > 1:
            for fr in r.frames:
                lines.append(self._frame_summary(fr, r))
                for item in fr.decoded:
                    hex_text = _value_text(item.raw)
                    unit_text = f" {item.unit}" if item.unit else ""
                    value_text = _value_text(item.value, short=True)
                    lines.append(
                        f"{item.path}  [{item.start}:{item.end}]  "
                        f"{hex_text}  ->  {value_text}{unit_text}"
                    )
            return "\n".join(lines)
        if r.problem:
            lines.append(t("exchange.decoded.summary_problem", reason=t(r.problem)))
        if r.command_id:
            key = (
                "exchange.decoded.unsolicited_header"
                if r.unsolicited or r.tx_ref is None
                else "exchange.decoded.matched_header"
            )
            lines.append(t(key, command=r.command_id))
        elif r.unsolicited or r.tx_ref is None:
            lines.append(t("exchange.decoded.unsolicited_raw"))
        for name, hex_text, value_text, unit, start, end in self.block_rows(r):
            unit_text = f" {unit}" if unit else ""
            lines.append(f"{name}  [{start}:{end}]  {hex_text}  ->  {value_text}{unit_text}")
        return "\n".join(lines)

    def data(self, index: Index, role: int = Qt.ItemDataRole.DisplayRole) -> object:
        if not index.isValid() or index.row() >= len(self.rows):
            return None
        r = self.rows[index.row()]
        if role == Qt.ItemDataRole.DisplayRole:
            return self.cell(r, index.column())
        if role == Qt.ItemDataRole.ToolTipRole and self.decode:
            return escape(self.detail(r))
        if role == Qt.ItemDataRole.FontRole:
            if index.column() == 0 or (index.column() == 4 and not r.event):
                return self._fixed
        if role == Qt.ItemDataRole.ForegroundRole and index.column() in (2, 4):
            colors = self.ctx.themes.theme.colors
            if r.error:
                return QColor(colors["danger"])
            if index.column() == 2 and r.direction in ("tx", "rx"):
                return QColor(colors[r.direction])
            if r.direction == "tx" and self.decode:
                return QColor(colors["accent"])
        return None

    def _frame_summary(self, fr: FrameDecode, r: Record) -> str:
        t = self.ctx.t
        if fr.problem:
            return t("exchange.decoded.summary_problem", reason=t(fr.problem))
        summary = self._fields_summary(tuple(fr.decoded))
        if fr.unsolicited or r.tx_ref is None:
            if fr.command_id:
                return t(
                    "exchange.decoded.summary_unsolicited", command=fr.command_id, fields=summary
                )
            return t("exchange.decoded.unsolicited_raw")
        if fr.command_id:
            return t("exchange.decoded.summary_matched", command=fr.command_id, fields=summary)
        return summary or t("monitor.summary", kind=t(f"monitor.kind.{r.kind}"), n=len(r.raw))

    def _refresh_enriched(self, changed: list[Record]) -> None:
        updates: list[int] = []
        for record in changed:
            # Decoding leaves the sort key and filter fields intact. Locate each
            # visible row in O(log n) even after merging other sessions.
            key = _order(record)
            i = bisect_left(self.rows, key, key=_order)
            if i < len(self.rows) and _order(self.rows[i]) == key:
                self.rows[i] = record
                updates.append(i)
        if not updates:
            return
        updates.sort()
        runs: list[list[int]] = []
        for i in updates:
            if runs and i == runs[-1][1] + 1:
                runs[-1][1] = i
            else:
                runs.append([i, i])
        last_col = len(EXCHANGE_COLUMNS) - 1
        for lo, hi in runs:
            self.dataChanged.emit(self.index(lo, 0), self.index(hi, last_col))

    def _reset_rows(self, rows: list[Record]) -> None:
        self.beginResetModel()
        self.rows = rows
        self._seq_ordered = _in_sequence(rows)
        self.endResetModel()

    def _trim_rows(self, first: dict[str, int], changed: bool) -> None:
        expired = 0
        if self.rows:
            # A delayed Rx can sort ahead of older sequence numbers in the same log.
            if len(first) == 1 and self._seq_ordered:
                while (
                    expired < len(self.rows)
                    and self.rows[expired].seq < first[self.rows[expired].session]
                ):
                    expired += 1
            elif changed and any(v > 1 for v in first.values()):
                self._reset_rows([r for r in self.rows if r.seq >= first[r.session]])
        if expired:
            self.beginRemoveRows(QModelIndex(), 0, expired - 1)
            del self.rows[:expired]
            self.endRemoveRows()

    def collect(self, logs: Iterable[Exchange], reset: bool = False) -> int:
        log_list = list(logs)
        if reset:
            self._last.clear()
            self._block_cache.clear()
            self._revisions.clear()
        for log in log_list:
            if self._log_ids.get(log.session) not in (None, id(log)):
                self._block_cache.clear()
            self._log_ids[log.session] = id(log)
        additions: list[Record] = []
        updates: list[Record] = []
        first: dict[str, int] = {}
        self.lost = 0
        for log in log_list:
            batch = log.since(
                self._last.get(log.session, 0), revision=self._revisions.get(log.session)
            )
            self._last[log.session] = batch.last
            self._revisions[log.session] = batch.revision
            updates.extend(batch.updated)
            first[log.session] = batch.first
            self.lost += batch.lost
            additions.extend(r for r in batch.records if self.filter.accepts(r))
        additions.sort(key=_order)
        changed = first != self._first
        self._first = first
        if reset:
            self._reset_rows(additions)
            return 0
        self._trim_rows(first, changed)
        if additions:
            if self.rows and _order(additions[0]) < _order(self.rows[-1]):
                self._reset_rows(list(merge(self.rows, additions, key=_order)))
            else:
                self.beginInsertRows(
                    QModelIndex(), len(self.rows), len(self.rows) + len(additions) - 1
                )
                self._seq_ordered = self._seq_ordered and _in_sequence(additions)
                self.rows.extend(additions)
                self.endInsertRows()
        self._refresh_enriched(updates)
        return len(additions)
