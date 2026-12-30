"""Desktop imports and isolated observation use the same events and immutable rows."""

from importlib import import_module

import pytest

import protobench_observation as observation
from protobench.application.exchange import Exchange
from protobench.domain.receive import Received
from protobench.domain.transport import Frame, Rx


_EXPORTS = {
    "domain.transport": (
        "events",
        "BulkEvent ControlEvent SessionEvent ChannelState ChannelError ErrorKey "
        "Frame Rx Tx StateChanged TransactionDone TxStatus",
    ),
    "application.exchange": (
        "exchange",
        "MIB FORMATS VIEWS TIMES display_bytes FrameDecode Record Totals Batch "
        "Progress Sink Capture CaptureFactory Exchange",
    ),
    "application.observation": (
        "observation",
        "Source Trace ReadOnlyExchange Recorder TraceFiles LiveFeed",
    ),
    "application.observation_filters": (
        "observation_filters",
        "MAX_QUERY MAX_MASK_BYTES MAX_RULES FilterError transfer_size Predicate "
        "FIELDS field_value Rule Filters",
    ),
    "application.observation_index": ("observation_index", "Page ObservationIndex"),
}


@pytest.mark.parametrize("module", _EXPORTS)
def test_desktop_paths_reexport_library_objects(module: str) -> None:
    name, exports = _EXPORTS[module]
    desktop = import_module(f"protobench.{module}")
    library = import_module(f"protobench_observation.{name}")
    for symbol in exports.split():
        assert getattr(desktop, symbol) is getattr(library, symbol), symbol


def test_desktop_events_update_library_rows_without_duplication() -> None:
    assert Exchange is observation.Exchange
    log = Exchange("sample")
    feed = observation.LiveFeed(log)
    try:
        log.post(Rx(1, b"a", chunk_id=17))
        (row,) = feed.drain()
        log.post(Frame(2, b"a", received=Received(b"a", b"a", 1, command_id="A"), chunk_id=17))
        rows, updates = feed.take()
        assert not rows and list(updates) == [row.seq]
        assert type(row) is observation.Record
        assert row.command_id is None
        assert updates[row.seq].command_id == "A"
    finally:
        feed.close()
