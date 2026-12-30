"""Read-only choices and independent, bounded histories for the live plot window."""

from __future__ import annotations

from collections import OrderedDict
from collections.abc import Iterator
from dataclasses import dataclass
from typing import TYPE_CHECKING

from protobench_ui.application.plot_series import PlotSeriesController
from protobench_frames.model.layout import Bits, Field
from protobench_ui.domain.plot_settings import CurveSettings
from protobench_ui.presentation.plots.exchange import EXCHANGE_PREFIX, MAX_FIELDS, ExchangeFields
from protobench_ui.presentation.plots.live_buffer import LiveSeries

if TYPE_CHECKING:
    from protobench_ui.application.protocol_editor import Checked
    from protobench_ui.presentation.context import UiContext
    from protobench_ui.presentation.program_tab.live_series import RunPlotSource

# One active trace and a small working set for switching back and forth.
HISTORY_LIMIT = 10_000
CACHED_TRACES = 8


@dataclass(frozen=True, slots=True)
class LiveInput:
    reader: ExchangeFields | RunPlotSource
    curve: CurveSettings

    @property
    def key(self) -> tuple[str, str] | str:
        if isinstance(self.reader, ExchangeFields):
            return self.curve.role_title, self.curve.field
        return self.curve.field

    def label(self, ctx: UiContext) -> str:
        if isinstance(self.reader, ExchangeFields):
            return ctx.t(
                "plot_input.exchange", command=self.curve.role_title, field=self.curve.field
            )
        return ctx.t("plot_input.program", title=self.curve.title, series=self.curve.field)


def _declared(checked: Checked) -> Iterator[tuple[tuple[str, str], str]]:
    """Only advertise numeric fields from validated layouts, never decode or send here."""
    protocol = checked.protocol
    if protocol is None:
        return
    resolved = checked.resolved
    modified = {g.id for g in protocol.groups if g.overrides.response_layout}
    variants = any(v.overrides.response_layout for v in protocol.variants or ())
    for command in protocol.commands:
        if resolved is not None and resolved.command.id == command.id:
            layouts = (resolved.response or (), *resolved.alternatives)
        elif command.overrides.response_layout or command.group in modified or variants:
            # Other effective layouts are only known after resolution or a received frame.
            continue
        else:
            layouts = (command.response or (), *command.alternatives)
        for blocks in layouts:
            for block in blocks:
                if not block.enabled:
                    continue
                if isinstance(block, Bits):
                    for bit in block.fields:
                        yield (command.id, bit.id), ""
                elif isinstance(block, Field) and (
                    block.text_parse
                    or block.type.startswith(("u", "i", "f"))
                    or block.type == "bcd"
                ):
                    yield (command.id, block.id), block.unit or ""


def live_inputs(
    exchange: ExchangeFields, run: RunPlotSource | None, checked: Checked | None
) -> list[LiveInput]:
    choices: list[LiveInput] = []
    if run is not None:
        for series in run.series:
            role = series.source.role if series.source else ""
            curve = CurveSettings(
                id=series.id,
                field=series.id,
                title=series.title or series.id,
                unit=series.unit,
                source=role,
                role_title=role,
            )
            choices.append(LiveInput(run, curve))
    fields = dict.fromkeys(exchange.keys, "")
    if checked is not None:
        for key, unit in _declared(checked):
            if key in fields or len(fields) < MAX_FIELDS:
                fields[key] = unit
    for (command, field), unit in fields.items():
        curve = CurveSettings(
            id=field,
            field=field,
            title=field,
            source=EXCHANGE_PREFIX + command,
            role_title=command,
            unit=unit,
        )
        choices.append(LiveInput(exchange, curve))
    return choices


@dataclass(slots=True)
class _Trace:
    series: LiveSeries
    cursor: int | None = None
    skipped: int = 0


class LiveHistories:
    """Keep independent cursors for cached traces and at most one active exchange window."""

    def __init__(self) -> None:
        self._traces: OrderedDict[LiveInput, _Trace] = OrderedDict()
        self._active: ExchangeFields | None = None

    def select(self, item: LiveInput, *, running: bool) -> PlotSeriesController:
        if item not in self._traces:
            if len(self._traces) == CACHED_TRACES:
                self._traces.popitem(last=False)
            series = LiveSeries(HISTORY_LIMIT)
            series.add_series(item.curve)
            self._traces[item] = _Trace(series)
        self._traces.move_to_end(item)
        if running:
            self.start(item)
        self.pull(item)
        return self._traces[item].series

    def start(self, item: LiveInput) -> None:
        if isinstance(item.reader, ExchangeFields):
            self._active = item.reader
            self._active.start_live((item.curve.role_title, item.curve.field), HISTORY_LIMIT)

    def stop(self) -> None:
        if self._active is not None:
            self._active.stop_live()
            self._active = None

    def pull(self, item: LiveInput) -> bool:
        trace = self._traces[item]
        cursor = trace.cursor or 0
        curve = item.curve
        if isinstance(item.reader, ExchangeFields):
            end, points = item.reader.live_values((curve.role_title, curve.field), cursor)
        else:
            end, points = item.reader.live_values(curve.field, cursor, HISTORY_LIMIT)
        # Initial previews only promise the available history. A later discontinuity
        # must not draw a fictitious line from the old trace across missing samples.
        if trace.cursor is not None and end - cursor > len(points):
            trace.skipped += end - cursor - len(points)
            trace.series.remove_series(curve.id)
            trace.series.add_series(curve)
        trace.cursor = end
        if end == cursor:
            return False
        trace.series.ingest_live(curve.id, points)
        return True

    def skipped(self, item: LiveInput) -> int:
        return self._traces[item].skipped

    def retain(self, choices: list[LiveInput]) -> None:
        for item in set(self._traces).difference(choices):
            del self._traces[item]
